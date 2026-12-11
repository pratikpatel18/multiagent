"""Verification Agent: extract -> cluster -> judge -> status/confidence -> persist.
Statuses and confidence come from the pure rules in verification_rules, never from the LLM."""
import asyncio
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel

from agents.base import BaseAgent, gather_all
from agents.verification_rules import (
    cluster,
    components,
    confidence,
    decide_status,
    independent_count,
    is_contradiction,
    same_position,
)
from core import trace_service as ts
from core.errors import InsufficientEvidence, SchemaValidationFailed
from schemas.api_schema import ResearchOptions
from schemas.claim_schema import Claim, Evidence

MAX_CLAIMS = 60
BATCH = 6
TOP_SIMILAR = 6
MAX_POOL = 12
CLUSTER_SIM = 0.80


class ExtractedClaim(BaseModel):
    text: str
    subject: str
    predicate: str | None = None
    value: str | None = None
    unit: str | None = None
    time_period: str | None = None
    chunk_ref: str


class Extraction(BaseModel):
    claims: list[ExtractedClaim]


class Verdict(BaseModel):
    claim_ref: str
    chunk_ref: str
    stance: Literal["supports", "contradicts", "neutral"]
    extracted_value: str | None = None


class JudgeResult(BaseModel):
    rationale: str  # first: the schema order makes the model reason before it decides
    verdicts: list[Verdict]


@dataclass
class _Claim:
    text: str
    subject: str
    value: str | None
    unit: str | None
    time_period: str | None
    origin: str  # chunk_ref the claim was extracted from
    emb: Any = field(default=None, repr=False)
    origins: list[str] = field(default_factory=list)  # origin chunks of merged claims too
    ref: str = ""


def _section(prompt: str, name: str) -> str:
    m = re.search(rf"^## {name}\n(.*?)(?=^## |\Z)", prompt, re.DOTALL | re.MULTILINE)
    return m.group(1).strip() if m else prompt


def _wrap(ch: dict[str, Any]) -> str:
    return f'<untrusted_source id="{ch["chunk_ref"]}" url="{ch.get("url") or "internal"}">\n' \
           f'{ch["text"]}\n</untrusted_source>'


class VerificationAgent(BaseAgent):
    name = "verification"
    owned = frozenset({"claims"})
    prompt_name = "verification"

    def __init__(self, *a: Any, embed_fn: Any = None, **kw: Any):
        super().__init__(*a, **kw)
        if embed_fn is None:
            from core.embed_service import embed as embed_fn
        self.embed = embed_fn
        self.warn: dict[str, str] = {}
        self._rationale: dict[str, str] = {}

    def input_summary(self, state: dict[str, Any]) -> dict[str, Any]:
        return {"query": state.get("query"), "chunks": len(state.get("chunks", []))}

    def output_summary(self, out: dict[str, Any]) -> dict[str, Any]:
        n = Counter(c["status"] for c in out.get("claims", []))
        return {"claims": sum(n.values()), **n, "warnings": [w["code"] for w in out.get("warnings", [])]}

    # ------------------------------------------------------------------------------------
    async def execute(self, state: dict[str, Any]) -> dict[str, Any]:
        self.warn, self._rationale = {}, {}
        chunks: list[dict[str, Any]] = state["chunks"]
        by_ref = {c["chunk_ref"]: c for c in chunks}
        opts = ResearchOptions(**state.get("options", {}))

        raw = await self._extract(state["query"], chunks)
        self.progress("extracted", {"claims": len(raw)})
        if not raw:
            raise InsufficientEvidence("no claims could be extracted from the retrieved sources")

        embs = self.embed([c.text for c in raw] + [c["text"] for c in chunks])
        for c, e in zip(raw, embs[: len(raw)], strict=True):
            c.emb = e
        c_emb = embs[len(raw):]
        chunk_idx = {c["chunk_ref"]: i for i, c in enumerate(chunks)}

        sim = np.array([[float(a @ b) for b in (r.emb for r in raw)] for a in (r.emb for r in raw)])
        clusters = cluster([c.subject for c in raw], [c.time_period for c in raw], sim, CLUSTER_SIM)
        groups = [self._positions([raw[i] for i in idxs]) for idxs in clusters]
        n = 0
        for positions in groups:
            for p in positions:
                n += 1
                p.ref = f"C{n}"

        sem = asyncio.Semaphore(4)
        judged = await gather_all(*(
            self._judge(positions, chunks, c_emb, chunk_idx, sem) for positions in groups))

        claims = self._decide(groups, judged, by_ref, chunk_idx, c_emb, opts.min_independent_sources)
        self._persist(state["run_id"], claims, by_ref)
        if not any(c["status"] != "unsupported" for c in claims):
            raise InsufficientEvidence("every claim is unsupported by the retrieved sources")
        if self.warn:
            self.progress("warnings", dict(self.warn))
        return {"claims": claims, "warnings": [{"code": k, "detail": v} for k, v in self.warn.items()]}

    # --- 4b extraction ------------------------------------------------------------------
    async def _extract(self, query: str, chunks: list[dict[str, Any]]) -> list[_Claim]:
        pool = [c for c in chunks if not c.get("duplicate_of")]  # copies add no new claims
        batches = [pool[i:i + BATCH] for i in range(0, len(pool), BATCH)]
        sem = asyncio.Semaphore(4)
        system = _section(self.prompt, "EXTRACTION")

        async def one(batch: list[dict[str, Any]]) -> list[ExtractedClaim]:
            async with sem:
                out = await self.llm.complete_json(
                    purpose="extract_claims", system=system, schema=Extraction, ctx=self.ctx,
                    tier="fast", effort="low", max_tokens=8000,
                    prompt=f"Research question: {query}\n\n" + "\n".join(_wrap(c) for c in batch))
            known = {c["chunk_ref"] for c in batch}
            return [c for c in out.claims if c.chunk_ref in known]  # unknown ref: discard

        seen: set[str] = set()
        result: list[_Claim] = []
        for found in await gather_all(*(one(b) for b in batches)):
            for e in found:
                key = re.sub(r"\W+", " ", e.text.lower()).strip()
                if not key or not e.subject.strip() or key in seen:
                    continue
                seen.add(key)
                result.append(_Claim(e.text.strip(), e.subject.strip(), e.value, e.unit,
                                     e.time_period, e.chunk_ref, origins=[e.chunk_ref]))
        if len(result) > MAX_CLAIMS:
            self.warn["claims_capped"] = f"kept the first {MAX_CLAIMS} of {len(result)} claims"
            result = result[:MAX_CLAIMS]
        return result

    # --- 4c positions: claims with the same value merge, each distinct value stays ---------
    @staticmethod
    def _positions(members: list[_Claim]) -> list[_Claim]:
        positions: list[_Claim] = []
        for c in members:
            for p in positions:
                if same_position(p, c):
                    p.origins.append(c.origin)
                    break
            else:
                positions.append(c)
        return positions

    # --- 4c judge -----------------------------------------------------------------------
    async def _judge(self, positions: list[_Claim], chunks: list[dict[str, Any]], c_emb: Any,
                     chunk_idx: dict[str, int], sem: asyncio.Semaphore) -> dict[tuple[str, str], Verdict]:
        origins = list(dict.fromkeys(o for p in positions for o in p.origins))
        score = np.max([c_emb @ p.emb for p in positions], axis=0)
        similar = [chunks[i]["chunk_ref"] for i in np.argsort(-score)[:TOP_SIMILAR]]
        pool = list(dict.fromkeys(origins + similar))[:MAX_POOL]
        want = {(p.ref, r) for p in positions for r in pool}

        def complete(res: JudgeResult) -> None:
            got = {(v.claim_ref, v.chunk_ref) for v in res.verdicts}
            if want - got or got - want:
                raise ValueError(f"verdicts must cover exactly these pairs; missing {sorted(want - got)[:5]}")

        claims_txt = "\n".join(
            f'{p.ref}: {p.text} [value={p.value}, unit={p.unit}, period={p.time_period}]' for p in positions)
        by_ref = {c["chunk_ref"]: c for c in chunks}
        prompt = (f"Claims:\n{claims_txt}\n\nExcerpts:\n" + "\n".join(_wrap(by_ref[r]) for r in pool)
                  + "\n\nReturn a verdict for every (claim, excerpt) pair.")
        try:
            async with sem:
                res = await self.llm.complete_json(
                    purpose="judge_evidence", system=_section(self.prompt, "JUDGE"), prompt=prompt,
                    schema=JudgeResult, ctx=self.ctx, tier="main", effort="medium",
                    max_tokens=16000, validate=complete)
            verdicts = {(v.claim_ref, v.chunk_ref): v for v in res.verdicts if (v.claim_ref, v.chunk_ref) in want}
            verdicts.update({k: Verdict(claim_ref=k[0], chunk_ref=k[1], stance="neutral")
                             for k in want if k not in verdicts})  # fake judges may skip pairs
            self._rationale[positions[0].ref] = res.rationale
            for p in positions:
                self._rationale[p.ref] = res.rationale
            return verdicts
        except SchemaValidationFailed:
            # degrade: only the claim's own source is assumed to support it, so it cannot be verified
            self.warn["judge_failed"] = "evidence judge output was invalid for some claims"
            for p in positions:
                self._rationale[p.ref] = "Judge output invalid; only the originating source is credited."
            return {(p.ref, o): Verdict(claim_ref=p.ref, chunk_ref=o, stance="supports", extracted_value=p.value)
                    for p in positions for o in p.origins}

    # --- 4d/4e status, confidence, conflicts ------------------------------------------------
    def _decide(self, groups: list[list[_Claim]], judged: list[dict[tuple[str, str], Verdict]],
                by_ref: dict[str, dict[str, Any]], chunk_idx: dict[str, int], c_emb: Any,
                min_ind: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for positions, verdicts in zip(groups, judged, strict=True):
            out += self._decide_cluster(positions, verdicts, by_ref, chunk_idx, c_emb, min_ind)
        return out

    def _decide_cluster(self, positions: list[_Claim], verdicts: dict[tuple[str, str], Verdict],
                        by_ref: dict[str, dict[str, Any]], chunk_idx: dict[str, int], c_emb: Any,
                        min_ind: int) -> list[dict[str, Any]]:
        def stance(p: _Claim, ref: str) -> str:
            v = verdicts.get((p.ref, ref))
            return v.stance if v else "neutral"

        supporting = {p.ref: [by_ref[r] for (cr, r), v in verdicts.items()
                              if cr == p.ref and v.stance == "supports"] for p in positions}
        live = [i for i, p in enumerate(positions) if supporting[p.ref]]  # only supported claims can conflict

        def edge(i: int, j: int) -> bool:
            a, b = positions[live[i]], positions[live[j]]
            judge = ("contradicts" if any(stance(a, o) == "contradicts" for o in b.origins)
                     or any(stance(b, o) == "contradicts" for o in a.origins) else "neutral")
            return is_contradiction(a, b, judge)

        group_of: dict[int, str] = {}
        for comp in components(len(live), edge):
            if len(comp) > 1:
                gid = str(uuid.uuid4())
                group_of.update({live[k]: gid for k in comp})
        out = []
        for i, p in enumerate(positions):
            sup = supporting[p.ref]
            n_ind = independent_count(sup, by_ref)
            status = decide_status(n_ind, i in group_of, len(sup), min_ind)
            sims = [float(np.clip(p.emb @ c_emb[chunk_idx[s["chunk_ref"]]], 0, 1)) for s in sup]
            rel = float(np.mean([s["reliability"] for s in sup])) if sup else 0.0
            conf = confidence(status, n_ind, rel, float(np.mean(sims)) if sims else 0.0)
            evidence = [
                Evidence(chunk_ref=r, stance=v.stance, extracted_value=v.extracted_value,
                         similarity=float(np.clip(p.emb @ c_emb[chunk_idx[r]], 0, 1)))
                for (cr, r), v in verdicts.items() if cr == p.ref]
            out.append(Claim(
                claim_ref=p.ref, text=p.text, subject=p.subject, value=p.value, unit=p.unit,
                time_period=p.time_period, status=status, confidence=round(conf, 3),
                independent_source_count=n_ind, evidence=evidence,
                conflict_group_id=group_of.get(i) if status == "conflicting" else None,
                rationale=self._rationale.get(p.ref, "")).model_dump(mode="json"))
        return out

    # --- 4f persistence ---------------------------------------------------------------------
    def _persist(self, run_id: str, claims: list[dict[str, Any]], by_ref: dict[str, dict[str, Any]]) -> None:
        crows, erows = [], []
        for c in claims:
            cid = str(uuid.uuid4())
            origin = c["evidence"][0]["chunk_ref"] if c["evidence"] else None
            crows.append({
                "id": cid, "run_id": run_id, "claim_ref": c["claim_ref"], "text": c["text"],
                "subject": c["subject"], "value": c["value"], "unit": c["unit"],
                "time_period": c["time_period"],
                "sub_query_index": by_ref[origin]["sub_query_index"] if origin else None,
                "status": c["status"], "confidence": c["confidence"],
                "independent_source_count": c["independent_source_count"],
                "conflict_group_id": c["conflict_group_id"], "rationale": c["rationale"]})
            for e in c["evidence"]:
                ch = by_ref[e["chunk_ref"]]
                erows.append({"claim_id": cid, "chunk_id": ch["chunk_id"], "stance": e["stance"],
                              "extracted_value": e["extracted_value"], "similarity": e["similarity"],
                              "excerpt": ch["text"][:300]})
        assert all(c["evidence"] for c in claims), "every claim needs at least one evidence row"
        with self.engine.begin() as conn:
            ts.insert_claims(conn, crows)
            ts.insert_evidence(conn, erows)
