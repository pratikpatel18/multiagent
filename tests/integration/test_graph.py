"""Phase 8 gate: the compiled LangGraph on fixture pages, real DB and embeddings, scripted LLM."""
import time

from sqlalchemy import text

from agents.retrieval_agent import SubQueries
from agents.verification_agent import ExtractedClaim, Extraction
from config import Settings
from core.events import EventBus
from core.llm_client import RunContext
from graph.finalize import has_content, pick_best, sanitize
from graph.workflow import build_graph, initial_state, route_after_critique
from schemas.report_schema import FinalReport
from tests.integration.test_chain import C1, C2, A, B, C, ChainLLM, draft, scores
from tests.unit.test_retrieval_agent import res, search_returning

RA, RB, RC = "S1-C1", "S2-C1", "S3-C1"  # sources are numbered in search-result order
UNCITED = "Acme's pricing change affected many customers."
FIX = [{"feedback_index": 0, "action": "addressed", "detail": "reworked as asked"}]


class GraphLLM(ChainLLM):
    """ChainLLM plus hooks that run right after a purpose's call, to trip budget / timeout / cancel."""
    def __init__(self, *a, after=None, **kw):
        super().__init__(*a, **kw)
        self.after = after or {}

    async def complete_json(self, *, purpose, schema, ctx, **kw):
        out = await super().complete_json(purpose=purpose, schema=schema, ctx=ctx, **kw)
        if purpose in self.after:
            self.after[purpose](ctx)
        return out


def bad(v, feedback=()):  # a critique answer with these rubric scores
    return {"rationale": "scripted", "scores": scores(v), "feedback": list(feedback)}


THIN = {"section_key": "overview", "issue": "too thin", "severity": "major",
        "instruction": "Add the Acme Pro plan price and its 2025 change, each with a citation."}


def make_llm(drafts, critiques, after=None):
    revs = [d if i == 0 else {**d, "changes_made": FIX} for i, d in enumerate(drafts)]
    llm = GraphLLM({"decompose": [SubQueries(queries=["acme pricing", "globex dashboard"])],
                    "extract_claims": [Extraction(claims=[
                        ExtractedClaim(text=C1, subject="Acme Pro plan price", value="15%", unit="percent",
                                       time_period="2025", chunk_ref=RA),
                        ExtractedClaim(text=C2, subject="Globex analytics dashboard", chunk_ref=RC)])],
                    "synthesize": revs, "critique": critiques}, after=after)
    llm.supports = {"C1": {RA, RB}, "C2": {RC}}
    return llm


def uncited(): return draft(RA, RB, RC, fixed=False)
def clean(): return draft(RA, RB, RC, fixed=True)


def uncited_overview():  # revisions only rewrite the sections the feedback names, so break "overview"
    d = clean()
    d["sections"][0]["statements"].append({"text": UNCITED, "citations": [], "claim_ref": "C1",
                                           "confidence_label": "verified"})
    return d


async def run(engine, run_id, llm, *, max_iter=3, ctx=None):
    s = Settings(_env_file=None)
    ctx = ctx or RunContext(max_cost_usd=1.0, run_id=run_id)
    search = search_returning(res("https://a.com/p", A), res("https://b.org/p", B), res("https://c.net/p", C))
    graph = build_graph(engine, llm, ctx, EventBus(), s, search_fn=search)
    st = initial_state(run_id, "Acme and Globex", "competitor_brief", {"max_iterations": max_iter}, s)
    return await graph.ainvoke(st)


def rows(engine, sql, run_id):
    with engine.connect() as c:
        return c.execute(text(sql), {"r": run_id}).all()


def test_graph_compiles_with_the_documented_nodes_and_edges(engine, run_id):
    g = build_graph(engine, GraphLLM(), RunContext(1.0, run_id), EventBus(), Settings(_env_file=None))
    d = g.get_graph()
    assert {"retrieval", "verification", "synthesis", "critique", "finalize"} <= set(d.nodes)
    edges = {(e.source, e.target) for e in d.edges}
    assert {("__start__", "retrieval"), ("retrieval", "verification"), ("verification", "synthesis"),
            ("synthesis", "critique"), ("critique", "synthesis"), ("critique", "finalize"),
            ("finalize", "__end__")} <= edges
    assert {("retrieval", "finalize"), ("verification", "finalize"), ("synthesis", "finalize")} <= edges


async def test_fail_then_pass_gives_two_revisions_and_outcome_passed(engine, run_id):
    llm = make_llm([uncited(), clean()], [bad(0.95), bad(0.9)])
    out = await run(engine, run_id, llm)
    assert out["outcome"] == "passed" and out["passed"] is True and out["final_revision"] == 2
    assert [c["passed"] for c in out["critiques"]] == [False, True] and len(out["drafts"]) == 2
    assert [r[0] for r in rows(engine, "SELECT revision FROM report_revisions WHERE run_id=:r ORDER BY 1", run_id)] == [1, 2]
    assert len(rows(engine, "SELECT 1 FROM critiques WHERE run_id=:r", run_id)) == 2
    (rev, outcome, score), = rows(engine, "SELECT rr.revision, rp.outcome, rp.overall_score FROM reports rp "
                                          "JOIN report_revisions rr ON rr.id = rp.revision_id WHERE rp.run_id=:r", run_id)
    assert (rev, outcome, float(score)) == (2, "passed", 0.9)
    names = [t[0] for t in rows(engine, "SELECT agent FROM agent_traces WHERE run_id=:r ORDER BY step_index", run_id)]
    assert names == ["retrieval", "verification", "synthesis", "critique", "synthesis", "critique", "finalize"]
    assert FinalReport.model_validate(out["final_report"]).revision == 2


async def test_forced_cap_stops_at_three_and_returns_the_best_revision(engine, run_id):
    llm = make_llm([uncited()] * 3, [bad(0.6), bad(0.7), bad(0.65)])
    out = await run(engine, run_id, llm)
    assert out["iteration"] == 3 and len(out["critiques"]) == 3
    assert out["outcome"] == "best_effort" and out["passed"] is False and out["final_revision"] == 2
    report = FinalReport.model_validate(out["final_report"])  # valid although the draft had an uncited sentence
    body = [st.text for s in report.sections for st in s.statements]
    assert UNCITED not in body
    assert any("without a valid citation" in x for x in report.confidence_notes.limitations)
    assert any("best-effort" in x for x in report.confidence_notes.limitations)
    assert rows(engine, "SELECT outcome FROM reports WHERE run_id=:r", run_id)[0][0] == "best_effort"


async def test_oscillation_guard_stops_after_two_rounds_without_improvement(engine, run_id):
    llm = make_llm([uncited()] * 5, [bad(0.6)] * 5)
    out = await run(engine, run_id, llm, max_iter=5)
    assert len(out["critiques"]) == 3 and out["outcome"] == "best_effort"


async def test_gate_passing_lower_score_beats_gate_failing_higher_score(engine, run_id):
    llm = make_llm([clean(), uncited_overview(), uncited_overview()], [bad(0.5, [THIN]), bad(0.95), bad(0.9)])
    out = await run(engine, run_id, llm)
    assert [c["hard_gate_failures"] for c in out["critiques"]] == [[], ["HG1"], ["HG1"]]
    assert out["final_revision"] == 1 and out["outcome"] == "best_effort"


async def test_budget_exceeded_after_a_draft_returns_it_with_a_warning(engine, run_id):
    llm = make_llm([clean()], [], after={"synthesize": lambda ctx: setattr(ctx, "spent_usd", 99.0)})
    out = await run(engine, run_id, llm)
    assert out["stop_reason"] == "budget" and out["outcome"] == "best_effort" and out["final_revision"] == 1
    assert "BUDGET_EXCEEDED" in [w["code"] for w in out["warnings"]] and out["critiques"] == []
    assert rows(engine, "SELECT overall_score FROM reports WHERE run_id=:r", run_id)[0][0] is None


async def test_budget_exceeded_during_verification_fails_and_never_synthesizes(engine, run_id):
    llm = make_llm([clean()], [], after={"decompose": lambda ctx: setattr(ctx, "spent_usd", 99.0)})
    out = await run(engine, run_id, llm)
    assert out["outcome"] == "failed" and out["error_code"] == "BUDGET_EXCEEDED"
    assert not any(c["purpose"] == "synthesize" for c in llm.calls)
    traces = rows(engine, "SELECT agent, status FROM agent_traces WHERE run_id=:r ORDER BY step_index", run_id)
    assert traces == [("retrieval", "succeeded"), ("verification", "skipped"), ("finalize", "succeeded")]
    assert rows(engine, "SELECT 1 FROM reports WHERE run_id=:r", run_id) == []


async def test_cancel_flag_ends_cancelled_and_keeps_the_partial_trace(engine, run_id):
    flag = {"on": False}
    ctx = RunContext(1.0, run_id, cancel_check=lambda: flag["on"])
    llm = make_llm([clean()], [], after={"decompose": lambda c: flag.update(on=True)})
    out = await run(engine, run_id, llm, ctx=ctx)
    assert out["outcome"] == "cancelled" and "final_report" not in out
    assert rows(engine, "SELECT 1 FROM reports WHERE run_id=:r", run_id) == []
    assert rows(engine, "SELECT 1 FROM source_chunks sc JOIN sources s ON s.id = sc.source_id WHERE s.run_id=:r", run_id)
    assert rows(engine, "SELECT status FROM agent_traces WHERE run_id=:r AND agent='retrieval'", run_id)[0][0] == "succeeded"


async def test_timeout_with_a_draft_is_best_effort(engine, run_id):
    hook = {"synthesize": lambda ctx: setattr(ctx, "deadline", time.monotonic() - 1)}
    out = await run(engine, run_id, make_llm([clean()], [], after=hook))
    assert out["stop_reason"] == "timeout" and out["outcome"] == "best_effort"
    assert "TIMEOUT" in [w["code"] for w in out["warnings"]]


async def test_timeout_without_a_draft_fails_with_timeout(engine, run_id):
    hook = {"decompose": lambda ctx: setattr(ctx, "deadline", time.monotonic() - 1)}
    out = await run(engine, run_id, make_llm([clean()], [], after=hook))
    assert out["outcome"] == "failed" and out["error_code"] == "TIMEOUT"


# --- pure pieces ---------------------------------------------------------------------------------
def crit(it, score, gates=(), passed=False):
    return {"iteration": it, "overall_score": score, "hard_gate_failures": list(gates), "passed": passed}


def test_route_after_critique_rules():
    base = {"iteration": 1, "max_iterations": 3, "passed": False, "critiques": [crit(1, 0.5)]}
    assert route_after_critique(base) == "synthesis"
    assert route_after_critique({**base, "passed": True}) == "finalize"
    assert route_after_critique({**base, "iteration": 3}) == "finalize"
    assert route_after_critique({**base, "passed": True, "stop_reason": "budget"}) == "finalize"
    rising = [crit(1, 0.5), crit(2, 0.6), crit(3, 0.7)]
    assert route_after_critique({**base, "iteration": 3, "max_iterations": 5, "critiques": rising}) == "synthesis"
    flat = [crit(1, 0.6), crit(2, 0.6), crit(3, 0.6)]
    assert route_after_critique({**base, "iteration": 3, "max_iterations": 5, "critiques": flat}) == "finalize"


def test_pick_best_prefers_gates_then_score_and_uses_uncritiqued_only_as_a_last_resort():
    d = [{"revision": i} for i in (1, 2, 3)]
    assert pick_best(d, [crit(1, 0.4), crit(2, 0.9, ["HG1"])])[0]["revision"] == 1
    assert pick_best(d, [crit(1, 0.7), crit(2, 0.7)])[0]["revision"] == 2  # tie -> later revision
    assert pick_best(d, []) == (d[2], None) and pick_best([], []) == (None, None)


def test_sanitize_drops_uncited_rows_and_thin_conflicts_and_reports_each():
    st = lambda t, c: {"text": t, "citations": c, "claim_ref": "C1", "confidence_label": "verified"}
    cell = lambda t, c: {"text": t, "citations": c, "claim_ref": None}
    report = {"executive_summary": {"key": "executive_summary", "title": "S", "statements": [st("Fine text here.", ["S1-C1"])]},
              "sections": [{"key": "a", "title": "A", "statements": [st("Unknown citation here.", ["S9-C9"])],
                            "table": {"columns": ["x", "y"], "rows": [[cell("Acme", []), cell("$20", [])],
                                                                      [cell("Globex", []), cell("n/a", [])]]}}],
              "confidence_notes": {"conflicts": [{"topic": "price", "positions": [st("Price is 10 dollars.", ["S1-C1"]),
                                                                                   st("Price is 20 dollars.", [])]}],
                                   "low_confidence": [], "limitations": []}}
    out, notes = sanitize(report, {"S1-C1"})
    assert out["sections"][0]["statements"] == [] and len(out["sections"][0]["table"]["rows"]) == 1
    assert out["confidence_notes"]["conflicts"] == [] and len(notes) == 4
    assert has_content(out) and not has_content({**out, "executive_summary": {"statements": []}, "sections": []})
