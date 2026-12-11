"""BaseAgent: the single wrapper that traces, guards, emits events and enforces owned keys."""
import re
import time
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from config import Settings
from core import trace_service as ts
from core.errors import StopRun
from core.events import EventBus
from core.llm_client import RunContext

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"
ALWAYS_ALLOWED = {"warnings", "stop_reason", "step_counter"}


def load_prompt(name: str) -> tuple[str, str]:
    text = (PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    m = re.match(r"#\s*version:\s*(\S+)", text)
    return (m.group(1) if m else "0"), text


class OwnedKeysViolation(Exception):
    pass


class BaseAgent:
    name = "system"  # agent_name enum value
    owned: frozenset[str] = frozenset()
    prompt_name: str | None = None
    guard = True  # False only for finalize, which must still run after a cancel / timeout / budget stop

    def __init__(self, engine: Engine, llm: Any, ctx: RunContext, bus: EventBus,
                 settings: Settings):
        self.engine, self.llm, self.ctx, self.bus, self.s = engine, llm, ctx, bus, settings
        self.prompt_version: str | None = None
        self.prompt = ""
        if self.prompt_name:
            self.prompt_version, self.prompt = load_prompt(self.prompt_name)
        self.tool_calls: list[dict[str, Any]] = []
        self.step_index = 0

    # --- subclass API -------------------------------------------------------------------
    async def execute(self, state: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def input_summary(self, state: dict[str, Any]) -> dict[str, Any]:
        return {"query": state.get("query")}

    def output_summary(self, out: dict[str, Any]) -> dict[str, Any]:
        return {k: (len(v) if isinstance(v, list) else v) for k, v in out.items()
                if k != "step_counter"}

    def progress(self, message: str, detail: dict[str, Any] | None = None) -> None:
        self._emit("agent_progress", {"step_index": self.step_index, "agent": self.name,
                                      "message": message, "detail": detail or {}})

    def record_tool(self, tool: str, args_summary: str, ok: bool, started: float) -> None:
        ms = int((time.monotonic() - started) * 1000)
        self.tool_calls.append({"tool": tool, "args": args_summary, "duration_ms": ms, "ok": ok})
        self._emit("tool_call", {"agent": self.name, "tool": tool, "args_summary": args_summary,
                                 "ok": ok, "duration_ms": ms})

    # --- the wrapper (the only place that catches StopRun) -------------------------------
    async def run(self, state: dict[str, Any]) -> dict[str, Any]:
        self.step_index = state.get("step_counter", 0) + 1
        iteration = state.get("iteration", 0)
        self.tool_calls = []
        t0 = time.monotonic()
        before = (self.ctx.tokens_in, self.ctx.tokens_out, self.ctx.spent_usd)
        with self.engine.begin() as c:
            trace_id = ts.open_trace(c, state["run_id"], self.step_index, self.name, iteration,
                                     self.prompt_version, self.input_summary(state))
        self._emit("agent_started", {"step_index": self.step_index, "agent": self.name,
                                     "iteration": iteration})
        status, error, out, summary = "succeeded", None, {}, {}
        try:
            if self.guard:
                self.ctx.check()
            out = await self.execute(state)
            extra = set(out) - self.owned - ALWAYS_ALLOWED
            if extra:
                raise OwnedKeysViolation(f"{self.name} returned keys it does not own: {sorted(extra)}")
            summary = self.output_summary(out)
            for w in out.get("warnings", []):
                self._emit("warning", w)
            out = {**out, "step_counter": self.step_index}
        except StopRun as stop:
            status, summary = "skipped", {"stop_reason": stop.reason}
            out = {"stop_reason": stop.reason, "step_counter": self.step_index}
        except Exception as e:
            status, error = "failed", f"{e.__class__.__name__}: {e}"[:500]
            raise
        finally:
            with self.engine.begin() as c:
                ts.close_trace(c, trace_id, status, summary, self.ctx.tokens_in - before[0],
                               self.ctx.tokens_out - before[1], self.ctx.spent_usd - before[2],
                               self.tool_calls, error)
            self._emit("agent_completed", {
                "step_index": self.step_index, "agent": self.name, "iteration": iteration,
                "duration_ms": int((time.monotonic() - t0) * 1000), "output_summary": summary,
                "status": status})
        return out

    def _emit(self, type_: str, data: dict[str, Any]) -> None:
        self.bus.publish(str(self.ctx.run_id), type_, data)


async def gather_all(*coros: Any) -> list[Any]:
    """gather that cancels the siblings when one fails (e.g. StopRun), so no stray LLM calls."""
    import asyncio
    tasks = [asyncio.ensure_future(c) for c in coros]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for t in tasks:
            t.cancel()
        raise
