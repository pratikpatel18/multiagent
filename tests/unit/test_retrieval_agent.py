import re

import pytest
from sqlalchemy import text

from agents.retrieval_agent import RetrievalAgent, SubQueries
from config import Settings
from core.errors import NoSourcesFound, SchemaValidationFailed, SearchUnavailable
from core.events import EventBus
from core.llm_client import RunContext
from tests.fakes import FakeLLM
from tools.faiss_retriever import FaissRetriever
from tools.web_search import WebResult

PRICING = ("Acme raised the price of its pro plan by 15 percent this year. "
           "The pro plan now costs 20 dollars per seat per month. "
           "Enterprise customers negotiate custom annual contracts with Acme.")
GLOBEX = ("Globex announced a new analytics dashboard for enterprise customers. "
          "The dashboard includes real time reporting and custom alerts. "
          "Globex plans to expand its sales team across Europe next quarter.")


def res(url, content=PRICING, snippet="snip", provider="tavily", title="T"):
    return WebResult(url=url, title=title, snippet=snippet, content=content, provider=provider)


def search_returning(*results):
    calls = []

    async def fn(q, **kw):
        calls.append((q, kw))
        return list(results)
    fn.calls = calls  # type: ignore[attr-defined]
    return fn


async def no_fetch(url):
    return None


def make(engine, run_id, search=None, fetch=no_fetch, faiss=None, subs=("acme pricing",), **script):
    llm = FakeLLM({"decompose": [SubQueries(queries=list(subs))]} if not script else script)
    ctx = RunContext(max_cost_usd=1.0, run_id=run_id)
    agent = RetrievalAgent(engine, llm, ctx, EventBus(), Settings(_env_file=None), faiss=faiss,
                           search_fn=search or search_returning(), fetch_fn=fetch)
    return agent


def state(run_id, **opts):
    return {"run_id": run_id, "query": "compare acme and globex pricing",
            "report_type": "competitor_brief", "options": opts}


def counts(engine, run_id):
    with engine.connect() as c:
        s = c.execute(text("SELECT count(*) FROM sources WHERE run_id=:r"), {"r": run_id}).scalar()
        k = c.execute(text("SELECT count(*) FROM source_chunks WHERE run_id=:r"), {"r": run_id}).scalar()
    return s, k


async def test_basic_ids_unique_and_persisted_counts_match(engine, run_id):
    a = make(engine, run_id, search_returning(res("https://a.com/x"), res("https://b.com/y", GLOBEX)))
    out = await a.run(state(run_id))
    refs = [c["chunk_ref"] for c in out["chunks"]]
    assert all(re.fullmatch(r"S\d+-C\d+", r) for r in refs) and len(refs) == len(set(refs))
    assert counts(engine, run_id) == (len({c["source_ref"] for c in out["chunks"]}), len(out["chunks"]))
    assert out["sub_queries"] == ["acme pricing"] and not out.get("warnings")
    with engine.connect() as c:  # A1: saved on the run; one search call for one sub-query
        row = c.execute(text("SELECT sub_queries, search_calls FROM research_runs WHERE id=:r"),
                        {"r": run_id}).one()
    assert row.sub_queries == ["acme pricing"] and row.search_calls == 1


async def test_subqueries_capped_and_junk_falls_back(engine, run_id, new_run):
    a = make(engine, run_id, search_returning(res("https://a.com/x"), res("https://b.com/y", GLOBEX)),
             subs=("q1", "q2", "q3", "q4"))
    assert len((await a.run(state(run_id, max_subqueries=2)))["sub_queries"]) == 2
    for junk in (SubQueries(queries=["", "  "]), SchemaValidationFailed("bad")):
        rid = new_run()
        a = make(engine, rid, search_returning(res("https://a.com/x"), res("https://b.com/y", GLOBEX)),
                 decompose=[junk])
        out = await a.run(state(rid))
        assert out["sub_queries"] == ["compare acme and globex pricing"]


async def test_exact_duplicate_content_stored_once(engine, run_id):
    a = make(engine, run_id, search_returning(res("https://a.com/x"), res("https://b.com/y")))
    out = await a.run(state(run_id))
    assert len(out["chunks"]) == 1 and out["chunks"][0]["domain"] == "a.com"


async def test_near_duplicate_marked(engine, run_id):
    near = PRICING.replace("20 dollars", "21 dollars")
    a = make(engine, run_id, search_returning(res("https://a.com/x"), res("https://b.com/y", near)))
    out = await a.run(state(run_id))
    dup = [c for c in out["chunks"] if c["duplicate_of"]]
    assert len(dup) == 1 and dup[0]["domain"] == "b.com"
    with engine.connect() as c:  # source-level link persisted
        n = c.execute(text("SELECT count(*) FROM sources WHERE run_id=:r AND duplicate_of IS NOT NULL"),
                      {"r": run_id}).scalar()
    assert n == 1


async def test_low_source_diversity(engine, run_id):
    out = await make(engine, run_id, search_returning(res("https://a.com/x"))).run(state(run_id))
    assert [w["code"] for w in out["warnings"]] == ["low_source_diversity"]


async def test_fallback_provider_warning(engine, run_id):
    s = search_returning(res("https://a.com/x", provider="serpapi"), res("https://b.com/y", GLOBEX, provider="serpapi"))
    out = await make(engine, run_id, s).run(state(run_id))
    assert "search_fallback_used" in [w["code"] for w in out["warnings"]]


async def test_search_down_zero_chunks_fails(engine, run_id):
    async def down(q, **kw):
        raise SearchUnavailable("down")
    with pytest.raises(NoSourcesFound):
        await make(engine, run_id, down).run(state(run_id))
    with engine.connect() as c:
        st = c.execute(text("SELECT status FROM agent_traces WHERE run_id=:r"), {"r": run_id}).scalar()
    assert st == "failed"


async def test_snippet_only_fetches_page_and_keeps_snippet_on_failure(engine, run_id):
    fetched = []

    async def fetch(url):
        fetched.append(url)
        return PRICING if "ok" in url else None
    s = search_returning(res("https://ok.com/p", content=None, snippet="Short snippet about Acme."),
                         res("https://bad.com/p", content=None, snippet="Globex snippet only text here."))
    out = await make(engine, run_id, s, fetch).run(state(run_id))
    assert sorted(fetched) == ["https://bad.com/p", "https://ok.com/p"]
    by = {c["domain"]: c["text"] for c in out["chunks"]}
    assert by["ok.com"].startswith("Acme raised") and by["bad.com"] == "Globex snippet only text here."
    assert "snippet_only" in [w["code"] for w in out["warnings"]]


async def test_internal_hit_becomes_run_scoped_copy(engine, run_id, tmp_path):
    f = FaissRetriever(tmp_path / "i.index")
    ids = f.add([PRICING])
    with engine.begin() as c:
        doc = c.execute(text("INSERT INTO documents (title, content_hash) VALUES ('Acme brief', 'h-test-1') "
                             "RETURNING id")).scalar()
        c.execute(text("INSERT INTO source_chunks (document_id, chunk_index, text, token_count, faiss_id) "
                       "VALUES (:d, 0, :t, 30, :f)"), {"d": doc, "t": PRICING, "f": ids[0]})
    try:
        s = search_returning()
        out = await make(engine, run_id, s, faiss=f).run(state(run_id, use_web_search=False))
        assert not s.calls and len(out["chunks"]) == 1
        ch = out["chunks"][0]
        assert ch["origin"] == "internal" and ch["domain"] == "internal"
        with engine.connect() as c:
            row = c.execute(text("SELECT faiss_id, document_id, run_id FROM source_chunks WHERE run_id=:r"),
                            {"r": run_id}).one()
            src = c.execute(text("SELECT origin, document_id FROM sources WHERE run_id=:r"),
                            {"r": run_id}).one()
        assert row.faiss_id is None and row.document_id is None
        assert src.origin == "internal" and src.document_id == doc
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM documents WHERE id = :d"), {"d": doc})


async def test_option_flags_respected(engine, run_id, new_run, tmp_path):
    f = FaissRetriever(tmp_path / "i.index")
    f.add([PRICING])
    s = search_returning(res("https://a.com/x"), res("https://b.com/y", GLOBEX))
    a = make(engine, run_id, s, faiss=f)
    await a.run(state(run_id, use_internal_kb=False))
    assert len(s.calls) == 1
    s2 = search_returning()
    rid = new_run()
    with pytest.raises(NoSourcesFound):  # both off -> nothing to retrieve
        await make(engine, rid, s2, faiss=f).run(state(rid, use_web_search=False, use_internal_kb=False))
    assert not s2.calls
