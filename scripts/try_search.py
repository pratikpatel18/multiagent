"""Phase 2 gate: one real search. Needs .env with TAVILY_API_KEY (+ the other required vars).
Run: python -m scripts.try_search "your query"
"""
import asyncio
import sys

from tools.web_search import web_search


async def main(q: str) -> None:
    for r in await web_search(q, max_results=5):
        print(f"[{r.provider}] {r.title}\n  {r.url}\n  {(r.content or r.snippet)[:150]!r}")


if __name__ == "__main__":
    asyncio.run(main(" ".join(sys.argv[1:]) or "OpenAI pricing 2026"))
