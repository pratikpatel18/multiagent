"""Hard gates HG1-HG6: plain code, no LLM. A failed gate blocks `passed` whatever the score is."""
from typing import Any

from agents.report_templates import MAX_SUMMARY_WORDS, required_keys
from schemas.report_schema import Report
from tools.citation_checker import iter_items

WEIGHTS = {"factual_grounding": 0.35, "completeness": 0.25, "source_coverage": 0.20,
           "confidence_calibration": 0.10, "clarity": 0.10}


def structure_errors(report: Report) -> list[str]:
    errs = []
    have = {s.key: s for s in report.sections}
    for k in required_keys(report.report_type):
        if k not in have or not (have[k].statements or have[k].table):
            errs.append(f"required section '{k}' is missing or empty")
    words = sum(len(s.text.split()) for s in report.executive_summary.statements)
    if words > MAX_SUMMARY_WORDS:
        errs.append(f"executive summary has {words} words; max {MAX_SUMMARY_WORDS}")
    return errs


def body_text(report: Report) -> str:
    return "\n".join(text for _, _, text, _, _ in iter_items(report)).lower()


def _refs(report: Report) -> tuple[set[str], set[str]]:
    """(claim_refs used in the body, claim_refs shown in the conflict notes)"""
    used = {st.claim_ref for sec in [report.executive_summary, *report.sections]
            for st in sec.statements if st.claim_ref}
    used |= {c.claim_ref for sec in report.sections if sec.table for r in sec.table.rows
             for c in r if c.claim_ref}
    shown = {p.claim_ref for cn in report.confidence_notes.conflicts for p in cn.positions if p.claim_ref}
    return used, shown


def hard_gates(report: Report, check: dict[str, Any], claims: list[dict[str, Any]]) -> list[str]:
    used, shown = _refs(report)
    body = body_text(report)
    fails = []
    if check["uncited"]:
        fails.append("HG1")
    if check["missing_ids"]:
        fails.append("HG2")
    if any(c["claim_ref"] not in shown for c in claims if c["status"] == "conflicting"):
        fails.append("HG3")
    if structure_errors(report):
        fails.append("HG4")
    if any(c["claim_ref"] in used or c["text"].lower() in body
           for c in claims if c["status"] == "unsupported"):
        fails.append("HG5")
    if check["numeric_mismatch"] or check["weak_support"]:
        fails.append("HG6")
    return fails


def overall(scores: dict[str, float]) -> float:
    return round(sum(scores[k] * w for k, w in WEIGHTS.items()), 3)
