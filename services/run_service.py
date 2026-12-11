"""Run lifecycle: create -> execute (the graph) -> finish. The only place that sets run status."""
import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import Engine

from config import Settings, get_settings
from core import trace_service as ts
from core.errors import AppError
from core.events import EventBus
from core.llm_client import LLMClient, Recorder, RunContext
from graph.workflow import build_graph, initial_state
from schemas.api_schema import ResearchOptions

log = logging.getLogger(__name__)
BACKSTOP_SECONDS = 30  # the graph should stop itself at the deadline; this only catches a hung call


class RunService:
    def __init__(self, engine: Engine, settings: Settings | None = None, bus: EventBus | None = None,
                 llm_factory: Callable[[Recorder], Any] | None = None, **retrieval_kw: Any):
        self.engine, self.s, self.bus = engine, settings or get_settings(), bus or EventBus()
        self.llm_factory = llm_factory or (lambda rec: LLMClient(self.s, recorder=rec))
        self.retrieval_kw = retrieval_kw  # search_fn, faiss ... for RetrievalAgent
        self.tasks: dict[str, asyncio.Task[None]] = {}

    def create(self, query: str, report_type: str = "competitor_brief", options: dict[str, Any] | None = None,
               *, api_key_id: str | None = None, idempotency_key: str | None = None,
               metadata: dict[str, Any] | None = None) -> str:
        opts = ResearchOptions(**(options or {}))
        with self.engine.begin() as c:
            return str(ts.create_run(c, query, report_type, {"options": opts.model_dump(include=set(options or {}))},
                                     api_key_id=api_key_id, idempotency_key=idempotency_key,  # type: ignore[arg-type]
                                     max_iterations=opts.max_iterations, metadata=metadata))

    def start(self, run_id: str) -> asyncio.Task[None]:
        """Background execution (the API calls this and returns 202)."""
        task = asyncio.create_task(self.execute(run_id))
        self.tasks[run_id] = task
        task.add_done_callback(lambda _t: self.tasks.pop(run_id, None))
        return task

    def cancel(self, run_id: str) -> bool:
        with self.engine.begin() as c:
            return ts.request_cancel(c, run_id)

    def recover_orphans(self) -> int:
        with self.engine.begin() as c:
            return ts.fail_orphans(c)

    async def execute(self, run_id: str) -> None:
        with self.engine.begin() as c:
            run = ts.get_run(c, run_id)  # type: ignore[arg-type]
            if run is None:
                raise ValueError(f"unknown run {run_id}")
            ts.update_status(c, run_id, "running")  # type: ignore[arg-type]
        opts = run["config"].get("options", {})

        def record(call: dict[str, Any]) -> None:
            with self.engine.begin() as c:
                ts.record_llm_call(c, call)

        def cancelled() -> bool:
            with self.engine.connect() as c:
                return ts.is_cancel_requested(c, run_id)

        timeout = self.s.run_timeout_seconds
        ctx = RunContext(max_cost_usd=min(opts.get("max_cost_usd", self.s.run_max_cost_usd), self.s.run_max_cost_usd), run_id=run_id,
                         deadline=time.monotonic() + timeout, cancel_check=cancelled)
        graph = build_graph(self.engine, self.llm_factory(record), ctx, self.bus, self.s, **self.retrieval_kw)
        self.bus.publish(run_id, "run_started", {"run_id": run_id, "query": run["query"]})
        out: dict[str, Any] = {}
        try:
            out = await asyncio.wait_for(
                graph.ainvoke(initial_state(run_id, run["query"], run["report_type"], opts, self.s)),
                timeout + BACKSTOP_SECONDS)
            status, outcome, code, message = self._verdict(out)
        except TimeoutError:
            status, outcome, code, message = "failed", "failed", "TIMEOUT", "The run did not stop at its deadline."
        except AppError as e:
            status, outcome, code, message = "failed", "failed", e.code, e.message
        except Exception as e:  # a bug: keep the details in the log, give the client only the class
            log.exception("run %s crashed", run_id)
            status, outcome, code, message = "failed", "failed", "INTERNAL_ERROR", e.__class__.__name__
        self._finish(run_id, out, status, outcome, code, message)

    @staticmethod
    def _verdict(out: dict[str, Any]) -> tuple[str, str, str | None, str | None]:
        outcome = out.get("outcome", "failed")
        if outcome == "cancelled":
            return "cancelled", "cancelled", None, None
        if outcome == "failed":
            code = out.get("error_code", "INTERNAL_ERROR")
            return "failed", "failed", code, code
        return "completed", outcome, None, None

    def _finish(self, run_id: str, out: dict[str, Any], status: str, outcome: str,
                code: str | None, message: str | None) -> None:
        best = next((c for c in out.get("critiques", []) if c["iteration"] == out.get("final_revision")), None)
        with self.engine.begin() as c:
            ts.update_status(c, run_id, status, outcome, code, message)  # type: ignore[arg-type]
            ts.set_run_totals(c, run_id, out.get("iteration", 0), best["overall_score"] if best else None,
                              out.get("passed") if status == "completed" else None, out.get("warnings", []))
        with self.engine.connect() as c:
            done = ts.get_run(c, run_id) or {}  # type: ignore[arg-type]
        score = done.get("final_score")
        self.bus.publish(run_id, "run_finished", {
            "status": status, "outcome": outcome, "error_code": code, "final_score": None if score is None else float(score),
            "duration_ms": done.get("duration_ms"),
            "links": {"self": f"/research/{run_id}", "report": f"/research/{run_id}/report"}})
