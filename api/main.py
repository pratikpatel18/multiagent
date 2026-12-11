"""App factory: lifespan (seed key, load model + FAISS, recover orphans), CORS, request-ID, rate headers."""
import logging
import threading
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from api.deps import RateLimiter, seed_api_key
from api.errors import error_response, install_error_handlers
from api.routers import documents, evidence, health, metrics, research, stream
from config import Settings, get_settings
from core.logging_setup import setup_logging
from db.session import get_engine
from services.document_service import DocumentService
from services.run_service import RunService
from tools.faiss_retriever import FaissRetriever

DASHBOARD_ORIGIN = "http://localhost:8501"
log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, engine: Any = None, run_service: RunService | None = None,
               faiss: FaissRetriever | None = None) -> FastAPI:
    s = settings or get_settings()
    eng = engine or get_engine()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        setup_logging(s.log_level)
        seed_api_key(eng, s.api_key.get_secret_value(), s.rate_limit_per_minute)
        from core.embed_service import embed
        embed(["warm up"])  # load the embedding model once, at startup
        app.state.model_loaded = True
        if app.state.faiss is None:
            app.state.faiss = FaissRetriever(s.faiss_index_path)
        DocumentService(eng, app.state.faiss, s, app.state.kb_lock).ensure_consistent()
        log.info("recovered %d interrupted run(s)", app.state.run_service.recover_orphans())
        yield

    app = FastAPI(title="Multi-agent research system", version="0.1.0", lifespan=lifespan)
    app.state.settings, app.state.engine, app.state.limiter = s, eng, RateLimiter()
    app.state.run_service = run_service or RunService(eng, s)
    app.state.faiss, app.state.model_loaded = faiss, False
    app.state.kb_lock = threading.Lock()  # one knowledge-base writer at a time
    install_error_handlers(app)
    app.add_middleware(CORSMiddleware, allow_origins=[DASHBOARD_ORIGIN], allow_methods=["*"],
                       allow_headers=["*"], expose_headers=["X-Request-ID", "Retry-After", "X-RateLimit-Limit",
                                                            "X-RateLimit-Remaining", "X-RateLimit-Reset"])

    @app.middleware("http")
    async def common(request: Request, call_next: Any) -> Any:
        request.state.request_id = f"req_{uuid.uuid4().hex[:8]}"
        # shortcut: Content-Length only; a chunked body without it is not capped. Add a streaming cap with uploads.
        if int(request.headers.get("content-length") or 0) > s.max_upload_mb * 1024 * 1024:
            return error_response(request, 413, "PAYLOAD_TOO_LARGE", f"Body is larger than {s.max_upload_mb} MB")
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        if rate := getattr(request.state, "rate", None):
            response.headers.update({"X-RateLimit-Limit": str(rate[0]), "X-RateLimit-Remaining": str(rate[1]),
                                     "X-RateLimit-Reset": str(int(rate[2]))})
        return response

    app.include_router(health.router)
    app.include_router(research.router)
    for r in (evidence.router, stream.router, metrics.router, documents.router):
        app.include_router(r)
    return app
