"""SSRF guard and URL/domain helpers."""
import hashlib
import ipaddress
import re
import socket
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import tldextract
import yaml

# Offline: use the bundled public-suffix snapshot, never fetch the list.
_extract = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)
_GROUPS_FILE = Path(__file__).resolve().parent.parent / "config" / "publisher_groups.yaml"
_TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|mc_cid|mc_eid|ref|ref_src|igshid|_hsenc|_hsmi)$", re.IGNORECASE)


def _resolve(host: str) -> list[str]:
    return [str(i[4][0]) for i in socket.getaddrinfo(host, None)]


def _ip_ok(ip: str) -> bool:
    a = ipaddress.ip_address(ip.split("%")[0])
    return a.is_global and not a.is_multicast  # excludes private, loopback, link-local, metadata


def is_safe_url(url: str) -> bool:
    # shortcut: DNS is resolved here and again by the HTTP client, so DNS rebinding is not
    # fully closed; upgrade by pinning the resolved IP in the transport.
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if parts.scheme not in ("http", "https") or not host:
            return False
        try:
            return _ip_ok(host)
        except ValueError:
            pass  # not an IP literal
        ips = _resolve(host)
        return bool(ips) and all(_ip_ok(i) for i in ips)
    except (OSError, ValueError):
        return False


def registrable_domain(url_or_host: str) -> str:
    host = urlsplit(url_or_host).hostname if "//" in url_or_host else url_or_host
    r = _extract(host or "")
    return r.top_domain_under_public_suffix or (host or "")


@lru_cache
def _groups() -> dict[str, str]:
    return yaml.safe_load(_GROUPS_FILE.read_text(encoding="utf-8")) or {}


def publisher_group(url: str) -> str:
    d = registrable_domain(url)
    return _groups().get(d, d)


def strip_tracking(url: str) -> str:
    p = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _TRACKING.match(k)]
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(q), ""))


def content_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.lower().split()).encode()).hexdigest()


_NEWS = {"reuters.com", "apnews.com", "bbc.com", "bbc.co.uk", "nytimes.com", "wsj.com", "ft.com",
         "bloomberg.com", "theguardian.com", "cnbc.com", "washingtonpost.com", "economist.com"}
_BLOGS = {"medium.com", "substack.com", "wordpress.com", "blogspot.com"}


def reliability_prior(domain: str, origin: str) -> float:
    """Documented heuristic prior (AGENTS.md section 4), not a measurement."""
    d = domain.lower()
    if origin == "internal":
        return 0.9
    if not d:
        return 0.4
    if d.endswith((".gov", ".edu")) or ".gov." in d or ".edu." in d:
        return 0.8
    if d in _NEWS:
        return 0.8
    if d in _BLOGS or "blog" in d:
        return 0.5
    return 0.6
