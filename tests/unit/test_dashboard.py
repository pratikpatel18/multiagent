"""Dashboard helpers and API client, with mocked HTTP (no server, no Streamlit)."""
import json
import re
from pathlib import Path

import httpx
import pytest

from dashboard.api_client import ApiClient, ApiError
from dashboard.helpers import (
    agent_rows,
    escape_md,
    fmt_duration,
    loop_verdict,
    parse_sse,
    score_rows,
)


def client(handler):
    return ApiClient("http://t", "k", httpx.Client(base_url="http://t", transport=httpx.MockTransport(handler)))


def test_requests_carry_the_key_and_errors_use_the_envelope():
    seen = []

    def h(req):
        seen.append(req)
        if req.url.path == "/research/bad":
            return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "Run not found", "request_id": "r"}})
        return httpx.Response(200, json={"run_id": "x", "status": "queued"})
    c = client(h)
    assert c.get_run("x")["status"] == "queued" and seen[0].headers["x-api-key"] == "k"
    with pytest.raises(ApiError) as e:
        c.get_run("bad")
    assert (e.value.status, e.value.code, e.value.message) == (404, "NOT_FOUND", "Run not found")


def test_an_unreachable_or_non_json_api_gives_a_clean_error():
    def down(req):
        raise httpx.ConnectError("refused")
    with pytest.raises(ApiError) as e:
        client(down).list_runs()
    assert e.value.code == "UNREACHABLE" and "refused" not in e.value.message
    with pytest.raises(ApiError) as e2:
        client(lambda r: httpx.Response(502, text="<html>bad gateway</html>")).metrics()
    assert e2.value.code == "HTTP_ERROR"


def test_start_run_sends_the_options_and_upload_is_multipart():
    bodies = {}

    def h(req):
        bodies[req.url.path] = req
        return httpx.Response(201 if req.url.path == "/documents" else 202, json={})
    c = client(h)
    c.start_run("Compare A and B pricing", "competitor_brief", {"max_iterations": 2})
    assert json.loads(bodies["/research"].content) == {"query": "Compare A and B pricing", "report_type": "competitor_brief",
                                                       "options": {"max_iterations": 2}}
    c.upload("a.txt", b"hello", "A", "policy")
    assert b'filename="a.txt"' in bodies["/documents"].content and b"policy" in bodies["/documents"].content


def test_sse_is_parsed_and_comments_and_junk_are_skipped():
    lines = [": ping", "", "id: 1", "event: agent_started", 'data: {"agent": "retrieval"}', "",
             "event: broken", "data: {not json", "", "event: run_finished", 'data: {"status": "completed"}', ""]
    assert list(parse_sse(lines)) == [("agent_started", {"agent": "retrieval"}), ("run_finished", {"status": "completed"})]


def test_events_stream_then_stop_at_run_finished():
    body = ("event: agent_started\ndata: {\"agent\": \"retrieval\"}\n\n"
            "event: run_finished\ndata: {\"status\": \"completed\"}\n\nevent: late\ndata: {}\n\n")
    c = client(lambda r: httpx.Response(200, text=body, headers={"content-type": "text/event-stream"}))
    assert [e for e, _ in c.events("x")] == ["agent_started", "run_finished"]


def test_events_fall_back_to_polling_when_the_stream_is_unavailable():
    polls = iter(["running", "running", "completed"])

    def h(req):
        if req.url.path.endswith("/stream"):
            return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "no", "request_id": "r"}})
        return httpx.Response(200, json={"status": next(polls), "outcome": "passed"})
    got = list(client(h).events("x", poll_seconds=0))
    assert [e for e, _ in got] == ["tick", "tick", "run_finished"] and got[-1][1]["outcome"] == "passed"


def test_markdown_in_source_derived_text_is_neutralised():
    nasty = "![x](http://evil/p.png) [click](javascript:alert(1)) <script>x</script> $E=mc^2$ :smile: **bold**"
    out = escape_md(nasty)
    assert not re.search(r"(?<!\\)[\[\]()<>$*:]", out)  # every special character is backslash-escaped


def test_the_dashboard_never_renders_untrusted_text_as_html():
    for f in Path("dashboard").rglob("*.py"):
        assert "unsafe_allow_html" not in f.read_text(encoding="utf-8"), f


def test_view_models():
    revs = [{"revision": 1, "critique": {"overall_score": 0.6, "passed": False, "hard_gate_failures": ["HG1"]}},
            {"revision": 2, "critique": None},
            {"revision": 3, "critique": {"overall_score": 0.9, "passed": True, "hard_gate_failures": []}}]
    assert score_rows(revs) == [{"revision": 1, "score": 0.6, "passed": False, "gate_failures": "HG1"},
                                {"revision": 3, "score": 0.9, "passed": True, "gate_failures": "none"}]
    assert loop_verdict({"outcome": "passed"}, 3) == "Passed at revision 3"
    assert "human" in loop_verdict({"outcome": "best_effort"}, 2)
    assert fmt_duration(None) == "-" and fmt_duration(4200) == "4.2s" and fmt_duration(125000) == "2m 5s"
    steps = [{"agent": "critique"}, {"agent": "retrieval"}, {"agent": "critique"}]
    assert [(r["agent"], len(r["steps"])) for r in agent_rows(steps)] == [("retrieval", 1), ("critique", 2)]
