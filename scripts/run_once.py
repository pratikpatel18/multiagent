"""First live end-to-end: one question through the whole system, then print what a human must read
(outcome, critiques, conflicting / low_confidence claims, cost, time, report). Needs GEMINI_API_KEY
and TAVILY_API_KEY in .env and a running Postgres with the schema. Usage:
  PYTHONPATH=. python scripts/run_once.py "Compare Notion and Coda team pricing" [competitor_brief]"""
import asyncio
import sys

from sqlalchemy import text

from config import get_settings
from core.logging_setup import setup_logging
from db.session import get_engine
from services.run_service import RunService


async def main(query: str, rtype: str) -> None:
    s = get_settings()
    setup_logging(s.log_level)
    if not s.llm_api_key:
        sys.exit(f"{s.llm_provider.upper()}_API_KEY is empty in .env; this script makes real LLM calls.")
    engine = get_engine()
    svc = RunService(engine, s)
    svc.recover_orphans()
    rid = svc.create(query, rtype)
    await svc.execute(rid)
    with engine.connect() as c:
        run = c.execute(text("SELECT status, outcome, error_code, iterations_used, final_score, total_cost_usd, "
                             "total_input_tokens, total_output_tokens, duration_ms, warnings FROM research_runs "
                             "WHERE id = :r"), {"r": rid}).one()
        print(f"run {rid}\nstatus={run.status} outcome={run.outcome} error={run.error_code} "
              f"iterations={run.iterations_used} score={run.final_score}\n"
              f"cost=${run.total_cost_usd} tokens={run.total_input_tokens}in/{run.total_output_tokens}out "
              f"time={(run.duration_ms or 0) / 1000:.0f}s warnings={[w['code'] for w in run.warnings]}")
        for r in c.execute(text("SELECT iteration, overall_score, hard_gate_failures, passed FROM critiques "
                                "WHERE run_id = :r ORDER BY iteration"), {"r": rid}):
            print(f"  revision {r.iteration}: score={r.overall_score} gates={r.hard_gate_failures} passed={r.passed}")
        print("\n--- claims to read by hand (conflicting / low_confidence) ---")
        for r in c.execute(text("SELECT status, claim_ref, confidence, text FROM claims WHERE run_id = :r "
                                "AND status IN ('conflicting', 'low_confidence') ORDER BY claim_ref"), {"r": rid}):
            print(f"[{r.status}] {r.claim_ref} conf={r.confidence:.2f} {r.text}")
        md = c.execute(text("SELECT markdown FROM reports WHERE run_id = :r"), {"r": rid}).scalar()
    print("\n" + (md or "(no report)"))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "Compare Notion and Coda team pricing",
                     sys.argv[2] if len(sys.argv) > 2 else "competitor_brief"))
