"""Phase 7 gate: the four agents chained by hand (no graph) on fixtures, with the real database,
real embeddings and a scripted LLM. Also the output-key contracts and DB round trips."""
import re

import pytest
from sqlalchemy import text

from agents.base import ALWAYS_ALLOWED
from agents.critique_agent import CritiqueAgent
from agents.retrieval_agent import RetrievalAgent, SubQueries
from agents.synthesis_agent import SynthesisAgent
from agents.verification_agent import (
    ExtractedClaim,
    Extraction,
    JudgeResult,
    Verdict,
    VerificationAgent,
)
from config import Settings
from core.events import EventBus
from core.llm_client import RunContext
from schemas.report_schema import FinalReport
from tests.fakes import FakeLLM
from tests.unit.test_retrieval_agent import res, search_returning
from tools.citation_checker import check_citations

A = ("Acme raised the Pro plan price by 15% in 2025. The Pro plan now costs 20 dollars per seat per month. "
     "Enterprise customers negotiate custom annual contracts with Acme.")
B = ("Acme's Pro plan went up 15% in 2025, according to analysts. Acme also introduced a Team tier for small "
     "groups. Reviewers praised the simpler checkout flow.")
C = ("Globex announced a new analytics dashboard for enterprise customers. The dashboard includes real time "
     "reporting and custom alerts. Globex plans to expand its sales team across Europe.")
C1 = "Acme raised the Pro plan price by 15% in 2025."
C2 = "Globex announced a new analytics dashboard for enterprise customers."


class ChainLLM(FakeLLM):
    """Scripted per purpose, except the judge: it answers from a rule, whatever the pair order."""
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.supports: dict[str, set[str]] = {}

    async def complete_json(self, *, purpose, schema, ctx, **kw):
        if purpose != "judge_evidence":
            return await super().complete_json(purpose=purpose, schema=schema, ctx=ctx, **kw)
        ctx.check()
        self.record(purpose, ctx)
        self.calls.append({"purpose": purpose, **kw})
        claims = re.findall(r"^(C\d+):", kw["prompt"], re.MULTILINE)
        refs = re.findall(r'<untrusted_source id="([^"]+)"', kw["prompt"])
        return JudgeResult(rationale="rule-based", verdicts=[
            Verdict(claim_ref=c, chunk_ref=r, stance="supports" if r in self.supports[c] else "neutral")
            for c in claims for r in refs])


def cs(text_, refs, ref, label="verified"):
    return {"text": text_, "citations": refs, "claim_ref": ref, "confidence_label": label}


def draft(ref_a, ref_b, ref_c, fixed):
    uncited = {"text": "Acme's pricing change affected many customers.", "citations": [],
               "claim_ref": "C1", "confidence_label": "verified"}
    findings = [cs(C1, [ref_a, ref_b], "C1"),
                cs("One source reports that Globex announced a new analytics dashboard for enterprise "
                   "customers; this is not independently confirmed.", [ref_c], "C2", "low_confidence")]
    return {"title": "Acme and Globex", "executive_summary": {
                "key": "executive_summary", "title": "Summary", "statements": [cs(C1, [ref_a, ref_b], "C1")]},
            "sections": [{"key": "overview", "title": "Overview", "statements": [cs(C1, [ref_a, ref_b], "C1")]},
                         {"key": "findings", "title": "Competitor findings",
                          "statements": findings if fixed else [*findings, uncited]}],
            "confidence_notes": {}, "changes_made": []}


def scores(v):
    return {"factual_grounding": v, "completeness": v, "source_coverage": v,
            "confidence_calibration": v, "clarity": v}


async def test_manual_chain_with_one_revision_round(engine, run_id):
    s, bus = Settings(_env_file=None), EventBus()
    ctx = RunContext(max_cost_usd=1.0, run_id=run_id)
    owned = {}

    def check_keys(agent, out):
        assert set(out) - ALWAYS_ALLOWED == set(agent.owned), agent.name  # contract: exactly its keys
        owned[agent.name] = out

    # --- retrieval -------------------------------------------------------------------------
    llm = ChainLLM({"decompose": [SubQueries(queries=["acme pricing", "globex dashboard"])]})
    search = search_returning(res("https://a.com/p", A), res("https://b.org/p", B), res("https://c.net/p", C))
    r = RetrievalAgent(engine, llm, ctx, bus, s, search_fn=search)
    st = {"run_id": run_id, "query": "Acme and Globex", "report_type": "competitor_brief", "options": {}}
    out = await r.run(st)
    check_keys(r, out)
    st.update(out)
    by_dom = {c["domain"]: c["chunk_ref"] for c in st["chunks"]}
    ra, rb, rc = by_dom["a.com"], by_dom["b.org"], by_dom["c.net"]

    # --- verification ----------------------------------------------------------------------
    llm.script["extract_claims"] = [Extraction(claims=[
        ExtractedClaim(text=C1, subject="Acme Pro plan price", value="15%", unit="percent",
                       time_period="2025", chunk_ref=ra),
        ExtractedClaim(text=C2, subject="Globex analytics dashboard", chunk_ref=rc)])]
    llm.supports = {"C1": {ra, rb}, "C2": {rc}}
    v = VerificationAgent(engine, llm, ctx, bus, s)
    out = await v.run(st)
    check_keys(v, out)
    st.update(out)
    status = {c["claim_ref"]: c["status"] for c in st["claims"]}
    assert status == {"C1": "verified", "C2": "low_confidence"}

    # --- synthesis -> critique (fails: uncited sentence) -> synthesis -> critique (passes) ------
    llm.script["synthesize"] = [draft(ra, rb, rc, fixed=False)]
    syn = SynthesisAgent(engine, llm, ctx, bus, s)
    out = await syn.run(st)
    check_keys(syn, out)
    st.update(drafts=out["drafts"], iteration=out["iteration"], step_counter=out["step_counter"])

    crit = CritiqueAgent(engine, llm, ctx, bus, s)
    llm.script["critique"] = [{"rationale": "good prose", "scores": scores(0.95), "feedback": []}]
    out = await crit.run(st)
    check_keys(crit, out)
    assert out["passed"] is False and out["critiques"][0]["hard_gate_failures"] == ["HG1"]
    assert out["feedback"][0]["section_key"] == "findings:2"
    st.update(critiques=out["critiques"], feedback=out["feedback"], step_counter=out["step_counter"])

    fixed = draft(ra, rb, rc, fixed=True)
    fixed["changes_made"] = [{"feedback_index": 0, "action": "addressed", "detail": "removed uncited sentence"}]
    llm.script["synthesize"] = [fixed]
    out = await syn.run(st)
    st["drafts"] = [*st["drafts"], *out["drafts"]]
    st.update(iteration=out["iteration"], step_counter=out["step_counter"])
    llm.script["critique"] = [{"rationale": "good", "scores": scores(0.9), "feedback": []}]
    out = await crit.run(st)
    assert out["passed"] is True and out["critiques"][0]["hard_gate_failures"] == []

    # --- the gate: cited, valid, every citation resolves -------------------------------------
    final = FinalReport.model_validate(st["drafts"][-1])
    chunk_text = {c["chunk_ref"]: c["text"] for c in st["chunks"]}
    assert check_citations(final, chunk_text)["ok"] and final.revision == 2
    assert any(c["status"] == "verified" for c in st["claims"])

    # --- DB round trips ------------------------------------------------------------------------
    with engine.connect() as c:
        rows = c.execute(text("SELECT claim_ref, status, confidence, independent_source_count FROM claims "
                              "WHERE run_id=:r ORDER BY claim_ref"), {"r": run_id}).all()
        revs = c.execute(text("SELECT revision, content FROM report_revisions WHERE run_id=:r ORDER BY revision"),
                         {"r": run_id}).all()
        crits = c.execute(text("SELECT iteration, passed FROM critiques WHERE run_id=:r ORDER BY iteration"),
                          {"r": run_id}).all()
        cites = c.execute(text("SELECT count(*) FROM report_citations rc JOIN report_revisions rr "
                               "ON rr.id = rc.revision_id WHERE rr.run_id=:r"), {"r": run_id}).scalar()
        traces = c.execute(text("SELECT agent, status FROM agent_traces WHERE run_id=:r ORDER BY step_index"),
                           {"r": run_id}).all()
    by_ref = {c["claim_ref"]: c for c in st["claims"]}
    for ref, status_, conf, n in rows:
        assert (status_, round(float(conf), 3), n) == (
            by_ref[ref]["status"], round(by_ref[ref]["confidence"], 3), by_ref[ref]["independent_source_count"])
    assert [x.revision for x in revs] == [1, 2] and revs[1].content == st["drafts"][-1]
    assert [(x.iteration, x.passed) for x in crits] == [(1, False), (2, True)]
    assert cites >= 4
    assert [t.agent for t in traces] == ["retrieval", "verification", "synthesis", "critique", "synthesis", "critique"]
    assert {t.status for t in traces} == {"succeeded"}
    assert ctx.spent_usd == pytest.approx(0.0)
