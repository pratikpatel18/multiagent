"""GET /research/{id}/stream: Server-Sent Events. Replays history, then follows the run live."""
import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse

from api.deps import Principal, authenticate, get_run_or_404
from core.events import EventBus

router = APIRouter(prefix="/research/{run_id}", tags=["stream"])
PING_SECONDS = 15.0
POLL_SECONDS = 0.2


def _sse(ev: dict[str, Any]) -> str:
    return f"id: {ev['id']}\nevent: {ev['type']}\ndata: {json.dumps(ev['data'], default=str)}\n\n"


async def event_stream(bus: EventBus, run_id: str, after: int, finished: Callable[[], dict[str, Any] | None],
                       disconnected: Callable[[], Awaitable[bool]]) -> AsyncIterator[str]:
    """Yield events after `after`; end after run_finished. `finished()` is the database's answer for a
    run whose events are gone (the process restarted): one synthetic run_finished, then stop."""
    last = time.monotonic()
    while True:
        evs = bus.history(run_id, after)
        for ev in evs:
            after = ev["id"]
            yield _sse(ev)
            if ev["type"] == "run_finished":
                return
        if not evs:
            if after == 0 and not bus.history(run_id) and (data := finished()) is not None:
                yield _sse({"id": 1, "type": "run_finished", "data": data})
                return
            if await disconnected():
                return
            if time.monotonic() - last >= PING_SECONDS:
                last = time.monotonic()
                yield ": ping\n\n"
            await asyncio.sleep(POLL_SECONDS)


@router.get("/stream")
async def stream(run_id: str, request: Request, last_event_id: str | None = Header(None),
                 _: Principal = Depends(authenticate)) -> StreamingResponse:
    run = get_run_or_404(request, run_id)
    after = int(last_event_id) if last_event_id and last_event_id.isdigit() else 0

    def finished() -> dict[str, Any] | None:
        if run["status"] in ("queued", "running"):
            return None
        return {"status": run["status"], "outcome": run["outcome"], "error_code": run["error_code"],
                "final_score": None if run["final_score"] is None else float(run["final_score"]),
                "duration_ms": run["duration_ms"]}

    gen = event_stream(request.app.state.run_service.bus, run_id, after, finished, request.is_disconnected)
    return StreamingResponse(gen, media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
