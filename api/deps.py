"""Auth (hashed keys, constant-time compare), per-key rate limit, shared objects from app.state."""
import hashlib
import hmac
import math
import threading
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

from fastapi import Header, Request
from sqlalchemy import Engine, text

from api.errors import ApiError
from core import trace_service as ts
from services.run_service import RunService

WINDOW = 60.0


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def seed_api_key(engine: Engine, key: str, rate_limit: int, name: str = "default") -> None:
    """The API_KEY env var is the first key; only its hash is stored."""
    with engine.begin() as c:
        c.execute(text("INSERT INTO api_keys (name, key_hash, rate_limit_per_min) VALUES (:n, :h, :r) "
                       "ON CONFLICT (key_hash) DO NOTHING"), {"n": name, "h": hash_key(key), "r": rate_limit})


@dataclass
class Principal:
    key_id: str
    rate_limit: int


class RateLimiter:
    """Sliding one-minute window per key, in memory. shortcut: one process only; use Redis when scaling out."""
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def state(self, key: str, limit: int, consume: bool) -> tuple[bool, int, float]:
        """-> (allowed, remaining, seconds until the oldest hit leaves the window)."""
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] >= WINDOW:
                q.popleft()
            allowed = len(q) < limit
            if consume and allowed:
                q.append(now)
            reset = (q[0] + WINDOW - now) if q else WINDOW
            return allowed, max(0, limit - len(q)), reset


def authenticate(request: Request, x_api_key: str | None = Header(default=None)) -> Principal:
    key = x_api_key
    if key is None and request.app.state.settings.allow_query_api_key and request.url.path.endswith("/stream"):
        key = request.query_params.get("api_key")  # EventSource cannot set headers
    if not key:
        raise ApiError(401, "UNAUTHORIZED", "Missing X-API-Key header")
    digest = hash_key(key)
    with request.app.state.engine.begin() as c:
        row = c.execute(text("SELECT id, key_hash, rate_limit_per_min, revoked_at FROM api_keys WHERE key_hash = :h"),
                        {"h": digest}).first()
        if row is None or not hmac.compare_digest(row.key_hash, digest):
            raise ApiError(401, "UNAUTHORIZED", "Invalid API key")
        if row.revoked_at is not None:
            raise ApiError(401, "KEY_REVOKED", "This API key has been revoked")
        c.execute(text("UPDATE api_keys SET last_used_at = now() WHERE id = :i"), {"i": row.id})
    p = Principal(str(row.id), row.rate_limit_per_min)
    _, remaining, reset = request.app.state.limiter.state(p.key_id, p.rate_limit, consume=False)
    request.state.rate = (p.rate_limit, remaining, reset)
    return p


def rate_limited(request: Request, *, principal: Principal) -> None:
    """Call from POST handlers after authenticate(); raises 429 with Retry-After when the key is over its limit."""
    ok, remaining, reset = request.app.state.limiter.state(principal.key_id, principal.rate_limit, consume=True)
    request.state.rate = (principal.rate_limit, remaining, reset)
    if not ok:
        raise ApiError(429, "RATE_LIMITED", f"Limit is {principal.rate_limit} requests per minute",
                       headers={"Retry-After": str(max(1, math.ceil(reset)))})


def get_run_or_404(request: Request, run_id: str) -> dict[str, Any]:
    try:
        uid = uuid.UUID(run_id)
    except ValueError:
        raise ApiError(404, "NOT_FOUND", "Run not found") from None
    with request.app.state.engine.connect() as c:
        run = ts.get_run(c, uid)
    if run is None:
        raise ApiError(404, "NOT_FOUND", "Run not found")
    return run


def run_service(request: Request) -> RunService:
    svc: RunService = request.app.state.run_service
    return svc
