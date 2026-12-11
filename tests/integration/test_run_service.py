"""Phase 9 gate: run lifecycle, ledger totals, orphan recovery and event order, through RunService."""
import asyncio

import pytest
from sqlalchemy import text

from config import Settings
from core.events import EventBus
from services import run_service as rs
from services.run_service import RunService
from tests.integration import test_graph as tg
from tests.integration.test_chain import A, B, C
from tests.unit.test_retrieval_agent import res, search_returning

SEARCH = search_returning(res("https://a.com/p", A), res("https://b.org/p", B), res("https://c.net/p", C))


def service(engine, llm, settings=None, search=SEARCH):
    """A RunService whose LLM is `llm`, wired to the service's recorder like the real client."""
    svc = RunService(engine, settings or Settings(_env_file=None), EventBus(),
                     lambda rec: setattr(llm, "recorder", rec) or llm, search_fn=search)
    return svc


def run_row(engine, rid):
    with engine.connect() as c:
        return c.execute(text("SELECT * FROM research_runs WHERE id = :r"), {"r": rid}).mappings().one()


@pytest.fixture
def cleanup(engine):
    ids = []
    yield ids
    with engine.begin() as c:
        for r in ids:
            c.execute(text("DELETE FROM research_runs WHERE id = :r"), {"r": r})


def new(svc, cleanup, query="Acme and Globex pricing", options=None):
    rid = svc.create(query, "competitor_brief", options)
    cleanup.append(rid)
    return rid


async def test_lifecycle_queued_running_completed_with_totals_equal_to_the_ledger(engine, cleanup):
    llm = tg.make_llm([tg.uncited(), tg.clean()], [tg.bad(0.95), tg.bad(0.9)])
    llm.cost = 0.01
    svc = service(engine, llm)
    rid = new(svc, cleanup)
    assert run_row(engine, rid)["status"] == "queued"
    await svc.execute(rid)
    r = run_row(engine, rid)
    assert (r["status"], r["outcome"], r["error_code"]) == ("completed", "passed", None)
    assert r["iterations_used"] == 2 and float(r["final_score"]) == 0.9 and r["passed_critique"] is True
    assert r["started_at"] and r["completed_at"] and r["duration_ms"] > 0 and r["max_iterations"] == 3
    with engine.connect() as c:
        n, t_in, t_out, cost = c.execute(text(
            "SELECT count(*), sum(prompt_tokens), sum(completion_tokens), sum(cost_usd) FROM llm_calls "
            "WHERE run_id = :r"), {"r": rid}).one()
    assert n >= 6 and t_in == 100 * n and t_out == 50 * n
    assert (r["total_input_tokens"], r["total_output_tokens"]) == (t_in, t_out)
    assert float(r["total_cost_usd"]) == pytest.approx(float(cost), abs=1e-4) and float(cost) == pytest.approx(0.01 * n)
    assert [w["code"] for w in r["warnings"]] == []


async def test_failures_set_the_error_code(engine, cleanup):
    svc = service(engine, tg.make_llm([tg.clean()], []), search=search_returning())  # search finds nothing
    rid = new(svc, cleanup)
    await svc.execute(rid)
    r = run_row(engine, rid)
    assert (r["status"], r["outcome"], r["error_code"]) == ("failed", "failed", "NO_SOURCES_FOUND")
    assert r["completed_at"] is not None

    llm = tg.make_llm([tg.clean()], [], after={"decompose": lambda ctx: setattr(ctx, "spent_usd", 99.0)})
    svc = service(engine, llm)
    rid = new(svc, cleanup)
    await svc.execute(rid)
    r = run_row(engine, rid)
    assert (r["status"], r["outcome"], r["error_code"]) == ("failed", "failed", "BUDGET_EXCEEDED")


async def test_a_run_stopped_after_a_draft_is_completed_best_effort_with_a_warning(engine, cleanup):
    llm = tg.make_llm([tg.clean()], [], after={"synthesize": lambda ctx: setattr(ctx, "spent_usd", 99.0)})
    svc = service(engine, llm)
    rid = new(svc, cleanup)
    await svc.execute(rid)
    r = run_row(engine, rid)
    assert (r["status"], r["outcome"]) == ("completed", "best_effort") and r["final_score"] is None
    assert "BUDGET_EXCEEDED" in [w["code"] for w in r["warnings"]]


async def test_cancel_before_start_ends_cancelled(engine, cleanup):
    svc = service(engine, tg.make_llm([tg.clean()], []))
    rid = new(svc, cleanup)
    assert svc.cancel(rid) is True
    await svc.execute(rid)
    r = run_row(engine, rid)
    assert (r["status"], r["outcome"], r["error_code"]) == ("cancelled", "cancelled", None)
    assert svc.cancel(rid) is False  # already finished


async def test_orphaned_runs_become_failed_interrupted_at_startup(engine, cleanup):
    svc = service(engine, tg.make_llm([], []))
    running, queued, done = new(svc, cleanup), new(svc, cleanup), new(svc, cleanup)
    with engine.begin() as c:
        c.execute(text("UPDATE research_runs SET status = 'running' WHERE id = :r"), {"r": running})
        c.execute(text("UPDATE research_runs SET status = 'completed', outcome = 'passed' WHERE id = :r"), {"r": done})
    assert svc.recover_orphans() == 2
    for rid in (running, queued):
        r = run_row(engine, rid)
        assert (r["status"], r["outcome"], r["error_code"]) == ("failed", "failed", "INTERRUPTED")
    assert run_row(engine, done)["status"] == "completed"


async def test_events_run_from_run_started_to_run_finished(engine, cleanup):
    svc = service(engine, tg.make_llm([tg.clean()], [tg.bad(0.9)]))
    rid = new(svc, cleanup)
    await svc.execute(rid)
    types = [e["type"] for e in svc.bus.history(rid)]
    assert types[0] == "run_started" and types[-1] == "run_finished"
    started = [e["data"]["agent"] for e in svc.bus.history(rid) if e["type"] == "agent_started"]
    assert started == ["retrieval", "verification", "synthesis", "critique", "finalize"]
    fin = svc.bus.history(rid)[-1]["data"]
    assert (fin["status"], fin["outcome"], fin["error_code"], fin["final_score"]) == ("completed", "passed", None, 0.9)
    assert fin["duration_ms"] > 0 and fin["links"]["report"] == f"/research/{rid}/report"
    assert "critique_result" in types


async def test_start_runs_in_the_background(engine, cleanup):
    svc = service(engine, tg.make_llm([tg.clean()], [tg.bad(0.9)]))
    rid = new(svc, cleanup)
    task = svc.start(rid)
    assert rid in svc.tasks
    await task
    assert run_row(engine, rid)["status"] == "completed" and rid not in svc.tasks


async def test_a_hung_call_is_ended_by_the_backstop_as_timeout(engine, cleanup, monkeypatch):
    class Hang(tg.GraphLLM):
        async def complete_json(self, *, purpose, **kw):
            await asyncio.sleep(30)

    monkeypatch.setattr(rs, "BACKSTOP_SECONDS", 0)
    svc = service(engine, Hang(), Settings(_env_file=None, run_timeout_seconds=1))
    rid = new(svc, cleanup)
    await svc.execute(rid)
    r = run_row(engine, rid)
    assert (r["status"], r["error_code"]) == ("failed", "TIMEOUT")


async def test_client_options_are_stored_as_chosen_and_pass_threshold_is_honoured(engine, cleanup):
    svc = service(engine, tg.make_llm([tg.clean()], [tg.bad(0.9, [tg.THIN])]))
    rid = new(svc, cleanup, options={"pass_threshold": 0.95, "max_iterations": 1})
    assert run_row(engine, rid)["config"] == {"options": {"pass_threshold": 0.95, "max_iterations": 1}}
    await svc.execute(rid)  # 0.9 is below the 0.95 the client asked for, although the server default is 0.80
    r = run_row(engine, rid)
    assert (r["status"], r["outcome"], r["passed_critique"]) == ("completed", "best_effort", False)
