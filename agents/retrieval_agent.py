"""Retrieval Agent: decompose -> web + internal search -> chunk -> dedupe -> rank -> persist."""
import asyncio
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

import numpy as np
from pydantic import BaseModel

from agents.base import BaseAgent
from core import trace_service as ts
from core.errors import NoSourcesFound, SchemaValidationFailed, SearchUnavailable
from schemas.api_schema import ResearchOptions
from schemas.retrieval_schema import RetrievedChunk
from tools.chunker import chunk_text
from tools.faiss_retriever import FaissRetriever
from tools.page_fetcher import fetch_page
from tools.url_safety import content_hash, publisher_group, registrable_domain, reliability_prior
from tools.web_search import WebResult, web_search

TIME_SENSITIVE = {"competitor_brief", "regulatory_summary"}
MAX_TEXT_CHARS = 30_000  # shortcut: long pages are cut, upgrade by chunking lazily
NEAR_DUP = 0.95
INTERNAL_K = 5
WEB_RESULTS = 8


class SubQueries(BaseModel):
    queries: list[str]


@dataclass
class _Cand:
    text: str
    source_key: str  # url, or "doc:<id>"
    origin: str
    title: str
    url: str | None
    domain: str
    group: str
    published_at: str | None
    src_hash: str
    document_id: str | None
    sub_idx: int
    idx_in_source: int
    char_start: int | None
    char_end: int | None
    tokens: int
    score: float = 0.0  # cosine to the sub-query (raw, stored)
    rank: float = 0.0  # score with recency boost (ordering only)
    dup_of: int | None = None  # index of an earlier near-identical candidate
    emb: Any = field(default=None, repr=False)


def _default_embed(texts: list[str]) -> np.ndarray:
    from core.embed_service import embed
    return embed(texts)


def parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        try:
            d = parsedate_to_datetime(s)
        except (TypeError, ValueError):
            return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


class RetrievalAgent(BaseAgent):
    name = "retrieval"
    owned = frozenset({"sub_queries", "chunks"})
    prompt_name = "retrieval"

    def __init__(self, *a: Any, faiss: FaissRetriever | None = None,
                 search_fn: Callable[..., Awaitable[list[WebResult]]] = web_search,
                 fetch_fn: Callable[[str], Awaitable[str | None]] = fetch_page,
                 embed_fn: Callable[[list[str]], np.ndarray] | None = None, **kw: Any):
        super().__init__(*a, **kw)
        self.faiss, self.search_fn, self.fetch_fn = faiss, search_fn, fetch_fn
        self.embed: Callable[[list[str]], np.ndarray] = embed_fn or _default_embed
        self.warn: dict[str, str] = {}
        self.snippet_only = 0
        self.search_calls = 0

    def output_summary(self, out: dict[str, Any]) -> dict[str, Any]:
        chunks = out.get("chunks", [])
        return {"sub_queries": out.get("sub_queries"), "chunks": len(chunks),
                "sources": len({c["source_ref"] for c in chunks}),
                "warnings": [w["code"] for w in out.get("warnings", [])]}

    # ------------------------------------------------------------------------------------
    async def execute(self, state: dict[str, Any]) -> dict[str, Any]:
        opts = ResearchOptions(**state.get("options", {}))
        self.warn, self.snippet_only, self.search_calls = {}, 0, 0
        subs = await self._decompose(state["query"], min(opts.max_subqueries, self.s.max_subqueries))
        self.progress("decomposed", {"sub_queries": subs})

        sem, fetch_sem = asyncio.Semaphore(4), asyncio.Semaphore(4)
        gathered = await asyncio.gather(
            *(self._search_one(i, q, opts, sem, fetch_sem) for i, q in enumerate(subs)))

        cands = self._build_candidates([c for g in gathered for c in g])
        kept = self._rank_and_trim(cands, subs, state.get("report_type", ""))
        chunks = self._persist(state["run_id"], kept, cands)
        with self.engine.begin() as conn:
            ts.update_retrieval_stats(conn, state["run_id"], subs, self.search_calls)
        if not chunks:
            raise NoSourcesFound("no usable sources from web search or the internal knowledge base")
        if len({c["domain"] for c in chunks}) < 2:
            self.warn.setdefault("low_source_diversity", "fewer than 2 distinct source domains")
        if self.snippet_only:
            self.warn["snippet_only"] = f"{self.snippet_only} source(s) kept as snippet only"
        self.progress("retrieved", {"chunks": len(chunks)})
        return {"sub_queries": subs, "chunks": chunks,
                "warnings": [{"code": k, "detail": v} for k, v in self.warn.items()]}

    async def _decompose(self, query: str, cap: int) -> list[str]:
        user = (f"<user_query>{query}</user_query>\nreport_type: n/a\nmax_subqueries: {cap}")
        try:
            out = await self.llm.complete_json(
                purpose="decompose", system=self.prompt, prompt=user, schema=SubQueries,
                ctx=self.ctx, tier="fast", effort="low", max_tokens=2000)
            qs = list(dict.fromkeys(q.strip() for q in out.queries if q and q.strip()))[:cap]
        except SchemaValidationFailed:
            qs = []
        return qs or [query]  # junk output: search the original query

    # --- per sub-query search -----------------------------------------------------------
    async def _search_one(self, i: int, q: str, opts: ResearchOptions, sem: asyncio.Semaphore,
                          fetch_sem: asyncio.Semaphore) -> list[tuple[int, Any]]:
        items: list[tuple[int, Any]] = []
        results: list[WebResult] = []
        hits: list[tuple[int, float]] = []
        async with sem:
            if opts.use_web_search:
                t0 = time.monotonic()
                self.search_calls += 1
                try:
                    results = await self.search_fn(
                        q, max_results=WEB_RESULTS, include_domains=opts.include_domains,
                        exclude_domains=opts.exclude_domains)
                    self.record_tool("web_search", q[:80], True, t0)
                except SearchUnavailable:
                    self.record_tool("web_search", q[:80], False, t0)
                    self.warn["search_unavailable"] = "web search failed; continuing without it"
            if opts.use_internal_kb and self.faiss is not None:
                t0 = time.monotonic()
                hits = await asyncio.to_thread(self.faiss.search, q, INTERNAL_K)
                self.record_tool("faiss_search", q[:80], True, t0)
        if any(r.provider != "tavily" for r in results):
            self.warn["search_fallback_used"] = "primary search provider failed; used fallback"

        async def text_for(r: WebResult) -> tuple[WebResult, str | None]:
            if r.content:
                return r, r.content
            async with fetch_sem:
                page = await self.fetch_fn(r.url)
            if page:
                return r, page
            if r.snippet:
                self.snippet_only += 1
            return r, r.snippet or None

        for r, text in await asyncio.gather(*(text_for(r) for r in results)):
            if text:
                items.append((i, (r, text)))
        if hits:
            with self.engine.begin() as c:
                rows = ts.get_internal_chunks(c, [h[0] for h in hits])
            score = dict(hits)
            items += [(i, (row, score[row["faiss_id"]])) for row in rows]
        return items

    # --- candidates ---------------------------------------------------------------------
    def _build_candidates(self, items: list[tuple[int, Any]]) -> list[_Cand]:
        cands: list[_Cand] = []
        seen_src: set[str] = set()
        for sub_idx, payload in items:
            if isinstance(payload[0], WebResult):
                r, text = payload
                if r.url in seen_src:
                    continue
                seen_src.add(r.url)
                text = text[:MAX_TEXT_CHARS]
                for k, ch in enumerate(chunk_text(text, self.s.chunk_size_tokens,
                                                  self.s.chunk_overlap_tokens)):
                    cands.append(_Cand(ch.text, r.url, "web", r.title, r.url,
                                       registrable_domain(r.url), publisher_group(r.url),
                                       r.published_at, content_hash(text), None, sub_idx, k,
                                       ch.char_start, ch.char_end, ch.token_count))
            else:
                row, score = payload
                key = f"doc:{row['document_id']}"
                cands.append(_Cand(
                    row["text"], key, "internal", row["title"], row["source_uri"], "internal",
                    "internal", None, row["content_hash"],
                    str(row["document_id"]), sub_idx,
                    sum(1 for c in cands if c.source_key == key), row["char_start"],
                    row["char_end"], row["token_count"], score=score))
        seen: set[str] = set()
        out = []
        for c in cands:  # exact duplicates: keep the first
            h = content_hash(c.text)
            if h not in seen:
                seen.add(h)
                out.append(c)
        return out

    def _rank_and_trim(self, cands: list[_Cand], subs: list[str], report_type: str) -> list[int]:
        if not cands:
            return []
        embs = self.embed([c.text for c in cands] + subs)
        e, qv = embs[: len(cands)], embs[len(cands):]
        cutoff = datetime.now(UTC) - timedelta(days=365)
        boost = report_type in TIME_SENSITIVE
        for n, c in enumerate(cands):
            c.emb = e[n]
            if c.origin == "web":
                c.score = float(np.clip(e[n] @ qv[c.sub_idx], 0, 1))
            d = parse_dt(c.published_at)
            c.rank = c.score * (1.1 if boost and d and d >= cutoff else 1.0)
        sim = e @ e.T
        for j in range(len(cands)):
            for i in range(j):
                if sim[i, j] > NEAR_DUP:
                    cands[j].dup_of = i
                    break
        kept: list[int] = []
        for sub_idx in range(len(subs)):
            pool = sorted((n for n, c in enumerate(cands) if c.sub_idx == sub_idx),
                          key=lambda n: (cands[n].dup_of is not None, -cands[n].rank))
            top = pool[: self.s.top_k_per_subquery]
            if len({cands[n].domain for n in top}) < 2:  # prefer >= 2 distinct domains
                other = next((n for n in pool[len(top):]
                              if cands[n].domain != cands[top[0]].domain), None) if top else None
                if other is not None:
                    top[-1] = other
            kept += top
        return kept

    # --- refs + persistence -------------------------------------------------------------
    def _persist(self, run_id: str, kept: list[int], cands: list[_Cand]) -> list[dict[str, Any]]:
        order: dict[str, int] = {}
        for n in kept:
            order.setdefault(cands[n].source_key, len(order) + 1)
        by_src: dict[str, list[int]] = {}
        for n in sorted(kept, key=lambda n: (order[cands[n].source_key], cands[n].idx_in_source)):
            by_src.setdefault(cands[n].source_key, []).append(n)

        src_ids = {k: str(uuid.uuid4()) for k in by_src}
        ref_of: dict[int, str] = {}
        for key, ns in by_src.items():
            for m, n in enumerate(ns, 1):
                ref_of[n] = f"S{order[key]}-C{m}"
        src_of_cand = {n: key for key, ns in by_src.items() for n in ns}

        src_rows, chunk_rows, chunks = [], [], []
        for key, ns in by_src.items():
            c0 = cands[ns[0]]
            src_rows.append({
                "id": src_ids[key], "run_id": run_id, "source_ref": f"S{order[key]}",
                "origin": c0.origin, "document_id": c0.document_id, "url": c0.url,
                "title": c0.title, "domain": c0.domain, "publisher_group": c0.group,
                "published_at": parse_dt(c0.published_at), "content_hash": c0.src_hash,
                "reliability_score": reliability_prior(c0.domain, c0.origin),
                "sub_query_index": c0.sub_idx})
        for key, ns in by_src.items():
            for n in ns:
                c = cands[n]
                cid = str(uuid.uuid4())
                dup = ref_of.get(c.dup_of) if c.dup_of is not None else None  # None if not kept
                chunks.append(RetrievedChunk(
                    chunk_ref=ref_of[n], source_ref=f"S{order[key]}", chunk_id=cid,
                    source_id=src_ids[key], text=c.text, origin=c.origin, url=c.url,
                    title=c.title, domain=c.domain, publisher_group=c.group,
                    published_at=c.published_at, reliability=reliability_prior(c.domain, c.origin),
                    retrieval_score=c.score, sub_query_index=c.sub_idx,
                    duplicate_of=dup).model_dump(mode="json"))
                chunk_rows.append({
                    "id": cid, "run_id": run_id, "source_id": src_ids[key],
                    "chunk_ref": ref_of[n], "chunk_index": c.idx_in_source, "text": c.text,
                    "token_count": c.tokens, "char_start": c.char_start, "char_end": c.char_end,
                    "embedding_model": self.s.embedding_model, "retrieval_score": c.score,
                    "sub_query_index": c.sub_idx})
        # a source is a near-duplicate of another when >= half its chunks are
        dup_pairs: list[tuple[str, str]] = []
        for key, ns in by_src.items():
            targets = [src_of_cand[d] for n in ns
                       if (d := cands[n].dup_of) is not None and d in src_of_cand
                       and src_of_cand[d] != key]
            if targets and len(targets) * 2 >= len(ns):
                dup_pairs.append((src_ids[key], src_ids[Counter(targets).most_common(1)[0][0]]))
        with self.engine.begin() as conn:
            ts.insert_sources(conn, src_rows)
            ts.insert_chunks(conn, chunk_rows)
            ts.set_source_duplicates(conn, dup_pairs)
        chunks.sort(key=lambda d: (int(d["source_ref"][1:]), int(d["chunk_ref"].split("-C")[1])))
        return chunks
