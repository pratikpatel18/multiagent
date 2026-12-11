"""SSRF-safe page text for snippet-only search results. Failure returns None."""
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from tools.url_safety import is_safe_url

MAX_BYTES = 2 * 1024 * 1024
MAX_HOPS = 5
TIMEOUT = 10.0
UA = "multiagent-research-bot"


async def _get(client: httpx.AsyncClient, url: str) -> tuple[httpx.Response, bytes] | None:
    """GET with manual redirects; every hop is validated. Returns (response, body) or None."""
    for _ in range(MAX_HOPS + 1):
        if not is_safe_url(url):
            return None
        async with client.stream("GET", url, follow_redirects=False, timeout=TIMEOUT,
                                 headers={"User-Agent": UA}) as r:
            if r.is_redirect:
                loc = r.headers.get("location")
                if not loc:
                    return None
                url = urljoin(url, loc)
                continue
            if r.status_code != 200:
                return r, b""
            if int(r.headers.get("content-length") or 0) > MAX_BYTES:
                return None
            body = b""
            async for part in r.aiter_bytes():
                body += part
                if len(body) > MAX_BYTES:
                    return None
            return r, body
    return None


async def _allowed(client: httpx.AsyncClient, url: str) -> bool:
    p = urlsplit(url)
    got = await _get(client, f"{p.scheme}://{p.netloc}/robots.txt")
    if got is None or got[0].status_code != 200:
        return True  # no readable robots.txt: allowed
    rp = RobotFileParser()
    rp.parse(got[1].decode("utf-8", "ignore").splitlines())
    return rp.can_fetch(UA, url)


async def fetch_page(url: str, client: httpx.AsyncClient | None = None) -> str | None:
    own = client is None
    client = client or httpx.AsyncClient()  # fresh client: no shared cookies
    try:
        if not await _allowed(client, url):
            return None
        got = await _get(client, url)
        if got is None or got[0].status_code != 200:
            return None
        r, body = got
        ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if ctype not in ("text/html", "text/plain", "application/xhtml+xml"):
            return None
        text = body.decode(r.encoding or "utf-8", "ignore")
        if ctype != "text/plain":
            soup = BeautifulSoup(text, "html.parser")
            for t in soup(["script", "style", "nav", "footer", "header", "aside", "noscript"]):
                t.decompose()
            text = soup.get_text(" ", strip=True)
        return text.strip() or None
    except (httpx.HTTPError, ValueError):
        return None
    finally:
        if own:
            await client.aclose()
