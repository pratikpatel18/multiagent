import time

import pytest
from sqlalchemy import text

from agents.base import BaseAgent, OwnedKeysViolation
from config import Settings
from core import trace_service as ts
from core.errors import StopRun
from core.events import EventBus
from core.llm_client import RunContext


class Dummy(BaseAgent):
    name = "retrieval"
    owned = frozenset({"sub_queries"})

    def __init__(self, *a, behaviour, **kw):
        super().__init__(*a, **kw)
        self.behaviour = behaviour

    async def execute(self, state):
        return await self.behaviour(self)


def make(engine, run_id, behaviour, **ctx_kw):
    ctx = RunContext(max_cost_usd=1.0, run_id=run_id, **ctx_kw)
    bus = EventBus()
    return Dummy(engine, None, ctx, bus, Settings(_env_file=None), behaviour=behaviour), bus, ctx


def trace(engine, run_id):
    with engine.connect() as c:
        return c.execute(text("SELECT status, duration_ms, error, output_summary, tool_calls "
                              "FROM agent_traces WHERE run_id = :r"), {"r": run_id}).mappings().one()


async def ok(self):
    self.record_tool("web_search", "q", True, time.monotonic())
    self.progress("working")
    return {"sub_queries": ["a"], "warnings": [{"code": "w", "detail": "d"}]}


async def test_success_trace_events_and_owned_keys(engine, run_id):
    agent, bus, _ = make(engine, run_id, ok)
    out = await agent.run({"run_id": run_id, "query": "q"})
    assert set(out) == {"sub_queries", "warnings", "step_counter"} and out["step_counter"] == 1
    t = trace(engine, run_id)
    assert t["status"] == "succeeded" and t["duration_ms"] >= 0 and t["tool_calls"][0]["tool"] == "web_search"
    assert [e["type"] for e in bus.history(run_id)] == [
        "agent_started", "tool_call", "agent_progress", "warning", "agent_completed"]


async def test_failure_closes_trace_failed_and_reraises(engine, run_id):
    async def boom(self):
        raise RuntimeError("kaput")
    agent, bus, _ = make(engine, run_id, boom)
    with pytest.raises(RuntimeError):
        await agent.run({"run_id": run_id})
    t = trace(engine, run_id)
    assert t["status"] == "failed" and "kaput" in t["error"]
    assert bus.history(run_id)[-1]["type"] == "agent_completed"


async def test_extra_keys_rejected(engine, run_id):
    async def greedy(self):
        return {"sub_queries": [], "claims": []}
    agent, _, _ = make(engine, run_id, greedy)
    with pytest.raises(OwnedKeysViolation):
        await agent.run({"run_id": run_id})
    assert trace(engine, run_id)["status"] == "failed"


async def test_cancel_flag_from_db(engine, run_id):
    with engine.begin() as c:
        c.execute(text("UPDATE research_runs SET cancel_requested = TRUE WHERE id = :i"), {"i": run_id})

    def check():
        with engine.connect() as c:
            return ts.is_cancel_requested(c, run_id)
    agent, _, _ = make(engine, run_id, ok, cancel_check=check)
    assert await agent.run({"run_id": run_id}) == {"stop_reason": "cancelled", "step_counter": 1}
    assert trace(engine, run_id)["status"] == "skipped"


async def test_budget_and_deadline_at_entry(engine, run_id):
    agent, _, ctx = make(engine, run_id, ok)
    ctx.spent_usd = 1.0
    assert (await agent.run({"run_id": run_id}))["stop_reason"] == "budget"
    agent, _, _ = make(engine, run_id, ok, deadline=time.monotonic() - 1)
    out = await agent.run({"run_id": run_id, "step_counter": 1})
    assert out["stop_reason"] == "timeout" and out["step_counter"] == 2


async def test_stoprun_raised_inside_execute(engine, run_id):
    async def stop(self):
        raise StopRun("budget")
    agent, _, _ = make(engine, run_id, stop)
    assert (await agent.run({"run_id": run_id}))["stop_reason"] == "budget"
    assert trace(engine, run_id)["status"] == "skipped"
