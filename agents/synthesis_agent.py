"""Synthesis Agent: claim table -> schema-valid draft Report. The LLM writes prose; code owns
template sections, confidence labels, conflict notes, sources and untouched sections."""
import json
import re
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import text

from agents.base import BaseAgent
from agents.report_templates import (
    MAX_SUMMARY_WORDS,
    SUMMARY_KEY,
    TEMPLATES,
    required_keys,
    section_help,
)
from agents.verification_rules import is_numeric, normalize_unit
from core import trace_service as ts
from core.errors import InsufficientEvidence
from schemas.report_schema import (
    CitedStatement,
    ConfidenceNotes,
    ConflictNote,
    Report,
    ReportSection,
    SourceEntry,
)
from tools.report_render import to_markdown

# shortcut: a small phrase list, not a real injection classifier; the data/instruction split in
# the prompt is the main defence.
_INJECTION = re.compile(
    r"ignore (all |any |the )?(previous|prior|above) instructions|disregard .{0,40}instructions"
    r"|you are now|system prompt|reveal your", re.IGNORECASE)
_CURRENCIES = {"usd", "eur", "gbp", "inr"}


class ChangeNote(BaseModel):
    feedback_index: int
    action: Literal["addressed", "rejected"]
    detail: str


class ReportBody(BaseModel):
    title: str
    executive_summary: ReportSection
    sections: list[ReportSection]
    confidence_notes: ConfidenceNotes
    changes_made: list[ChangeNote] = []


def pricing_table_allowed(claims: list[dict[str, Any]]) -> bool:
    """>= 2 distinct priced subjects with a numeric value in a currency."""
    subjects = {c["subject"].strip().lower() for c in claims
                if is_numeric(c.get("value")) and normalize_unit(c.get("value"), c.get("unit")) in _CURRENCIES}
    return len(subjects) >= 2


def _supporting(c: dict[str, Any]) -> list[str]:
    return [e["chunk_ref"] for e in c["evidence"] if e["stance"] == "supports"]


def _words(sec: ReportSection) -> int:
    return sum(len(s.text.split()) for s in sec.statements)


class SynthesisAgent(BaseAgent):
    name = "synthesis"
    owned = frozenset({"drafts", "iteration"})
    prompt_name = "synthesis"

    def input_summary(self, state: dict[str, Any]) -> dict[str, Any]:
        return {"report_type": state.get("report_type"), "claims": len(state.get("claims", [])),
                "feedback": len(state.get("feedback") or []), "revision": state.get("iteration", 0) + 1}

    def output_summary(self, out: dict[str, Any]) -> dict[str, Any]:
        d = out["drafts"][0]
        return {"revision": d["revision"], "sections": len(d["sections"]),
                "statements": sum(len(s["statements"]) for s in [d["executive_summary"], *d["sections"]]),
                "warnings": [w["code"] for w in out.get("warnings", [])]}

    async def execute(self, state: dict[str, Any]) -> dict[str, Any]:
        rtype, warn = state["report_type"], []
        claims = []
        for c in state["claims"]:
            if c["status"] == "unsupported":
                continue  # the writer never sees unsupported claims
            if _INJECTION.search(c["text"]) or _INJECTION.search(c["subject"]):
                warn.append({"code": "claim_filtered", "detail": f"{c['claim_ref']} looked like an instruction"})
                continue
            claims.append(c)
        if not claims:
            raise InsufficientEvidence("no usable claims to write a report from")
        by_ref = {c["claim_ref"]: c for c in claims}
        revision = state.get("iteration", 0) + 1
        prev = state["drafts"][-1] if state.get("drafts") else None
        feedback = (state.get("feedback") or []) if prev else []
        allow_table = pricing_table_allowed(claims)

        def validate(b: ReportBody) -> None:
            have = {s.key for s in b.sections}
            if missing := [k for k in required_keys(rtype) if k not in have]:
                raise ValueError(f"missing required sections: {missing}")
            for sec in [b.executive_summary, *b.sections]:
                for st in sec.statements:
                    if st.claim_ref not in by_ref:
                        raise ValueError(f"statement {st.text[:40]!r} has unknown claim_ref {st.claim_ref!r}")
            for cn in b.confidence_notes.conflicts:
                for st in cn.positions:
                    if st.claim_ref not in by_ref:
                        raise ValueError(f"conflict position has unknown claim_ref {st.claim_ref!r}")
            if _words(b.executive_summary) > MAX_SUMMARY_WORDS:
                raise ValueError(f"executive_summary has {_words(b.executive_summary)} words; max {MAX_SUMMARY_WORDS}")
            if feedback and {n.feedback_index for n in b.changes_made} < set(range(len(feedback))):
                raise ValueError(f"changes_made must cover every feedback_index 0..{len(feedback) - 1}")

        body = await self.llm.complete_json(
            purpose="synthesize", system=self.prompt, schema=ReportBody, ctx=self.ctx, tier="main",
            effort="medium", max_tokens=16000, validate=validate,
            prompt=self._prompt(state, claims, revision, allow_table, prev, feedback))
        changes = [n.model_dump() for n in body.changes_made]
        report = self._assemble(state, body, by_ref, claims, prev, feedback, allow_table, revision, changes)
        self._persist(state["run_id"], report, changes)
        return {"drafts": [report.model_dump(mode="json")], "iteration": revision, "warnings": warn}

    # ------------------------------------------------------------------------------------
    def _prompt(self, state: dict[str, Any], claims: list[dict[str, Any]], revision: int,
                allow_table: bool, prev: dict[str, Any] | None, feedback: list[dict[str, Any]]) -> str:
        groups: dict[str, str] = {}
        rows = []
        for c in claims:
            g = c.get("conflict_group_id")
            label = groups.setdefault(g, f"G{len(groups) + 1}") if g else "-"
            rows.append(f"{c['claim_ref']} | {c['status']} | conf={c['confidence']:.2f} | group={label} | "
                        f"{c['text']} | value={c.get('value')} unit={c.get('unit')} period={c.get('time_period')} | "
                        f"cite={','.join(_supporting(c))}")
        out = (f"report_type: {state['report_type']}\nquery: {state['query']}\nrevision: {revision}\n"
               f"pricing_table_allowed: {str(allow_table).lower()}\nSections:\n{section_help(state['report_type'])}\n\n"
               "<claim_table>\nref | status | confidence | group | text | facts | cite\n"
               + "\n".join(rows) + "\n</claim_table>\n")
        if prev:
            fb = "\n".join(f"{i}: [{f['severity']}] section={f['section_key']}: {f['issue']} -> {f['instruction']}"
                           for i, f in enumerate(feedback))
            out += f"\n<previous_draft>\n{json.dumps(prev)}\n</previous_draft>\n<feedback>\n{fb}\n</feedback>\n"
        return out

    def _assemble(self, state: dict[str, Any], body: ReportBody, by_ref: dict[str, dict[str, Any]],
                  claims: list[dict[str, Any]], prev: dict[str, Any] | None,
                  feedback: list[dict[str, Any]], allow_table: bool, revision: int,
                  changes: list[dict[str, Any]]) -> Report:
        rtype = state["report_type"]
        summary = body.executive_summary.model_copy(update={"key": SUMMARY_KEY, "table": None})
        order = [k for k, _, _ in TEMPLATES[rtype]]
        secs = sorted(body.sections, key=lambda s: order.index(s.key) if s.key in order else 99)
        secs = [s.model_copy(update={"table": s.table if (s.key == "pricing" and allow_table) else None})
                for s in secs]
        if prev:  # sections the feedback does not name stay exactly as they were
            named = {f["section_key"].split(":")[0] for f in feedback}
            if SUMMARY_KEY not in named:
                summary = ReportSection.model_validate(prev["executive_summary"])
            old = {s["key"]: s for s in prev["sections"]}
            secs = [ReportSection.model_validate(old[s.key]) if s.key in old and s.key not in named else s
                    for s in secs]
        notes = body.confidence_notes
        for sec in [summary, *secs]:  # labels come from the claim, never from the LLM
            for st in sec.statements:
                st.confidence_label = by_ref[st.claim_ref or ""]["status"] if st.claim_ref in by_ref else st.confidence_label
        self._ensure_conflicts(notes, claims, changes)
        self._ensure_low_confidence(notes, [summary, *secs], by_ref, changes)

        cited = {c for sec in [summary, *secs] for st in sec.statements for c in st.citations}
        cited |= {c for sec in [summary, *secs] if sec.table for r in sec.table.rows
                  for cell in r for c in cell.citations}
        chunks = {c["chunk_ref"]: c for c in state["chunks"]}
        refs = cited & chunks.keys() or {r for c in claims for r in _supporting(c) if r in chunks}
        now = datetime.now(UTC).isoformat()
        sources: dict[str, SourceEntry] = {}
        for r in sorted(refs, key=lambda x: (int(x[1:].split("-")[0]), x)):
            ch = chunks[r]
            sources.setdefault(ch["source_ref"], SourceEntry(
                source_ref=ch["source_ref"], title=ch["title"], url=ch["url"], domain=ch["domain"],
                origin=ch["origin"], published_at=ch["published_at"], retrieved_at=now))
        return Report(title=body.title, query=state["query"], report_type=rtype,
                      executive_summary=summary, sections=secs, confidence_notes=notes,
                      sources=list(sources.values()), generated_at=now, revision=revision)

    @staticmethod
    def _ensure_conflicts(notes: ConfidenceNotes, claims: list[dict[str, Any]], changes: list[dict[str, Any]]) -> None:
        groups: dict[str, list[dict[str, Any]]] = {}
        for c in claims:
            if c["status"] == "conflicting" and c.get("conflict_group_id"):
                groups.setdefault(c["conflict_group_id"], []).append(c)
        for members in groups.values():
            refs = {m["claim_ref"] for m in members}
            have = [cn for cn in notes.conflicts if refs & {p.claim_ref for p in cn.positions}]
            if have and refs <= {p.claim_ref for cn in have for p in cn.positions}:
                continue
            notes.conflicts = [cn for cn in notes.conflicts if cn not in have]
            notes.conflicts.append(ConflictNote(
                topic=members[0]["subject"], note="Sources disagree; both positions are shown.",
                positions=[CitedStatement(text=m["text"], citations=_supporting(m), claim_ref=m["claim_ref"],
                                          confidence_label="conflicting") for m in members]))
            changes.append({"feedback_index": None, "action": "addressed",
                            "detail": f"added conflict note for {sorted(refs)}"})

    @staticmethod
    def _ensure_low_confidence(notes: ConfidenceNotes, sections: list[ReportSection],
                               by_ref: dict[str, dict[str, Any]], changes: list[dict[str, Any]]) -> None:
        listed = {s.claim_ref for s in notes.low_confidence}
        for sec in sections:
            for st in sec.statements:
                if st.claim_ref in by_ref and by_ref[st.claim_ref]["status"] == "low_confidence" \
                        and st.claim_ref not in listed:
                    notes.low_confidence.append(st.model_copy())
                    listed.add(st.claim_ref)
                    changes.append({"feedback_index": None, "action": "addressed",
                                    "detail": f"listed low-confidence claim {st.claim_ref} in confidence notes"})

    def _persist(self, run_id: str, report: Report, changes: list[dict[str, Any]]) -> None:
        with self.engine.begin() as conn:
            claim_ids = ts.get_claim_ids(conn, run_id)
            rows = conn.execute(text("SELECT chunk_ref, id FROM source_chunks WHERE run_id = :r"),
                                {"r": run_id})
            chunk_ids = {r[0]: str(r[1]) for r in rows}
            rev_id = ts.insert_revision(conn, run_id, report.revision, report.model_dump(mode="json"),
                                        to_markdown(report), changes)
            cites = []
            for sec in [report.executive_summary, *report.sections]:
                items = [(st.claim_ref, st.citations) for st in sec.statements]
                if sec.table:
                    items += [(c.claim_ref, c.citations) for row in sec.table.rows for c in row]
                for idx, (cref, cs) in enumerate(items):
                    cites += [{"revision_id": rev_id, "section_key": sec.key, "statement_idx": idx,
                               "claim_id": claim_ids.get(cref or ""), "chunk_id": chunk_ids[c]}
                              for c in cs if c in chunk_ids]
            ts.insert_report_citations(conn, cites)
