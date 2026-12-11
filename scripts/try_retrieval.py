"""Phase 3 gate: one live retrieval. Uses the real LLM for decomposition when ANTHROPIC_API_KEY is
a real key; otherwise decomposition falls back to the original query. Needs local Postgres.
Run: python -m scripts.try_retrieval "your query"
"""
import asyncio
import sys

from sqlalchemy import text

from agents.retrieval_agent import RetrievalAgent
from config import get_settings
from core import trace_service as ts
from core.errors import SchemaValidationFailed
from core.events import EventBus
from core.llm_client import LLMClient, RunContext
from db.session import get_engine


class NoLLM:
    async def complete_json(self, **kw):
        raise SchemaValidationFailed("no Anthropic key; using the original query")


async def main(q: str) -> None:
    s, engine = get_settings(), get_engine()
    real = s.anthropic_api_key.get_secret_value().startswith("sk-ant-") and "placeholder" not in \
        s.anthropic_api_key.get_secret_value()
    with engine.begin() as c:
        rid = str(ts.create_run(c, q))
    try:
        ctx = RunContext(max_cost_usd=0.05, run_id=rid)
        agent = RetrievalAgent(engine, LLMClient() if real else NoLLM(), ctx, EventBus(), s)
        out = await agent.run({"run_id": rid, "query": q, "report_type": "competitor_brief",
                               "options": {}})
        print("sub_queries:", out["sub_queries"], "| warnings:", [w["code"] for w in out["warnings"]])
        print(f"cost ${ctx.spent_usd:.4f}")
        for c in out["chunks"]:
            print(f"[{c['chunk_ref']}] {c['domain']} score={c['retrieval_score']:.2f} "
                  f"dup={c['duplicate_of']}\n    {c['text'][:140]!r}")
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM research_runs WHERE id = :i"), {"i": rid})


if __name__ == "__main__":
    asyncio.run(main(" ".join(sys.argv[1:]) or "Compare Notion and Coda team pricing"))
