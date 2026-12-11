"""Tavily search with SerpAPI fallback. Only module that talks to search providers."""
import httpx
from pydantic import BaseModel
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from config import get_settings
from core.errors import SearchUnavailable
from tools.url_safety import is_safe_url, strip_tracking

TAVILY_URL = "https://api.tavily.com/search"
SERPAPI_URL = "https://serpapi.com/search.json"
_WAIT = wait_exponential_jitter(initial=1, max=8)  # tests replace with wait_none()
_TIMEOUT = 15.0


class WebResult(BaseModel):
    url: str
    title: str
    snippet: str = ""
    content: str | None = None  # full page text when the provider returns it
    published_at: str | None = None
    provider: str


def _transient(e: BaseException) -> bool:
    if isinstance(e, httpx.HTTPStatusError):
        return e.response.status_code == 429 or e.response.status_code >= 500
    return isinstance(e, httpx.TransportError)


async def _request(client: httpx.AsyncClient, method: str, url: str, **kw) -> dict:
    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(3), wait=_WAIT, retry=retry_if_exception(_transient), reraise=True
    ):
        with attempt:
            r = await client.request(method, url, timeout=_TIMEOUT, **kw)
            r.raise_for_status()
            return r.json()
    raise AssertionError("unreachable")


async def _tavily(client, q, n, inc, exc) -> list[WebResult]:
    s = get_settings()
    data = await _request(
        client, "POST", TAVILY_URL,
        headers={"Authorization": f"Bearer {s.tavily_api_key.get_secret_value()}"},
        json={"query": q, "search_depth": "advanced", "max_results": n,
              "include_raw_content": True, "include_domains": inc, "exclude_domains": exc})
    return [WebResult(url=r["url"], title=r.get("title") or r["url"], snippet=r.get("content") or "",
                      content=r.get("raw_content"), published_at=r.get("published_date"),
                      provider="tavily") for r in data.get("results", [])]


async def _serpapi(client, q, n, inc, exc) -> list[WebResult]:
    key = get_settings().serpapi_api_key.get_secret_value()
    sites = " ".join([f"site:{d}" for d in inc[:1]] + [f"-site:{d}" for d in exc])
    data = await _request(client, "GET", SERPAPI_URL,
                          params={"engine": "google", "q": f"{q} {sites}".strip(), "num": n,
                                  "api_key": key})
    return [WebResult(url=r["link"], title=r.get("title") or r["link"], snippet=r.get("snippet") or "",
                      published_at=r.get("date"), provider="serpapi")
            for r in data.get("organic_results", [])]


async def web_search(
    query: str, max_results: int = 8, include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None, client: httpx.AsyncClient | None = None,
) -> list[WebResult]:
    inc, exc = include_domains or [], exclude_domains or []
    own = client is None
    client = client or httpx.AsyncClient()
    try:
        try:
            results = await _tavily(client, query, max_results, inc, exc)
        except (httpx.HTTPError, ValueError, KeyError) as first:
            if not get_settings().serpapi_api_key.get_secret_value():
                raise SearchUnavailable(f"Tavily failed: {first.__class__.__name__}") from first
            try:
                results = await _serpapi(client, query, max_results, inc, exc)
            except (httpx.HTTPError, ValueError, KeyError) as second:
                raise SearchUnavailable(
                    f"Tavily and SerpAPI failed: {second.__class__.__name__}") from second
    finally:
        if own:
            await client.aclose()
    safe = []
    for r in results:
        if is_safe_url(r.url):
            r.url = strip_tracking(r.url)
            safe.append(r)
    return safe
