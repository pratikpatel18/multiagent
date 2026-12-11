import pytest

from tools import url_safety as u


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    monkeypatch.setattr(u, "_resolve", lambda h: ["10.0.0.9"] if h == "internal.test" else ["93.184.216.34"])


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://10.0.0.5/x", "http://169.254.169.254/latest/meta-data",
    "file:///etc/passwd", "ftp://example.com", "http://[::1]/", "http://internal.test/", "http:///x",
])
def test_unsafe(url):
    assert not u.is_safe_url(url)


def test_safe():
    assert u.is_safe_url("https://example.com/a?b=1")


def test_domains_and_groups():
    assert u.registrable_domain("https://www.bbc.co.uk/news") == "bbc.co.uk"
    assert u.registrable_domain("blog.example.com") == "example.com"
    assert u.publisher_group("https://www.prnewswire.com/x") == "wire"
    assert u.publisher_group("https://a.example.com/x") == "example.com"


def test_strip_tracking_and_hash():
    assert u.strip_tracking("https://a.com/p?id=3&utm_source=x&fbclid=1#frag") == "https://a.com/p?id=3"
    assert u.content_hash("Hello  World") == u.content_hash("hello world")
