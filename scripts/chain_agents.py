"""Live gate for the graph (Phase 8): one real query through the compiled LangGraph, then print what a
human must read: outcome, every critique, every conflict / low_confidence claim, the cost, the report.
Needs a real LLM key (GEMINI_API_KEY in .env) and TAVILY_API_KEY. Usage:
  PYTHONPATH=. python scripts/chain_agents.py "Compare Notion and Coda team pricing" [competitor_brief]"""
import asyncio
import sys
import time

from config import get_settings
from core import trace_service as ts
from core.events import EventBus
from core.llm_client import LLMClient, RunContext
from db.session import get_engine
from graph.workflow import build_graph, initial_state
from schemas.report_schema import FinalReport
from tools.report_render import to_markdown


async def main(query: str, rtype: str) -> None:
    s, engine = get_settings(), get_engine()
    if not s.llm_api_key:
        sys.exit(f"{s.llm_provider.upper()}_API_KEY is empty in .env; this script makes real LLM calls.")
    with engine.begin() as c:
        rid = str(ts.create_run(c, query, rtype))
    ctx = RunContext(max_cost_usd=s.run_max_cost_usd, run_id=rid,
                     deadline=time.monotonic() + s.run_timeout_seconds)
    t0 = time.monotonic()
    out = await build_graph(engine, LLMClient(s), ctx, EventBus(), s).ainvoke(
        initial_state(rid, query, rtype, {}, s))
    for c in out["critiques"]:
        print(f"revision {c['iteration']}: score={c['overall_score']} gates={c['hard_gate_failures']} passed={c['passed']}")
    print(f"\noutcome={out['outcome']} stop_reason={out.get('stop_reason')} error={out.get('error_code')} "
          f"warnings={[w['code'] for w in out['warnings']]}")
    print("\n--- claims to read by hand (conflicting / low_confidence) ---")
    for c in out.get("claims", []):
        if c["status"] in ("conflicting", "low_confidence"):
            print(f"[{c['status']}] {c['claim_ref']} conf={c['confidence']:.2f} {c['text']}\n    {c['rationale'][:200]}")
    print(f"\ncost ${ctx.spent_usd:.4f}, {time.monotonic() - t0:.0f}s, run {rid}")
    if "final_report" in out:
        print("\n" + to_markdown(FinalReport.model_validate(out["final_report"])))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "Compare Notion and Coda team pricing",
                     sys.argv[2] if len(sys.argv) > 2 else "competitor_brief"))
