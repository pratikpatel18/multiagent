"""The internal knowledge base: ingest, list, get, delete (with rebuild) and reindex.
FAISS row number == source_chunks.faiss_id; the index is always rebuildable from the stored chunk text."""
import json
import logging
import threading
from typing import Any

from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from config import Settings
from core.errors import DocumentNotFound, DuplicateDocument, EmptyDocument
from tools.chunker import chunk_text
from tools.doc_extract import extract_text
from tools.faiss_retriever import FaissRetriever
from tools.url_safety import content_hash

log = logging.getLogger(__name__)
DOC_TYPES = ("competitor_brief", "policy", "report", "other")


class DocumentService:
    def __init__(self, engine: Engine, faiss: FaissRetriever, settings: Settings, lock: Any = None):  # a threading.Lock; that is a function, not a type, before 3.13
        self.engine, self.faiss, self.s = engine, faiss, settings
        self.lock = lock or threading.Lock()  # one writer at a time: ingest, delete and reindex renumber ids

    def ingest(self, filename: str, data: bytes, title: str | None = None, doc_type: str = "other",
               source_uri: str | None = None, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        body = extract_text(filename, data)
        chunks = chunk_text(body, self.s.chunk_size_tokens, self.s.chunk_overlap_tokens)
        if not chunks:
            raise EmptyDocument("the file has no text to index")
        h = content_hash(body)
        with self.lock:
            with self.engine.connect() as c:
                if c.execute(text("SELECT 1 FROM documents WHERE content_hash = :h"), {"h": h}).first():
                    raise DuplicateDocument("this document has already been ingested")
            start = self.faiss.ntotal
            ids = self.faiss.add([ch.text for ch in chunks])
            try:
                with self.engine.begin() as c:
                    row = c.execute(text(
                        "INSERT INTO documents (title, filename, doc_type, source_uri, content_hash, num_chunks, metadata) "
                        "VALUES (:t, :f, :d, :u, :h, :n, CAST(:m AS jsonb)) RETURNING id, ingested_at"),
                        {"t": title or filename, "f": filename, "d": doc_type, "u": source_uri, "h": h,
                         "n": len(chunks), "m": json.dumps(metadata or {})}).one()
                    c.execute(text(
                        "INSERT INTO source_chunks (document_id, chunk_index, text, token_count, char_start, char_end, "
                        "faiss_id, embedding_model) VALUES (:doc, :i, :text, :tok, :cs, :ce, :fid, :em)"),
                        [{"doc": row.id, "i": i, "text": ch.text, "tok": ch.token_count, "cs": ch.char_start,
                          "ce": ch.char_end, "fid": fid, "em": self.s.embedding_model}
                         for i, (ch, fid) in enumerate(zip(chunks, ids, strict=True))])
                    self.faiss.save()  # still inside the transaction: if the save fails, nothing is committed
            except IntegrityError:  # a parallel upload of the same file won
                self.faiss.truncate(start)
                raise DuplicateDocument("this document has already been ingested") from None
            except Exception:
                self.faiss.truncate(start)  # keep the index and the database in step
                raise
        return {"document_id": str(row.id), "title": title or filename, "doc_type": doc_type,
                "num_chunks": len(chunks), "ingested_at": row.ingested_at}

    def list(self, doc_type: str | None, q: str | None, limit: int, offset: int) -> tuple[int, list[dict[str, Any]]]:
        where: list[str] = ["is_active"]
        p: dict[str, Any] = {"limit": limit, "offset": offset}
        if doc_type:
            where.append("doc_type = :dt")
            p["dt"] = doc_type
        if q:
            where.append("(position(lower(:q) in lower(title)) > 0 OR position(lower(:q) in lower(coalesce(filename, ''))) > 0)")
            p["q"] = q
        clause = " AND ".join(where)
        with self.engine.connect() as c:
            total = c.execute(text(f"SELECT count(*) FROM documents WHERE {clause}"), p).scalar_one()
            rows = c.execute(text(f"SELECT id AS document_id, title, filename, doc_type, source_uri, num_chunks, ingested_at "
                                  f"FROM documents WHERE {clause} ORDER BY ingested_at DESC LIMIT :limit OFFSET :offset"),
                             p).mappings().all()
        return int(total), [{**r, "document_id": str(r["document_id"])} for r in rows]

    def get(self, document_id: str) -> dict[str, Any]:
        with self.engine.connect() as c:
            d = c.execute(text("SELECT id AS document_id, title, filename, doc_type, source_uri, num_chunks, metadata, "
                               "ingested_at FROM documents WHERE id = :i AND is_active"), {"i": document_id}).mappings().first()
            if d is None:
                raise DocumentNotFound("document not found")
            chunks = c.execute(text("SELECT chunk_index, text, token_count FROM source_chunks WHERE document_id = :i "
                                    "ORDER BY chunk_index LIMIT 3"), {"i": document_id}).mappings().all()
        return {**d, "document_id": str(d["document_id"]), "chunks": [dict(x) for x in chunks]}

    def delete(self, document_id: str) -> int:
        """Remove the document, then rebuild the index from what is left, in one transaction."""
        with self.lock, self.engine.begin() as c:
            if c.execute(text("DELETE FROM documents WHERE id = :i RETURNING 1"), {"i": document_id}).first() is None:
                raise DocumentNotFound("document not found")
            return self._rebuild(c)

    def reindex(self) -> int:
        with self.lock, self.engine.begin() as c:
            return self._rebuild(c)

    def _rebuild(self, c: Any) -> int:
        rows = c.execute(text("SELECT id, text FROM source_chunks WHERE document_id IS NOT NULL AND faiss_id IS NOT NULL "
                              "ORDER BY faiss_id, chunk_index")).all()
        if rows:  # an empty executemany has no parameters, which SQLAlchemy rejects
            c.execute(text("UPDATE source_chunks SET faiss_id = :n WHERE id = :i"),
                      [{"n": n, "i": r.id} for n, r in enumerate(rows)])
        self.faiss.rebuild([r.text for r in rows])  # raises -> the transaction rolls back, the old index stays
        return len(rows)

    def ensure_consistent(self) -> bool:
        """At startup: the index must hold exactly one vector per internal chunk, else rebuild."""
        with self.engine.connect() as c:
            n = c.execute(text("SELECT count(*) FROM source_chunks WHERE run_id IS NULL AND faiss_id IS NOT NULL")).scalar_one()
        if self.faiss.is_consistent(int(n)):
            return True
        log.warning("FAISS holds %d vectors but the database has %d internal chunks; rebuilding", self.faiss.ntotal, n)
        self.reindex()
        return False
