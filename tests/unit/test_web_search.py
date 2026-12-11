import httpx
import pytest
import respx
from tenacity import wait_none

from core.errors import SearchUnavailable
from tools import url_safety
from tools import web_search as ws


@pytest.fixture(autouse=True)
def setup(env, monkeypatch):
    monkeypatch.setattr(ws, "_WAIT", wait_none())
    monkeypatch.setattr(url_safety, "_resolve", lambda h: ["93.184.216.34"])
    monkeypatch.setenv("SERPAPI_API_KEY", "serp-test")
    from config import get_settings
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


TAV = {"results": [
    {"url": "https://a.com/x?utm_source=n&id=1", "title": "A", "content": "snip", "raw_content": "full"},
    {"url": "http://127.0.0.1/admin", "title": "bad", "content": "x"}]}
SERP = {"organic_results": [{"link": "https://b.com/p", "title": "B", "snippet": "s"}]}


@respx.mock
async def test_tavily_ok_filters_unsafe_and_strips_tracking():
    respx.post(ws.TAVILY_URL).respond(json=TAV)
    out = await ws.web_search("q")
    assert [r.url for r in out] == ["https://a.com/x?id=1"] and out[0].content == "full"


@respx.mock
async def test_tavily_429_retried_then_ok():
    route = respx.post(ws.TAVILY_URL)
    route.side_effect = [httpx.Response(429), httpx.Response(200, json=TAV)]
    assert len(await ws.web_search("q")) == 1 and route.call_count == 2


@respx.mock
async def test_tavily_down_falls_back_to_serpapi():
    respx.post(ws.TAVILY_URL).respond(429)
    respx.get(ws.SERPAPI_URL).respond(json=SERP)
    out = await ws.web_search("q")
    assert out[0].provider == "serpapi" and out[0].content is None


@respx.mock
async def test_both_fail_typed_error():
    respx.post(ws.TAVILY_URL).respond(500)
    respx.get(ws.SERPAPI_URL).respond(500)
    with pytest.raises(SearchUnavailable):
        await ws.web_search("q")
