"""Deterministic trust anchor: pure code, no LLM. Feeds hard gates HG1, HG2, HG6."""
import re
from collections.abc import Callable
from typing import Any

from schemas.report_schema import CITE_ID, Report

NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
TOL = 0.02
MIN_COSINE = 0.45  # calibrated in Phase 7 on eval/calibration_pairs.json (EVALUATION.md section 9)


def numbers(text: str) -> list[float]:
    return [float(m.replace(",", "")) for m in NUM.findall(text) if m.replace(",", "")]


def _agree(a: float, b: float) -> bool:
    return a == b or (b != 0 and abs(a - b) / abs(b) <= TOL)


def iter_items(report: Report):
    """Yield (section_key, idx, text, citations, is_cell). Statements first, then cells row by row."""
    for sec in [report.executive_summary, *report.sections]:
        idx = 0
        for st in sec.statements:
            yield sec.key, idx, st.text, st.citations, False
            idx += 1
        if sec.table:
            for row in sec.table.rows:
                for cell in row:
                    yield sec.key, idx, cell.text, cell.citations, True
                    idx += 1
    n = report.confidence_notes
    for st in [*(p for c in n.conflicts for p in c.positions), *n.low_confidence]:
        yield "confidence_notes", 0, st.text, st.citations, False


def _default_cos(a: str, b: str) -> float:
    from core.embed_service import cosine
    return cosine(a, b)


def check_citations(
    report: Report, chunks: dict[str, str], cosine: Callable[[str, str], float] = _default_cos
) -> dict[str, Any]:
    missing: list[str] = []
    uncited: list[dict] = []
    weak: list[dict] = []
    mismatch: list[dict] = []
    for key, idx, text, cites, is_cell in iter_items(report):
        where = {"section_key": key, "statement_idx": idx}
        nums = numbers(text)
        if is_cell and not nums and not cites:
            continue  # label cell
        if not cites:
            uncited.append(where)
            continue
        bad = [c for c in cites if not CITE_ID.match(c) or c not in chunks]
        missing += [c for c in bad if c not in missing]
        good = [chunks[c] for c in cites if c not in bad]
        if bad or not good:
            continue
        if nums:
            have = [v for g in good for v in numbers(g)]
            if not all(any(_agree(n, h) for h in have) for n in nums):
                mismatch.append(where)
        elif max(cosine(text, g) for g in good) < MIN_COSINE:
            weak.append(where)
    return {"ok": not (missing or uncited or weak or mismatch), "missing_ids": missing,
            "uncited": uncited, "weak_support": weak, "numeric_mismatch": mismatch}


