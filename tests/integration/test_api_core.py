"""Phase 10 gate: auth, rate limits, idempotency, response shapes and the error envelope, through ASGI."""
import time
import uuid

import httpx
import pytest
from fastapi import APIRouter
from sqlalchemy import text

from api.deps import hash_key, seed_api_key
from api.main import create_app
from config import Settings
from core import trace_service as ts
from services.run_service import RunService
from tests.integration import test_graph as tg
from tests.integration.test_run_service import service
from tests.unit.test_retrieval_agent import search_returning
from tools.faiss_retriever import FaissRetriever

KEY = {"X-API-Key": "apikey"}  # conftest sets API_KEY=apikey
QUERY = {"query": "Compare Acme and Globex pricing"}


@pytest.fixture
def make_app(engine, tmp_path):
    seed_api_key(engine, "apikey", 10)
    clients = []

    def make(run_service=None, **settings):
        s = Settings(_env_file=None, **settings)
        svc = run_service or RunService(engine, s)
        svc.start = lambda rid: None  # type: ignore[method-assign]  # most tests only need the queued row
        faiss = FaissRetriever(tmp_path / "idx", embed=lambda t: __import__("numpy").zeros((len(t), 384), "float32"))
        app = create_app(s, engine, svc, faiss)
        app.state.model_loaded = True
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t")
        clients.append(c)
        return app, c
    yield make
    with engine.begin() as c:
        c.execute(text("DELETE FROM research_runs"))
        c.execute(text("DELETE FROM api_keys"))


def err(r, status, code):
    assert r.status_code == status, r.text
    e = r.json()["error"]
    assert set(e) == {"code", "message", "details", "request_id"} and e["code"] == code
    assert e["request_id"] == r.headers["X-Request-ID"] and "Traceback" not in r.text
    return e


async def test_missing_wrong_and_revoked_keys_are_401(make_app, engine):
    _, c = make_app()
    err(await c.get("/research"), 401, "UNAUTHORIZED")
    err(await c.get("/research", headers={"X-API-Key": "nope"}), 401, "UNAUTHORIZED")
    with engine.begin() as conn:
        conn.execute(text("UPDATE api_keys SET revoked_at = now() WHERE key_hash = :h"), {"h": hash_key("apikey")})
    err(await c.get("/research", headers=KEY), 401, "KEY_REVOKED")
    assert (await c.get("/health")).status_code in (200, 503)  # the one open route


async def test_post_returns_202_fast_with_links_and_validates_input(make_app, engine):
    _, c = make_app()
    t0 = time.monotonic()
    r = await c.post("/research", headers=KEY, json={**QUERY, "metadata": {"by": "me"}, "options": {"max_iterations": 2}})
    assert r.status_code == 202 and time.monotonic() - t0 < 0.5
    body, rid = r.json(), r.json()["run_id"]
    assert body["status"] == "queued" and body["report_type"] == "competitor_brief"
    assert body["links"] == {"self": f"/research/{rid}", "stream": f"/research/{rid}/stream",
                             "trace": f"/research/{rid}/trace", "report": f"/research/{rid}/report"}
    with engine.connect() as conn:
        run = ts.get_run(conn, uuid.UUID(rid))
    assert run["metadata"] == {"by": "me"} and run["max_iterations"] == 2
    assert run["config"] == {"options": {"max_iterations": 2}}  # only what the client chose
    e = err(await c.post("/research", headers=KEY, json={"query": "abc"}), 422, "VALIDATION_ERROR")
    assert e["details"][0]["field"] == "query"
    err(await c.post("/research", headers={**KEY, "Content-Type": "application/json"}, content="{nope"), 400, "BAD_REQUEST")


async def test_eleventh_post_in_a_minute_is_429_with_retry_after(make_app):
    _, c = make_app(max_concurrent_runs=100)
    for i in range(10):
        r = await c.post("/research", headers=KEY, json=QUERY)
        assert r.status_code == 202
        assert r.headers["X-RateLimit-Limit"] == "10" and r.headers["X-RateLimit-Remaining"] == str(9 - i)
    r = await c.post("/research", headers=KEY, json=QUERY)
    err(r, 429, "RATE_LIMITED")
    assert 1 <= int(r.headers["Retry-After"]) <= 60 and r.headers["X-RateLimit-Remaining"] == "0"


async def test_concurrency_cap_is_too_many_runs(make_app):
    _, c = make_app(max_concurrent_runs=2)
    for _ in range(2):
        assert (await c.post("/research", headers=KEY, json=QUERY)).status_code == 202
    err(await c.post("/research", headers=KEY, json=QUERY), 429, "TOO_MANY_RUNS")


async def test_idempotency_key_returns_the_same_run_for_24_hours(make_app, engine):
    _, c = make_app(max_concurrent_runs=100)
    h = {**KEY, "Idempotency-Key": "abc-1"}
    a, b = (await c.post("/research", headers=h, json=QUERY)).json(), (await c.post("/research", headers=h, json=QUERY)).json()
    assert a["run_id"] == b["run_id"]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM research_runs")).scalar_one() == 1
    with engine.begin() as conn:
        conn.execute(text("UPDATE research_runs SET created_at = now() - interval '25 hours'"))
    again = (await c.post("/research", headers=h, json=QUERY)).json()
    assert again["run_id"] != a["run_id"]


async def test_detail_shapes_for_running_completed_and_failed_runs(make_app, engine):
    # completed: a real run through the service with scripted answers
    llm = tg.make_llm([tg.uncited(), tg.clean()], [tg.bad(0.95), tg.bad(0.9)])
    svc = service(engine, llm)
    _, c = make_app(run_service=svc)
    done = svc.create(QUERY["query"])
    await svc.execute(done)
    d = (await c.get(f"/research/{done}", headers=KEY)).json()
    assert (d["status"], d["outcome"], d["iterations_used"], d["final_score"], d["passed_critique"]) == (
        "completed", "passed", 2, 0.9, True)
    assert {"duration_ms", "tokens_in", "tokens_out", "total_cost_usd", "search_calls",
            "independent_sources_cited", "claims"} <= set(d["metrics"])
    assert d["metrics"]["independent_sources_cited"] >= 2 and d["metrics"]["claims"]["verified"] == 1
    assert d["report"]["revision"] == 2 and d["warnings"] == [] and "error" not in d and "progress" not in d
    # failed: no sources
    svc2 = service(engine, tg.make_llm([], []), search=search_returning())
    _app2, c2 = make_app(run_service=svc2)
    bad = svc2.create(QUERY["query"])
    await svc2.execute(bad)
    f = (await c2.get(f"/research/{bad}", headers=KEY)).json()
    assert f["status"] == "failed" and f["error"]["code"] == "NO_SOURCES_FOUND" and f["error"]["message"]
    assert "report" not in f and "metrics" not in f
    # running: progress from the trace
    run = svc2.create(QUERY["query"])
    with engine.begin() as conn:
        ts.update_status(conn, uuid.UUID(run), "running")
        ts.open_trace(conn, run, 1, "retrieval", 0, "1.0", {})
    p = (await c2.get(f"/research/{run}", headers=KEY)).json()
    assert p["status"] == "running" and p["progress"] == {"current_agent": "retrieval", "iteration": 0,
                                                          "steps_completed": 0, "sub_queries": []}


async def test_list_filters_sorts_and_paginates(make_app, engine):
    app, c = make_app()
    svc = app.state.run_service
    ids = [svc.create(f"query number {i} about pricing") for i in range(3)]
    with engine.begin() as conn:
        conn.execute(text("UPDATE research_runs SET status = 'completed', outcome = 'passed', final_score = 0.5, "
                          "duration_ms = 10 WHERE id = :i"), {"i": ids[0]})
        conn.execute(text("UPDATE research_runs SET status = 'completed', outcome = 'best_effort', final_score = 0.9, "
                          "duration_ms = 5 WHERE id = :i"), {"i": ids[1]})
    r = (await c.get("/research?status=completed&sort=-final_score", headers=KEY)).json()
    assert r["total"] == 2 and [i["run_id"] for i in r["items"]] == [ids[1], ids[0]]
    assert {"run_id", "query", "report_type", "status", "outcome", "final_score", "iterations_used", "duration_ms",
            "total_cost_usd", "created_at", "completed_at"} == set(r["items"][0])
    assert (await c.get("/research?q=NUMBER 2", headers=KEY)).json()["total"] == 1
    page = (await c.get("/research?limit=1&offset=1&sort=created_at", headers=KEY)).json()
    assert page["total"] == 3 and page["limit"] == 1 and page["items"][0]["run_id"] == ids[1]
    err(await c.get("/research?sort=bogus", headers=KEY), 422, "VALIDATION_ERROR")
    err(await c.get("/research?limit=101", headers=KEY), 422, "VALIDATION_ERROR")


async def test_every_error_uses_the_envelope_and_never_leaks_a_stack_trace(make_app):
    app, c = make_app()
    boom = APIRouter()

    @boom.get("/boom")
    def _boom():
        raise RuntimeError("secret internals")
    app.include_router(boom)
    err(await c.get(f"/research/{uuid.uuid4()}", headers=KEY), 404, "NOT_FOUND")
    err(await c.get("/research/not-a-uuid", headers=KEY), 404, "NOT_FOUND")
    err(await c.get("/nope", headers=KEY), 404, "NOT_FOUND")
    err(await c.delete("/research", headers=KEY), 405, "BAD_REQUEST")
    e = err(await c.get("/boom"), 500, "INTERNAL_ERROR")
    assert "secret internals" not in e["message"]
    big = await c.post("/research", headers={**KEY, "Content-Length": str(11 * 1024 * 1024)}, content=b"{}")
    err(big, 413, "PAYLOAD_TOO_LARGE")


async def test_health_reports_ok_and_degraded(make_app):
    app, c = make_app()
    h = await c.get("/health")
    assert h.status_code == 200 and h.json()["status"] == "ok"
    assert h.json()["checks"] == {"database": "ok", "faiss": {"vectors": 0, "consistent_with_db": True},
                                  "embedding_model": "loaded", "llm_configured": True, "search_configured": True}
    app.state.faiss.add(["one stray vector"])  # the index now holds a vector no DB row knows about
    h = await c.get("/health")
    assert h.status_code == 503 and h.json()["status"] == "degraded"
    assert h.json()["checks"]["faiss"]["consistent_with_db"] is False


async def test_lifespan_seeds_the_key_and_recovers_orphans(make_app, engine):
    app, _ = make_app()
    svc = app.state.run_service
    rid = svc.create(QUERY["query"])
    with engine.begin() as conn:
        conn.execute(text("UPDATE research_runs SET status = 'running' WHERE id = :i"), {"i": rid})
        conn.execute(text("DELETE FROM api_keys"))
    async with app.router.lifespan_context(app):
        assert app.state.model_loaded is True
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM api_keys WHERE key_hash = :h"), {"h": hash_key("apikey")}).scalar_one() == 1
        run = ts.get_run(conn, uuid.UUID(rid))
    assert (run["status"], run["error_code"]) == ("failed", "INTERRUPTED")
