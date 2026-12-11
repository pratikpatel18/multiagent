"""Phase 12 gate (knowledge base): upload, dedupe, reject, delete + reindex, and use inside a run."""
import io
import json

import pytest
from docx import Document
from sqlalchemy import text

from agents.retrieval_agent import SubQueries
from agents.verification_agent import ExtractedClaim, Extraction
from config import Settings
from core.errors import DuplicateDocument
from core.events import EventBus
from services.document_service import DocumentService
from services.run_service import RunService
from tests.integration.test_api_core import KEY, err
from tests.integration.test_chain import ChainLLM, cs, scores
from tests.unit.test_retrieval_agent import search_returning
from tools.faiss_retriever import FaissRetriever

ACME = ("Acme raised the Pro plan price by 15% in 2025. The Pro plan now costs 20 dollars per seat per month. "
        "Enterprise customers negotiate custom annual contracts with Acme. " * 2)
GLOBEX = ("Globex announced a new analytics dashboard for enterprise customers. The dashboard includes real time "
          "reporting and custom alerts. Globex plans to expand its sales team across Europe. " * 2)
def make_pdf(line: str) -> bytes:
    """A one-page text PDF with a correct xref table (pypdf has no text writer)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({line}) Tj ET".encode()
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
            b"<</Length %d>>\nstream\n%s\nendstream" % (len(stream), stream),
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, offsets = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, o)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer<</Root 1 0 R/Size %d>>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xref)


PDF = make_pdf("Acme raised the Pro plan price by fifteen percent in 2025 for all of its teams.")


@pytest.fixture
def kb(make_app, tmp_path, engine):
    faiss = FaissRetriever(tmp_path / "kb.index")  # the real embedding model
    app, c = make_app(faiss=faiss)
    return app, c, faiss


async def up(c, name, data, **form):
    return await c.post("/documents", headers=KEY, files={"file": (name, data)}, data=form)


def counts(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM source_chunks WHERE run_id IS NULL AND faiss_id IS NOT NULL")).scalar_one()


async def test_upload_puts_chunks_in_the_database_and_faiss_and_lists_them(kb, engine):
    _, c, faiss = kb
    r = await up(c, "acme.txt", ACME.encode(), title="Acme notes", doc_type="competitor_brief", metadata='{"team": "gtm"}')
    assert r.status_code == 201
    doc = r.json()
    assert set(doc) == {"document_id", "title", "doc_type", "num_chunks", "ingested_at"} and doc["num_chunks"] >= 1
    assert counts(engine) == faiss.ntotal == doc["num_chunks"]
    with engine.connect() as conn:
        ids = [r[0] for r in conn.execute(text("SELECT faiss_id FROM source_chunks WHERE document_id = :d ORDER BY chunk_index"),
                                          {"d": doc["document_id"]})]
    assert ids == list(range(doc["num_chunks"]))
    got = (await c.get(f"/documents/{doc['document_id']}", headers=KEY)).json()
    assert got["metadata"] == {"team": "gtm"} and 1 <= len(got["chunks"]) <= 3 and got["chunks"][0]["text"]
    lst = (await c.get("/documents?q=acme&doc_type=competitor_brief", headers=KEY)).json()
    assert lst["total"] == 1 and lst["items"][0]["document_id"] == doc["document_id"]
    assert (await c.get("/documents?doc_type=policy", headers=KEY)).json()["total"] == 0
    health = (await c.get("/health")).json()
    assert health["status"] == "ok" and health["checks"]["faiss"] == {"vectors": faiss.ntotal, "consistent_with_db": True}


async def test_duplicates_and_bad_uploads_are_rejected_without_touching_the_index(kb, engine):
    _, c, faiss = kb
    assert (await up(c, "acme.txt", ACME.encode())).status_code == 201
    before = faiss.ntotal
    err(await up(c, "acme-copy.md", ("  " + ACME.upper().lower() + "\n").encode()), 409, "DUPLICATE_DOCUMENT")
    err(await up(c, "tool.exe", b"MZ\x90\x00"), 415, "UNSUPPORTED_MEDIA_TYPE")
    err(await up(c, "empty.txt", b"   \n "), 422, "VALIDATION_ERROR")
    err(await up(c, "latin.txt", "caf\xe9".encode("latin-1") * 20), 415, "UNSUPPORTED_MEDIA_TYPE")
    err(await up(c, "x.txt", GLOBEX.encode(), metadata="[1]"), 422, "VALIDATION_ERROR")
    err(await up(c, "x.txt", GLOBEX.encode(), doc_type="memo"), 422, "VALIDATION_ERROR")
    err(await up(c, "big.txt", b"a" * (11 * 1024 * 1024)), 413, "PAYLOAD_TOO_LARGE")
    assert faiss.ntotal == before == counts(engine)


async def test_pdf_docx_and_md_are_read_and_a_scanned_pdf_is_rejected_clearly(kb):
    _, c, _ = kb
    assert (await up(c, "plan.pdf", PDF)).status_code == 201
    buf = io.BytesIO()
    d = Document()
    d.add_paragraph(GLOBEX)
    t = d.add_table(rows=1, cols=2)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "Plan", "Pro costs 20 dollars"
    d.save(buf)
    assert (await up(c, "globex.docx", buf.getvalue())).status_code == 201
    assert (await up(c, "notes.md", b"# Notes\n\n" + ACME.replace("Acme", "Initech").encode())).status_code == 201
    from pypdf import PdfWriter
    blank = io.BytesIO()
    w = PdfWriter()
    w.add_blank_page(612, 792)
    w.write(blank)
    e = err(await up(c, "scan.pdf", blank.getvalue()), 415, "UNSUPPORTED_MEDIA_TYPE")
    assert "no extractable text" in e["message"] and "OCR" in e["message"]
    err(await up(c, "broken.docx", b"not a zip"), 415, "UNSUPPORTED_MEDIA_TYPE")


async def test_delete_rebuilds_the_index_and_keeps_database_and_faiss_in_step(kb, engine):
    _, c, faiss = kb
    a = (await up(c, "acme.txt", ACME.encode())).json()
    g = (await up(c, "globex.txt", GLOBEX.encode())).json()
    r = await c.delete(f"/documents/{a['document_id']}", headers=KEY)
    assert r.status_code == 200 and r.json() == {"status": "deleted", "vectors": g["num_chunks"]}
    assert faiss.ntotal == counts(engine) == g["num_chunks"]
    with engine.connect() as conn:
        assert [r[0] for r in conn.execute(text("SELECT faiss_id FROM source_chunks WHERE run_id IS NULL ORDER BY faiss_id"))] \
            == list(range(g["num_chunks"]))
        row = conn.execute(text("SELECT text FROM source_chunks WHERE faiss_id = :f"),
                           {"f": faiss.search("Globex analytics dashboard", 1)[0][0]}).scalar_one()
    assert "Globex" in row  # the renumbered id still points at the right text
    err(await c.get(f"/documents/{a['document_id']}", headers=KEY), 404, "NOT_FOUND")
    err(await c.delete(f"/documents/{a['document_id']}", headers=KEY), 404, "NOT_FOUND")
    err(await c.delete("/documents/not-a-uuid", headers=KEY), 404, "NOT_FOUND")
    assert (await up(c, "acme.txt", ACME.encode())).status_code == 201  # a deleted file can come back
    assert (await c.get("/health")).json()["checks"]["faiss"]["consistent_with_db"] is True


async def test_reindex_and_startup_repair_a_drifted_index(kb, engine):
    app, c, faiss = kb
    doc = (await up(c, "acme.txt", ACME.encode())).json()
    faiss.add(["a stray vector nobody knows about"])
    assert (await c.get("/health")).status_code == 503
    r = await c.post("/documents/reindex", headers=KEY)
    assert r.json() == {"status": "reindexed", "vectors": doc["num_chunks"]} and faiss.ntotal == counts(engine)
    faiss.add(["another stray"])
    async with app.router.lifespan_context(app):  # startup consistency check rebuilds
        pass
    assert faiss.ntotal == counts(engine) and (await c.get("/health")).status_code == 200


def test_a_failed_save_leaves_neither_a_document_nor_extra_vectors(engine, tmp_path, monkeypatch):
    faiss = FaissRetriever(tmp_path / "kb.index")
    svc = DocumentService(engine, faiss, Settings(_env_file=None))
    monkeypatch.setattr(faiss, "save", lambda: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        svc.ingest("acme.txt", ACME.encode())
    assert faiss.ntotal == 0 == counts(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM documents")).scalar_one() == 0
    monkeypatch.undo()
    svc.ingest("acme.txt", ACME.encode())
    with pytest.raises(DuplicateDocument):
        svc.ingest("again.txt", ACME.encode())
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM documents"))


async def test_a_run_cites_an_ingested_document_as_internal_and_keeps_the_citation_after_deletion(kb, engine):
    app, c, faiss = kb
    doc = (await up(c, "acme.txt", ACME.encode(), title="Acme notes")).json()
    claim = "Acme raised the Pro plan price by 15% in 2025."
    hedged = f"One source reports that {claim[0].lower() + claim[1:-1]}; this is not independently confirmed."
    body = {"title": "Acme", "executive_summary": {"key": "executive_summary", "title": "Summary",
                                                   "statements": [cs(hedged, ["S1-C1"], "C1", "low_confidence")]},
            "sections": [{"key": k, "title": k.title(), "statements": [cs(hedged, ["S1-C1"], "C1", "low_confidence")]}
                         for k in ("overview", "findings")], "confidence_notes": {}, "changes_made": []}
    llm = ChainLLM({"decompose": [SubQueries(queries=["Acme Pro plan price"])],
                    "extract_claims": [Extraction(claims=[ExtractedClaim(
                        text=claim, subject="Acme Pro plan price", value="15%", unit="percent", time_period="2025",
                        chunk_ref="S1-C1")])],
                    "synthesize": [body], "critique": [{"rationale": "ok", "scores": scores(0.9), "feedback": []}]})
    llm.supports = {"C1": {"S1-C1"}}
    s = Settings(_env_file=None)
    svc = RunService(engine, s, EventBus(), lambda rec: setattr(llm, "recorder", rec) or llm,
                     search_fn=search_returning(), faiss=faiss)
    app.state.run_service = svc
    rid = svc.create("Acme pricing", options={"use_web_search": False})
    await svc.execute(rid)
    d = (await c.get(f"/research/{rid}", headers=KEY)).json()
    assert d["status"] == "completed", d
    src = (await c.get(f"/research/{rid}/sources?include_chunks=true", headers=KEY)).json()["sources"]
    assert [(x["origin"], x["domain"], x["cited_in_final"]) for x in src] == [("internal", "internal", True)]
    assert (await c.delete(f"/documents/{doc['document_id']}", headers=KEY)).status_code == 200
    assert (await c.get("/health")).json()["checks"]["faiss"]["vectors"] == 0
    cit = (await c.get(f"/research/{rid}/citations", headers=KEY)).json()["citations"]
    assert cit and cit[0]["chunks"][0]["chunk_ref"] == "S1-C1" and "Acme raised" in cit[0]["chunks"][0]["excerpt"]
    src = (await c.get(f"/research/{rid}/sources?include_chunks=true", headers=KEY)).json()["sources"]
    assert src[0]["origin"] == "internal" and src[0]["chunks"][0]["text"].startswith("Acme raised")
    assert json.dumps((await c.get(f"/research/{rid}", headers=KEY)).json()["report"])  # the report is intact


async def test_documents_need_a_key_and_uploads_are_rate_limited(kb):
    _, c, faiss = kb
    for method, url in (("get", "/documents"), ("get", "/documents/x"), ("delete", "/documents/x"),
                        ("post", "/documents/reindex")):
        err(await getattr(c, method)(url), 401, "UNAUTHORIZED")
    err(await c.post("/documents", files={"file": ("a.txt", ACME.encode())}), 401, "UNAUTHORIZED")
    for i in range(10):
        assert (await up(c, f"n{i}.txt", f"Document number {i} talks about a unique topic {i}. ".encode() * 3)).status_code == 201
    r = await up(c, "n11.txt", b"One upload too many for this minute, said the limiter firmly. " * 2)
    err(r, 429, "RATE_LIMITED")
    assert "Retry-After" in r.headers and faiss.ntotal == 10


async def test_parallel_uploads_and_a_delete_keep_the_index_consistent(kb, engine):
    import asyncio
    _, c, faiss = kb
    docs = [f"Parallel document {i} discusses subject {i} in some detail for testing. ".encode() * 4 for i in range(5)]
    first = (await up(c, "seed.txt", ACME.encode())).json()
    results = await asyncio.gather(*[up(c, f"p{i}.txt", d) for i, d in enumerate(docs)],
                                   up(c, "dup-a.txt", docs[0]), up(c, "dup-b.txt", docs[0]),  # the same file twice more
                                   c.delete(f"/documents/{first['document_id']}", headers=KEY))
    codes = sorted(r.status_code for r in results)
    assert codes.count(201) == 5 and codes.count(409) == 2 and codes.count(200) == 1, codes
    assert faiss.ntotal == counts(engine)
    with engine.connect() as conn:
        ids = [r[0] for r in conn.execute(text("SELECT faiss_id FROM source_chunks WHERE run_id IS NULL ORDER BY faiss_id"))]
    assert ids == list(range(len(ids)))  # no gaps, no duplicates after the interleaved writes
    assert (await c.get("/health")).json()["status"] == "ok"


async def test_an_encrypted_pdf_is_rejected_not_crashed(kb):
    from pypdf import PdfReader, PdfWriter
    _, c, _ = kb
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(PDF)))
    w.encrypt("secret")
    buf = io.BytesIO()
    w.write(buf)
    e = err(await up(c, "locked.pdf", buf.getvalue()), 415, "UNSUPPORTED_MEDIA_TYPE")
    assert "locked.pdf" not in e["message"] and "Traceback" not in e["message"]


def test_the_ingest_cli_adds_skips_and_reports(engine, tmp_path, monkeypatch, capsys):
    from scripts import ingest_documents as cli
    s = Settings(_env_file=None, faiss_index_path=str(tmp_path / "cli.index"))
    monkeypatch.setattr(cli, "get_settings", lambda: s)
    monkeypatch.setattr(cli, "get_engine", lambda: engine)
    good, same, bad = tmp_path / "acme.txt", tmp_path / "acme-copy.txt", tmp_path / "tool.exe"
    good.write_bytes(ACME.encode())
    same.write_bytes(ACME.encode())
    bad.write_bytes(b"MZ")
    assert cli.main([str(good), str(same), str(bad), "--type", "policy"]) == 0
    out = capsys.readouterr().out
    assert "ok    acme.txt" in out and "skip  acme-copy.txt: this document has already been ingested" in out
    assert "skip  tool.exe" in out and "not supported" in out
    with engine.connect() as conn:
        assert conn.execute(text("SELECT doc_type FROM documents")).scalar_one() == "policy"
    assert cli.main([str(bad), str(tmp_path / "missing.txt")]) == 1  # nothing could be ingested
    assert "skip  missing.txt" in capsys.readouterr().out
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM documents"))
