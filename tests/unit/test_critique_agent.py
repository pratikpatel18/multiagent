import json

import pytest
from sqlalchemy import text

from agents.critique_agent import CritiqueAgent, is_vague
from agents.hard_gates import overall
from config import Settings
from core import trace_service as ts
from core.errors import SchemaValidationFailed
from core.events import EventBus
from core.llm_client import RunContext
from tests.fakes import FakeLLM
from tests.unit.test_hard_gates import CH, CLAIMS, rep, sections

SC = {"factual_grounding": 0.9, "completeness": 0.9, "source_coverage": 0.9,
      "confidence_calibration": 0.9, "clarity": 0.9}
GOOD = {"rationale": "solid", "scores": SC, "feedback": []}
LOW = {**SC, "factual_grounding": 0.4, "completeness": 0.5}  # overall 0.72 < 0.80
CHUNKS = [{"chunk_ref": k, "source_ref": k.split("-")[0], "text": v} for k, v in CH.items()]


def agent(engine, run_id, script):
    llm = FakeLLM(script)
    a = CritiqueAgent(engine, llm, RunContext(max_cost_usd=1.0, run_id=run_id), EventBus(),
                      Settings(_env_file=None))
    a.cosine = lambda x, y: 0.9
    return a, llm


@pytest.fixture
def state(engine, run_id):
    def _s(report, claims=CLAIMS, iteration=1):
        with engine.begin() as c:
            ts.insert_revision(c, run_id, iteration, report.model_dump(mode="json"), "md", [])
        claims = [{"subject": "s", "confidence": 0.8, **c} for c in claims]
        return {"run_id": run_id, "query": "Acme pricing", "iteration": iteration, "claims": claims,
                "chunks": CHUNKS, "drafts": [report.model_dump(mode="json")], "step_counter": 0}
    return _s


async def test_clean_draft_at_threshold_passes_with_computed_score(engine, run_id, state):
    a, llm = agent(engine, run_id, {"critique": [GOOD]})
    out = await a.run(state(rep()))
    c = out["critiques"][0]
    assert out["passed"] is True and out["feedback"] == [] and c["passed"]
    assert c["overall_score"] == overall(SC) == 0.9
    assert llm.calls[0]["effort"] == "high" and "temperature" not in llm.calls[0]


async def test_exact_threshold_passes(engine, run_id, state):
    s = {k: 0.8 for k in SC}
    a, _ = agent(engine, run_id, {"critique": [{**GOOD, "scores": s}]})
    assert (await a.run(state(rep())))["passed"] is True


async def test_high_llm_score_cannot_override_failed_gate(engine, run_id, state):
    broken = rep(sections=sections(citations=[]))
    a, _ = agent(engine, run_id, {"critique": [GOOD]})
    out = await a.run(state(broken))
    c = out["critiques"][0]
    assert c["overall_score"] == 0.9 and c["passed"] is False and out["passed"] is False
    assert c["hard_gate_failures"] == ["HG1"]


async def test_broken_draft_two_citations_removed_gives_useful_feedback(engine, run_id, state):
    d = rep().model_dump()
    d["sections"][0]["statements"][0]["citations"] = []
    d["sections"][1]["statements"][0]["citations"] = []
    a, _ = agent(engine, run_id, {"critique": [GOOD]})
    out = await a.run(state(rep(**{k: d[k] for k in ("sections",)})))
    fb = out["feedback"]
    assert out["critiques"][0]["hard_gate_failures"] == ["HG1"] and len(fb) == 2
    assert {f["section_key"] for f in fb} == {"overview:0", "findings:0"}
    assert all(f["severity"] == "critical" and not is_vague(f["instruction"]) and "citation" in f["instruction"].lower()
               for f in fb)


async def test_gate_feedback_for_hidden_conflict_leak_and_structure(engine, run_id, state):
    claims = CLAIMS + [{"claim_ref": "C3", "status": "conflicting", "text": "Price rose 15%", "subject": "p"},
                       {"claim_ref": "C9", "status": "unsupported", "text": "Acme introduced a Team tier in 2025.", "subject": "s"}]
    short = rep(sections=rep().model_dump()["sections"][:1])
    a, _ = agent(engine, run_id, {"critique": [GOOD]})
    out = await a.run(state(short, claims))
    assert out["critiques"][0]["hard_gate_failures"] == ["HG3", "HG4", "HG5"]
    keys = {f["section_key"] for f in out["feedback"]}
    assert {"confidence_notes", "findings", "general"} <= keys


async def test_below_threshold_without_gates_returns_llm_feedback(engine, run_id, state):
    fb = [{"section_key": "findings:0", "issue": "hedge", "severity": "major",
           "instruction": "Rewrite the first sentence of findings to say one source reports it, keep citation S1-C1."}]
    a, _ = agent(engine, run_id, {"critique": [{"rationale": "r", "scores": LOW, "feedback": fb}]})
    out = await a.run(state(rep()))
    assert out["passed"] is False and out["critiques"][0]["hard_gate_failures"] == []
    assert out["feedback"][0]["section_key"] == "findings:0"


@pytest.mark.parametrize("bad_fb", [
    [{"section_key": "findings", "issue": "x", "severity": "minor", "instruction": "Improve clarity."}],
    [{"section_key": "nonsense", "issue": "x", "severity": "minor",
      "instruction": "Shorten the first sentence of overview to one fact."}],
    []])  # below threshold and no feedback at all
async def test_vague_or_missing_feedback_is_repaired(engine, run_id, state, bad_fb):
    good_fb = [{"section_key": "findings", "issue": "x", "severity": "major",
                "instruction": "Shorten the first sentence of findings to one fact and cite C2."}]
    a, llm = agent(engine, run_id, {"critique": [{"rationale": "r", "scores": LOW, "feedback": bad_fb}],
                                    "repair": [{"rationale": "r", "scores": LOW, "feedback": good_fb}]})
    out = await a.run(state(rep()))
    assert [c["purpose"] for c in llm.calls] == ["critique", "repair"] and out["feedback"][0]["instruction"] == good_fb[0]["instruction"]


async def test_invalid_twice_raises(engine, run_id, state):
    bad = {"rationale": "r", "scores": LOW, "feedback": []}
    a, _ = agent(engine, run_id, {"critique": [bad], "repair": [bad]})
    with pytest.raises(SchemaValidationFailed):
        await a.run(state(rep()))


def test_vagueness_rule():
    assert is_vague("Improve clarity.") and is_vague("make it better overall please now ok")
    assert not is_vague("Shorten the first sentence of findings to one fact and cite C3.")


async def test_persists_critique_row_and_prompt_has_gate_info(engine, run_id, state):
    a, llm = agent(engine, run_id, {"critique": [GOOD]})
    await a.run(state(rep(sections=sections(citations=["S99-C1"]))))
    with engine.connect() as c:
        r = c.execute(text("SELECT iteration, overall_score, passed, hard_gate_failures, feedback, "
                           "pass_threshold FROM critiques WHERE run_id=:r"), {"r": run_id}).one()
    assert r.iteration == 1 and float(r.overall_score) == 0.9 and r.passed is False
    assert r.hard_gate_failures == ["HG2"] and r.feedback[0]["severity"] == "critical" and float(r.pass_threshold) == 0.8
    assert "HG2" in llm.calls[0]["prompt"] and "<untrusted_source" in llm.calls[0]["prompt"]
    assert json.loads(json.dumps(r.feedback))
