"""Finalize: pick the best revision, make it a valid FinalReport, store it. Deterministic, no LLM."""
import copy
import re
from typing import Any

from agents.base import BaseAgent
from core import trace_service as ts
from schemas.report_schema import CITE_ID, FinalReport
from tools.report_render import to_markdown

STOP_CODE = {"budget": "BUDGET_EXCEEDED", "timeout": "TIMEOUT"}
_HAS_NUMBER = re.compile(r"\d")


def pick_best(drafts: list[dict[str, Any]], critiques: list[dict[str, Any]]
              ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """All gates passing first, then the highest score, then the later revision. An uncritiqued
    draft is used only when no critiqued one exists."""
    by_rev = {c["iteration"]: c for c in critiques}
    scored = [(d, by_rev[d["revision"]]) for d in drafts if d["revision"] in by_rev]
    if scored:
        return max(scored, key=lambda dc: (not dc[1]["hard_gate_failures"], dc[1]["overall_score"],
                                           dc[0]["revision"]))
    return (drafts[-1], None) if drafts else (None, None)


def sanitize(report: dict[str, Any], known: set[str]) -> tuple[dict[str, Any], list[str]]:
    """Remove statements, numeric cells (their whole row) and conflict positions whose citations are
    missing or unknown. Returns the cleaned report and one limitation text per kind of removal."""
    r, notes = copy.deepcopy(report), []

    def ok(cites: list[str]) -> bool:
        return bool(cites) and all(CITE_ID.match(c) and c in known for c in cites)

    def clean(stmts: list[dict[str, Any]], where: str) -> list[dict[str, Any]]:
        keep = [s for s in stmts if ok(s["citations"])]
        if len(keep) < len(stmts):
            notes.append(f"{len(stmts) - len(keep)} statement(s) without a valid citation were removed from {where}.")
        return keep

    def cell_ok(c: dict[str, Any]) -> bool:
        return ok(c["citations"]) or (not c["citations"] and not _HAS_NUMBER.search(c["text"]))

    for sec in [r["executive_summary"], *r["sections"]]:
        sec["statements"] = clean(sec["statements"], sec["key"])
        if t := sec.get("table"):
            rows = [row for row in t["rows"] if all(cell_ok(c) for c in row)]
            if len(rows) < len(t["rows"]):
                notes.append(f"{len(t['rows']) - len(rows)} table row(s) with an uncited number were removed from {sec['key']}.")
            sec["table"] = {**t, "rows": rows} if rows else None
    n = r["confidence_notes"]
    conflicts = []
    for cn in n["conflicts"]:
        cn["positions"] = clean(cn["positions"], "confidence_notes")
        if len(cn["positions"]) >= 2:
            conflicts.append(cn)
        else:
            notes.append(f"Conflict note on {cn['topic']!r} was removed: fewer than two cited positions remained.")
    n["conflicts"] = conflicts
    n["low_confidence"] = clean(n["low_confidence"], "confidence_notes")
    return r, notes


def has_content(r: dict[str, Any]) -> bool:
    return any(s["statements"] or s.get("table") for s in [r["executive_summary"], *r["sections"]])


class FinalizeAgent(BaseAgent):
    name = "finalize"
    owned = frozenset({"final_report", "final_revision", "passed", "outcome", "error_code"})
    guard = False  # runs after a cancel / timeout / budget stop, so it must not re-raise it

    def output_summary(self, out: dict[str, Any]) -> dict[str, Any]:
        return {k: out.get(k) for k in ("outcome", "final_revision", "error_code") if out.get(k) is not None}

    async def execute(self, state: dict[str, Any]) -> dict[str, Any]:
        stop = state.get("stop_reason")
        if stop == "cancelled":
            return {"outcome": "cancelled", "passed": False}
        draft, crit = pick_best(state.get("drafts", []), state.get("critiques", []))
        if draft is None:
            return {"outcome": "failed", "passed": False, "error_code": STOP_CODE.get(stop or "", "INTERNAL_ERROR")}
        report, limits = sanitize(draft, {c["chunk_ref"] for c in state.get("chunks", [])})
        if not has_content(report):
            return {"outcome": "failed", "passed": False, "error_code": "INSUFFICIENT_EVIDENCE"}
        passed = bool(crit and crit["passed"])
        warnings = []
        if not passed:
            limits.append("This report did not meet the quality threshold; treat it as a best-effort draft.")
            if crit and "HG6" in crit["hard_gate_failures"]:
                cc = crit["citation_check"]
                keys = sorted({i["section_key"] for i in [*cc.get("weak_support", []), *cc.get("numeric_mismatch", [])]})
                limits.append(f"Some citations in {', '.join(keys)} may not fully support the wording.")
        if stop in STOP_CODE:
            warnings.append({"code": STOP_CODE[stop], "detail": f"run stopped ({stop}); best draft so far returned"})
        report["confidence_notes"]["limitations"] = [*report["confidence_notes"]["limitations"], *limits]
        final = FinalReport.model_validate(report)
        outcome = "passed" if passed else "best_effort"
        with self.engine.begin() as c:
            ts.insert_report(c, state["run_id"], ts.get_revision_id(c, state["run_id"], final.revision), final.title,
                             final.model_dump(mode="json"), to_markdown(final),
                             crit["overall_score"] if crit else None, outcome)
        return {"final_report": final.model_dump(mode="json"), "final_revision": final.revision,
                "passed": passed, "outcome": outcome, "warnings": warnings}
