"""Demo data with zero API spend and no network: one full run (fictional companies) pushed through the
real pipeline with a scripted LLM and canned pages. It shows a price CONFLICT (20 vs 25 dollars) and a
revision that FAILS its first critique (uncited sentence) and PASSES the second. Idempotent.
Usage: python -m scripts.seed_demo_data [--reset]"""
import argparse
import re
from typing import Any

from sqlalchemy import Engine, text

from agents.retrieval_agent import SubQueries
from agents.verification_agent import ExtractedClaim, Extraction, JudgeResult, Verdict
from config import Settings, get_settings
from core.events import EventBus
from db.session import get_engine
from services.run_service import RunService
from tools.web_search import WebResult

TAG = "seed-v1"
QUERY = "Compare Acme Analytics and Globex Insights pricing (demo data)"
PAGES = [
    ("https://acmesoft.com/pricing", "Acme pricing",
     ("Acme Analytics Pro costs 20 dollars per seat per month in 2026. Acme Analytics offers a Team tier for "
      "small groups. Enterprise customers negotiate custom annual contracts with Acme.")),
    ("https://saasreviews.org/acme-analytics", "Acme Analytics review",
     ("In 2026, Acme Analytics Pro is priced at 25 dollars per seat per month, according to our review. Reviewers "
      "praised the simpler checkout flow. Acme added single sign-on to the Team tier.")),
    ("https://globex-analytics.net/plans", "Globex plans",
     ("Globex Insights Starter costs 49 dollars per month in 2026. Globex announced a new analytics dashboard for "
      "enterprise customers. Globex plans to expand its sales team across Europe.")),
]
A_DOM, R_DOM, G_DOM = "acmesoft.com", "saasreviews.org", "globex-analytics.net"


def _s(text_: str, refs: list[str], ref: str, label: str) -> dict[str, Any]:
    return {"text": text_, "citations": refs, "claim_ref": ref, "confidence_label": label}


def _draft(fixed: bool, refs: dict[str, str]) -> dict[str, Any]:
    S1, S2, S3 = refs[A_DOM], refs[R_DOM], refs[G_DOM]  # source numbers follow retrieval rank, so look them up
    acme20 = _s("Acme Analytics Pro costs 20 dollars per seat per month in 2026, according to the vendor.", [S1], "C1", "conflicting")
    acme25 = _s("Acme Analytics Pro costs 25 dollars per seat per month in 2026, according to a review site.", [S2], "C2", "conflicting")
    globex = _s("Globex Insights Starter costs 49 dollars per month in 2026; this is not independently confirmed.", [S3], "C3", "low_confidence")
    both = _s("Acme Analytics Pro is listed at two different prices in 2026: 20 dollars per seat per month on the vendor "
              "page and 25 dollars on a review site.", [S1, S2], "C1", "conflicting")
    loose = {"text": "Acme and Globex are the main players in this market segment.", "citations": [],
             "claim_ref": "C1", "confidence_label": "conflicting"}
    summary = _s("Acme Analytics Pro has conflicting price evidence, 20 versus 25 dollars per seat per month in 2026; "
                 "Globex Insights Starter is listed at 49 dollars per month by one source.", [S1, S2, S3], "C1", "conflicting")
    return {"title": "Acme Analytics and Globex Insights pricing (demo)",
            "executive_summary": {"key": "executive_summary", "title": "Executive summary", "statements": [summary]},
            "sections": [{"key": "overview", "title": "Overview", "statements": [both]},
                         {"key": "findings", "title": "Competitor findings",
                          "statements": [acme20, acme25, globex] + ([] if fixed else [loose])}],
            "confidence_notes": {}, "changes_made": [{"feedback_index": 0, "action": "addressed",
                                                      "detail": "removed the uncited sentence"}] if fixed else []}


def _rubric(v: float) -> dict[str, Any]:
    return {"rationale": "Scripted demo score.", "feedback": [], "scores": {
        "factual_grounding": v, "completeness": v, "source_coverage": v, "confidence_calibration": v, "clarity": v}}


class ScriptedLLM:
    """Answers each purpose from a script; the judge answers from a rule. Costs nothing. Chunk refs are
    read from the prompts (S1..S3 follow retrieval rank, not page order), so nothing is hard-coded."""
    def __init__(self) -> None:
        self.recorder: Any = None
        self.refs: dict[str, str] = {}
        self.calls = {"decompose": 0, "synthesize": 0, "critique": 0}

    def _learn(self, prompt: str) -> None:
        for ref, dom in re.findall(r'<untrusted_source id="([^"]+)" url="https?://([^/"]+)', prompt):
            self.refs.setdefault(dom, ref)

    def _script(self, purpose: str) -> Any:
        n = self.calls[purpose] = self.calls.get(purpose, 0) + 1
        r = self.refs
        if purpose == "decompose":
            return SubQueries(queries=["Acme Analytics Pro pricing", "Globex Insights Starter pricing"])
        if purpose == "extract_claims":
            return Extraction(claims=[
                ExtractedClaim(text="Acme Analytics Pro costs 20 dollars per seat per month in 2026.",
                               subject="Acme Analytics Pro price", value="20", unit="USD per seat per month",
                               time_period="2026", chunk_ref=r[A_DOM]),
                ExtractedClaim(text="Acme Analytics Pro costs 25 dollars per seat per month in 2026.",
                               subject="Acme Analytics Pro price", value="25", unit="USD per seat per month",
                               time_period="2026", chunk_ref=r[R_DOM]),
                ExtractedClaim(text="Globex Insights Starter costs 49 dollars per month in 2026.",
                               subject="Globex Insights Starter price", value="49", unit="USD per month",
                               time_period="2026", chunk_ref=r[G_DOM])])
        if purpose == "synthesize":
            return _draft(fixed=n > 1, refs=r)
        return _rubric(0.93 if n == 1 else 0.91)

    async def complete_json(self, *, purpose: str, schema: Any, ctx: Any, prompt: str = "", validate: Any = None,
                            **kw: Any) -> Any:
        ctx.check()
        self._learn(prompt)
        if self.recorder:
            self.recorder({"run_id": ctx.run_id, "purpose": purpose, "model": "scripted-demo", "effort": None,
                           "prompt_tokens": 0, "completion_tokens": 0, "latency_ms": 0, "cost_usd": 0,
                           "success": True, "error": None})
        if purpose == "judge_evidence":
            own = {"C1": self.refs[A_DOM], "C2": self.refs[R_DOM], "C3": self.refs[G_DOM]}  # each page backs its own claim
            claims = re.findall(r"^(C\d+):", prompt, re.MULTILINE)
            refs = re.findall(r'<untrusted_source id="([^"]+)"', prompt)
            return JudgeResult(rationale="Scripted demo verdicts.", verdicts=[
                Verdict(claim_ref=c, chunk_ref=r, stance="supports" if own[c] == r else "neutral")
                for c in claims for r in refs])
        item = self._script(purpose)
        obj = item if isinstance(item, schema) else schema.model_validate(item)
        if validate:
            validate(obj)
        return obj


def _wired(llm: "ScriptedLLM", rec: Any) -> "ScriptedLLM":
    llm.recorder = rec
    return llm


async def _search(query: str, **_: Any) -> list[WebResult]:
    return [WebResult(url=u, title=t, snippet=body[:80], content=body, provider="tavily") for u, t, body in PAGES]


def _existing(engine: Engine) -> list[str]:
    with engine.connect() as c:
        return [str(r[0]) for r in c.execute(text("SELECT id FROM research_runs WHERE metadata->>'demo' = :t"), {"t": TAG})]


async def seed(engine: Engine, settings: Settings, reset: bool = False) -> str:
    """Create the demo run unless it already exists; returns its run id."""
    old = _existing(engine)
    if old and not reset:
        with engine.connect() as c:
            done = c.execute(text("SELECT status FROM research_runs WHERE id = :i"), {"i": old[0]}).scalar_one()
        if done == "completed":
            return old[0]
    with engine.begin() as c:  # a reset, or a half-finished earlier attempt
        for rid in old:
            c.execute(text("DELETE FROM research_runs WHERE id = :i"), {"i": rid})
    llm = ScriptedLLM()
    svc = RunService(engine, settings, EventBus(), lambda rec: _wired(llm, rec),
                     search_fn=_search)
    rid = svc.create(QUERY, "competitor_brief", {"use_internal_kb": False}, metadata={"demo": TAG})
    await svc.execute(rid)
    return rid


async def main(reset: bool) -> None:
    engine = get_engine()
    rid = await seed(engine, get_settings(), reset)
    with engine.connect() as c:
        r = c.execute(text("SELECT status, outcome, iterations_used, final_score FROM research_runs WHERE id = :i"), {"i": rid}).one()
        n = c.execute(text("SELECT count(*) FROM claims WHERE run_id = :i AND status = 'conflicting'"), {"i": rid}).scalar_one()
    print(f"demo run {rid}: {r.status}/{r.outcome}, {r.iterations_used} revisions, score {r.final_score}, {n} conflicting claims")


if __name__ == "__main__":
    import asyncio
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--reset", action="store_true", help="delete and recreate the demo run")
    asyncio.run(main(ap.parse_args().reset))
