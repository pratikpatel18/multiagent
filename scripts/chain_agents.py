"""Phase 7 live gate: run the four agents by hand (no graph) on one real query and print what a
human must read: every conflict, every low_confidence claim, the cost, and the report.
Needs a real LLM key (GEMINI_API_KEY in .env) and TAVILY_API_KEY. Usage:
  PYTHONPATH=. python scripts/chain_agents.py "Compare Notion and Coda team pricing" [competitor_brief]"""
import asyncio
import sys

from agents.critique_agent import CritiqueAgent
from agents.retrieval_agent import RetrievalAgent
from agents.synthesis_agent import SynthesisAgent
from agents.verification_agent import VerificationAgent
from config import get_settings
from core import trace_service as ts
from core.events import EventBus
from core.llm_client import LLMClient, RunContext
from db.session import get_engine
from schemas.report_schema import Report
from tools.report_render import to_markdown


async def main(query: str, rtype: str) -> None:
    s, engine = get_settings(), get_engine()
    if not s.llm_api_key:
        sys.exit(f"{s.llm_provider.upper()}_API_KEY is empty in .env; this script makes real LLM calls.")
    with engine.begin() as c:
        rid = str(ts.create_run(c, query))
    ctx, bus = RunContext(max_cost_usd=s.run_max_cost_usd, run_id=rid), EventBus()
    llm = LLMClient(s)
    st: dict = {"run_id": rid, "query": query, "report_type": rtype, "options": {}, "iteration": 0}
    for agent in (RetrievalAgent, VerificationAgent):
        st.update(await agent(engine, llm, ctx, bus, s).run(st))
    for _ in range(s.max_revisions):
        out = await SynthesisAgent(engine, llm, ctx, bus, s).run(st)
        st.update(drafts=[*st.get("drafts", []), *out["drafts"]], iteration=out["iteration"],
                  step_counter=out["step_counter"])
        out = await CritiqueAgent(engine, llm, ctx, bus, s).run(st)
        st.update(critiques=[*st.get("critiques", []), *out["critiques"]], feedback=out["feedback"],
                  passed=out["passed"], step_counter=out["step_counter"])
        c = out["critiques"][0]
        print(f"revision {st['iteration']}: score={c['overall_score']} gates={c['hard_gate_failures']} passed={c['passed']}")
        if out["passed"]:
            break
    print("\n--- claims to read by hand (conflicting / low_confidence) ---")
    for c in st["claims"]:
        if c["status"] in ("conflicting", "low_confidence"):
            print(f"[{c['status']}] {c['claim_ref']} conf={c['confidence']:.2f} {c['text']}\n    {c['rationale'][:200]}")
    print(f"\ncost ${ctx.spent_usd:.4f}, run {rid}\n\n" + to_markdown(Report.model_validate(st["drafts"][-1])))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "Compare Notion and Coda team pricing",
                     sys.argv[2] if len(sys.argv) > 2 else "competitor_brief"))
