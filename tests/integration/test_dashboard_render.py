"""Phase 13 gate: the seeded demo renders in every dashboard view without errors (Streamlit AppTest,
real API app and database, no network)."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from config import Settings
from dashboard.api_client import ApiClient
from scripts import seed_demo_data as seed
from tests.integration.test_api_core import KEY

APP = Path(__file__).resolve().parents[2] / "dashboard" / "app.py"


@pytest.fixture
async def demo(make_app, engine):
    app, _ = make_app()
    rid = await seed.seed(engine, Settings(_env_file=None))
    http = TestClient(app, base_url="http://t")
    yield ApiClient("http://t", KEY["X-API-Key"], http), rid
    http.close()


def run_app(c, **state):
    at = AppTest.from_file(str(APP), default_timeout=60)
    at.session_state["client"] = c
    for k, v in state.items():
        at.session_state[k] = v
    return at.run()


def texts(at):
    out = [e.value for e in at.markdown] + [e.value for e in at.caption] + [e.value for e in at.subheader] + [e.value for e in at.header]
    return "\n".join(out)


async def test_the_seeded_run_renders_report_conflicts_loop_and_trace(demo):
    c, rid = demo
    at = run_app(c, run_id=rid)
    assert not at.exception, at.exception
    body = texts(at)
    assert "Passed at revision 2" in [s.value for s in at.success]
    assert "Acme Analytics and Globex Insights pricing" in body
    assert "20 dollars" in body and "25 dollars" in body  # both sides of the conflict are on screen
    assert any(t.label == "Critique loop" for t in at.tabs) and len(at.tabs) == 5
    assert len(at.columns) > 0 and at.get("popover")  # citations are clickable popovers
    assert [m.label for m in at.metric][:4] == ["Score", "Time", "Cost", "Sources cited"]
    assert {b.label for b in at.get("download_button")} == {"Markdown", "Word (.docx)", "JSON"}


async def test_spot_check_label_is_saved_from_the_dashboard(demo, engine):
    from sqlalchemy import text
    c, rid = demo
    at = run_app(c, run_id=rid)
    form_claim = next(s for s in at.selectbox if s.label == "Claim")
    form_claim.select("C1")
    next(b for b in at.button if b.label == "Save label").click()
    at.run()
    assert not at.exception, at.exception
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM claim_labels")).scalar_one() == 1


async def test_history_documents_and_metrics_pages_render(demo):
    c, _ = demo
    at = run_app(c)
    assert not at.exception and at.title[0].value == "Research"
    for page, title in (("History", "History"), ("Documents", "Documents"), ("Metrics", "Metrics")):
        at.sidebar.radio[0].set_value(page).run()
        assert not at.exception, (page, at.exception)
        assert at.title[0].value == title
    assert any(m.label == "Completed runs" for m in at.metric)
    at.sidebar.radio[0].set_value("History").run()
    next(b for b in at.button if b.label == "Open").click().run()  # "Open" jumps to the run on the Research page
    assert at.title[0].value == "Research" and "Passed at revision 2" in [s.value for s in at.success]


async def test_the_dashboard_says_so_when_the_api_is_down():
    import httpx

    def down(req):
        raise httpx.ConnectError("refused")
    at = run_app(ApiClient("http://t", "k", httpx.Client(base_url="http://t", transport=httpx.MockTransport(down))))
    assert [e.value for e in at.error] == ["Cannot reach the API. Check API_BASE_URL and that the server is running."]


async def test_the_evidence_endpoints_send_numbers_not_strings(demo):
    c, rid = demo  # regression: NUMERIC columns used to arrive as "0.82", which broke any client doing arithmetic
    assert all(isinstance(x["confidence"], float) for x in c.claims(rid))
    assert all(isinstance(s["cost_usd"], float) for s in c.trace(rid))
    src = c._json("GET", f"/research/{rid}/sources", params={"include_chunks": "true"})["sources"]
    assert all(isinstance(s["reliability_score"], float) for s in src)
    assert all(isinstance(ch["retrieval_score"], float) for s in src for ch in s["chunks"])
