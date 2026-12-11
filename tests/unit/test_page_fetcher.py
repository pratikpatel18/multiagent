import httpx
import pytest
import respx

from tools import page_fetcher as pf
from tools import url_safety

U = "https://site.com/page"


@pytest.fixture(autouse=True)
def dns(monkeypatch):
    monkeypatch.setattr(url_safety, "_resolve", lambda h: ["93.184.216.34"])


def html(body="<html><body><script>x()</script><p>Hello world</p></body></html>", **h):
    return httpx.Response(200, text=body, headers={"content-type": "text/html", **h})


@respx.mock
async def test_ok_extracts_text():
    respx.get("https://site.com/robots.txt").respond(404)
    respx.get(U).mock(return_value=html())
    assert await pf.fetch_page(U) == "Hello world"


@respx.mock
async def test_redirect_to_private_ip_blocked():
    respx.get("https://site.com/robots.txt").respond(404)
    respx.get(U).respond(302, headers={"location": "http://10.0.0.5/secret"})
    private = respx.get("http://10.0.0.5/secret").respond(200, text="secret")
    assert await pf.fetch_page(U) is None and not private.called


@respx.mock
async def test_oversize_nonhtml_timeout_and_robots():
    respx.get("https://site.com/robots.txt").respond(404)
    respx.get(U).mock(return_value=html(**{"content-length": str(pf.MAX_BYTES + 1)}))
    assert await pf.fetch_page(U) is None
    respx.get(U).mock(return_value=html(body="x" * (pf.MAX_BYTES + 10)))
    assert await pf.fetch_page(U) is None
    respx.get(U).mock(return_value=httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"}))
    assert await pf.fetch_page(U) is None
    respx.get(U).mock(side_effect=httpx.ReadTimeout("slow"))
    assert await pf.fetch_page(U) is None


@respx.mock
async def test_robots_disallow():
    respx.get("https://site.com/robots.txt").respond(200, text="User-agent: *\nDisallow: /")
    page = respx.get(U).mock(return_value=html())
    assert await pf.fetch_page(U) is None and not page.called
