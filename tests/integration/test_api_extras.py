"""Phase 11 gate: exports, evidence endpoints, SSE, cancel / delete, claim labels and metrics."""
import asyncio
import io
import uuid

import pytest
from docx import Document
from sqlalchemy import text

from api.routers import stream as st
from core.events import EventBus
from tests.integration import test_graph as tg
from tests.integration.test_api_core import KEY, QUERY, err
from tests.integration.test_run_service import service
from tests.unit.test_retrieval_agent import search_returning


@pytest.fixture
async def done(engine, make_app):
    """A finished run (one failed draft, one passing draft) behind a client."""
    svc = service(engine, tg.make_llm([tg.uncited(), tg.clean()], [tg.bad(0.95), tg.bad(0.9)]))
    _app, c = make_app(run_service=svc)
    rid = svc.create(QUERY["query"])
    await svc.execute(rid)
    return rid, c, svc


async def test_exports_keep_citations_and_sources_and_unfinished_runs_are_409(done, make_app, engine):
    rid, c, _ = done
    j = (await c.get(f"/research/{rid}/report", headers=KEY)).json()
    assert j["revision"] == 2 and j["sources"] and "trace" not in j
    md = await c.get(f"/research/{rid}/report?format=md", headers=KEY)
    assert md.headers["content-type"].startswith("text/markdown")
    assert "[S1-C1]" in md.text and "## Sources" in md.text and "## Confidence notes" in md.text
    dx = await c.get(f"/research/{rid}/report?format=docx", headers=KEY)
    assert f'research_{rid}.docx' in dx.headers["content-disposition"]
    paras = [p.text for p in Document(io.BytesIO(dx.content)).paragraphs]
    assert any("[S1-C1]" in p for p in paras) and "Sources" in paras
    draft = (await c.get(f"/research/{rid}/report?revision=1", headers=KEY)).json()
    assert draft["revision"] == 1  # a specific draft, uncited sentence and all
    assert "trace" in (await c.get(f"/research/{rid}/report?include_trace=true", headers=KEY)).json()
    err(await c.get(f"/research/{rid}/report?format=pdf", headers=KEY), 400, "BAD_REQUEST")
    err(await c.get(f"/research/{rid}/report?revision=9", headers=KEY), 404, "NOT_FOUND")
    queued = c._transport.app.state.run_service.create(QUERY["query"])  # type: ignore[attr-defined]
    err(await c.get(f"/research/{queued}/report", headers=KEY), 409, "RUN_NOT_FINISHED")


async def test_failed_run_has_no_report(engine, make_app):
    svc = service(engine, tg.make_llm([], []), search=search_returning())
    _, c = make_app(run_service=svc)
    rid = svc.create(QUERY["query"])
    await svc.execute(rid)
    err(await c.get(f"/research/{rid}/report", headers=KEY), 404, "NOT_FOUND")


async def test_claims_filter_by_status_and_include_evidence_on_request(done):
    rid, c, _ = done
    r = (await c.get(f"/research/{rid}/claims", headers=KEY)).json()
    assert r["summary"] == {"verified": 1, "low_confidence": 1} and r["claims"][0]["evidence"] is None
    low = (await c.get(f"/research/{rid}/claims?status=low_confidence&include_evidence=true", headers=KEY)).json()
    assert [x["claim_ref"] for x in low["claims"]] == ["C2"] and low["summary"]["verified"] == 1
    sup = [e for e in low["claims"][0]["evidence"] if e["stance"] == "supports"]  # neutral pairs are listed too
    assert [e["chunk_ref"] for e in sup] == ["S3-C1"] and sup[0]["url"] and sup[0]["excerpt"]
    assert [x["claim_ref"] for x in (await c.get(f"/research/{rid}/claims?subject=globex", headers=KEY)).json()["claims"]] == ["C2"]
    err(await c.get(f"/research/{rid}/claims?status=bogus", headers=KEY), 422, "VALIDATION_ERROR")


async def test_trace_sources_citations_and_revisions(done):
    rid, c, _ = done
    steps = (await c.get(f"/research/{rid}/trace", headers=KEY)).json()["steps"]
    assert [s["agent"] for s in steps] == ["retrieval", "verification", "synthesis", "critique", "synthesis",
                                           "critique", "finalize"]
    assert {"step_index", "iteration", "status", "started_at", "duration_ms", "tokens_in", "tokens_out", "cost_usd",
            "input_summary", "output_summary", "tool_calls"} <= set(steps[0])
    later = (await c.get(f"/research/{rid}/trace?since_step=5", headers=KEY)).json()["steps"]
    assert [s["step_index"] for s in later] == [6, 7]

    src = (await c.get(f"/research/{rid}/sources", headers=KEY)).json()["sources"]
    assert [s["source_ref"] for s in src] == ["S1", "S2", "S3"] and src[0]["chunks"] is None
    assert {"origin", "title", "url", "domain", "reliability_score", "duplicate_of", "cited_in_final"} <= set(src[0])
    withc = (await c.get(f"/research/{rid}/sources?include_chunks=true&cited_only=true", headers=KEY)).json()["sources"]
    assert withc and all(s["cited_in_final"] and s["chunks"] for s in withc)

    cit = (await c.get(f"/research/{rid}/citations", headers=KEY)).json()["citations"]
    one = next(x for x in cit if x["section_key"] == "overview")
    assert one["statement"].startswith("Acme raised") and one["claim_ref"] == "C1" and one["claim_status"] == "verified"
    assert {ch["chunk_ref"] for ch in one["chunks"]} == {"S1-C1", "S2-C1"} and one["chunks"][0]["excerpt"]

    rv = (await c.get(f"/research/{rid}/revisions", headers=KEY)).json()
    assert rv["selected_revision"] == 2 and [r["revision"] for r in rv["revisions"]] == [1, 2]
    first = rv["revisions"][0]["critique"]
    assert first["passed"] is False and first["hard_gate_failures"] == ["HG1"] and first["feedback"]
    assert set(first["scores"]) == {"factual_grounding", "completeness", "source_coverage",
                                    "confidence_calibration", "clarity"} and rv["revisions"][0]["content"] is None
    full = (await c.get(f"/research/{rid}/revisions?include_content=true", headers=KEY)).json()
    assert full["revisions"][1]["content"]["revision"] == 2
    err(await c.get(f"/research/{uuid.uuid4()}/claims", headers=KEY), 404, "NOT_FOUND")


async def test_sse_events_arrive_in_order_replay_on_reconnect_and_close_after_run_finished(done):
    rid, c, svc = done
    r = await c.get(f"/research/{rid}/stream", headers=KEY)
    assert r.headers["content-type"].startswith("text/event-stream")
    events = [b for b in r.text.split("\n\n") if b.startswith(("id:", ": ping"))]
    ids = [int(b.split("\n")[0].removeprefix("id: ")) for b in events]
    names = [b.split("\n")[1].removeprefix("event: ") for b in events]
    assert ids == sorted(ids) and ids == list(range(1, len(ids) + 1))
    assert names[0] == "run_started" and names[-1] == "run_finished" and names.count("run_finished") == 1
    assert names.index("agent_started") < names.index("agent_completed") and "critique_result" in names
    again = await c.get(f"/research/{rid}/stream", headers={**KEY, "Last-Event-ID": "3"})
    assert next(b.split("\n")[0] for b in again.text.split("\n\n") if b.startswith("id:")) == "id: 4"
    # after a restart the events are gone: the database answers with one run_finished
    svc.bus._hist.clear()
    after_restart = await c.get(f"/research/{rid}/stream", headers=KEY)
    assert after_restart.text.count("event: run_finished") == 1 and "event: run_started" not in after_restart.text


async def test_sse_sends_a_heartbeat_while_idle(monkeypatch):
    monkeypatch.setattr(st, "PING_SECONDS", 0.0)
    monkeypatch.setattr(st, "POLL_SECONDS", 0.01)
    gone = iter([False, False, True])

    async def disconnected():
        return next(gone)
    out = [x async for x in st.event_stream(EventBus(), "r1", 0, lambda: None, disconnected)]
    assert out and set(out) == {": ping\n\n"}


async def test_cancel_a_running_run_then_finished_runs_conflict(engine, make_app):
    class Gate(tg.GraphLLM):
        gate = asyncio.Event()

        async def complete_json(self, *, purpose, **kw):
            if purpose == "decompose":
                await self.gate.wait()
            return await super().complete_json(purpose=purpose, **kw)

    llm = Gate(tg.make_llm([tg.clean()], []).script)
    svc = service(engine, llm)
    _, c = make_app(run_service=svc)
    rid = svc.create(QUERY["query"])
    task = asyncio.create_task(svc.execute(rid))
    while (await c.get(f"/research/{rid}", headers=KEY)).json()["status"] != "running":
        await asyncio.sleep(0.05)
    err(await c.delete(f"/research/{rid}", headers=KEY), 409, "RUN_IN_PROGRESS")
    r = await c.post(f"/research/{rid}/cancel", headers=KEY)
    assert r.status_code == 202 and r.json() == {"run_id": rid, "status": "running", "cancel_requested": True}
    llm.gate.set()
    await task
    d = (await c.get(f"/research/{rid}", headers=KEY)).json()
    assert (d["status"], d["outcome"]) == ("cancelled", "cancelled")
    err(await c.post(f"/research/{rid}/cancel", headers=KEY), 409, "RUN_ALREADY_FINISHED")
    assert (await c.delete(f"/research/{rid}", headers=KEY)).status_code == 204
    err(await c.get(f"/research/{rid}", headers=KEY), 404, "NOT_FOUND")


async def test_delete_finished_run_removes_its_children(done, engine):
    rid, c, _ = done
    assert (await c.delete(f"/research/{rid}", headers=KEY)).status_code == 204
    with engine.connect() as conn:
        left = [conn.execute(text(f"SELECT count(*) FROM {t} WHERE run_id = :r"), {"r": rid}).scalar_one()
                for t in ("claims", "sources", "agent_traces", "reports", "llm_calls")]
    assert left == [0] * 5


async def test_claim_label_is_saved_updated_and_counted_in_the_accuracy_view(done, engine):
    rid, c, _ = done
    with engine.begin() as conn:
        bid = conn.execute(text("INSERT INTO benchmark_runs (name) VALUES ('t') RETURNING id")).scalar_one()
        conn.execute(text("INSERT INTO benchmark_items (benchmark_id, query, research_run_id) VALUES (:b, 'q', :r)"),
                     {"b": bid, "r": rid})
    url = f"/research/{rid}/claims/C1/label"
    r = await c.post(url, headers=KEY, json={"grounded": True})
    assert r.status_code == 200 and r.json() == {"claim_ref": "C1", "grounded": True, "error_type": None, "notes": None}
    await c.post(f"/research/{rid}/claims/C2/label", headers=KEY,
                 json={"grounded": False, "error_type": "wrong_chunk", "notes": "cites the wrong page"})
    with engine.connect() as conn:
        assert conn.execute(text("SELECT claims_sampled, grounded_claims_pct FROM v_benchmark_accuracy "
                                 "WHERE benchmark_id = :b"), {"b": bid}).one() == (2, 50.0)
    await c.post(url, headers=KEY, json={"grounded": False, "error_type": "false_verified"})  # a label can change
    with engine.connect() as conn:
        assert conn.execute(text("SELECT grounded_claims_pct FROM v_benchmark_accuracy"), {}).scalar_one() == 0.0
        conn.execute(text("DELETE FROM benchmark_runs"))
    err(await c.post(f"/research/{rid}/claims/C99/label", headers=KEY, json={"grounded": True}), 404, "NOT_FOUND")
    err(await c.post(url, headers=KEY, json={"grounded": True, "error_type": "nonsense"}), 422, "VALIDATION_ERROR")


async def test_metrics_summary(done):
    _rid, c, _ = done
    m = (await c.get("/metrics/summary", headers=KEY)).json()
    assert m["runs"] == 1 and m["avg_iterations"] == 2.0 and m["first_pass_rate_pct"] == 0.0
    assert m["avg_sources_per_report"] >= 2 and m["window"]["report_type"] is None
    assert {"avg_seconds_per_report", "p50_seconds", "avg_cost_usd", "avg_score_lift"} <= set(m)
    none = (await c.get("/metrics/summary?report_type=sales_call_prep", headers=KEY)).json()
    assert none["runs"] == 0 and none["avg_iterations"] is None
