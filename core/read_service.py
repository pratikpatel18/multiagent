"""Read-side queries for the evidence endpoints (sources, claims, citations, revisions, trace, metrics)."""
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text


def _row(r: Any) -> dict[str, Any]:
    """A row as a dict with NUMERIC columns as floats: FastAPI would send Decimals as strings."""
    return {k: float(v) if isinstance(v, Decimal) else v for k, v in dict(r).items()}


_BY_REF = "substring({col} from 2)::int"  # S2 before S10


def trace_steps(conn: Connection, run_id: str, since_step: int = 0) -> list[dict[str, Any]]:
    rows = conn.execute(text(
        "SELECT step_index, agent::text AS agent, iteration, status::text AS status, started_at, duration_ms, "
        "tokens_in, tokens_out, cost_usd, input_summary, output_summary, tool_calls FROM agent_traces "
        "WHERE run_id = :r AND step_index > :s ORDER BY step_index"), {"r": run_id, "s": since_step}).mappings()
    return [_row(r) for r in rows]


def sources(conn: Connection, run_id: str, include_chunks: bool, cited_only: bool) -> list[dict[str, Any]]:
    cited = ("EXISTS (SELECT 1 FROM reports rp JOIN report_citations rc ON rc.revision_id = rp.revision_id "
             "JOIN source_chunks sc ON sc.id = rc.chunk_id WHERE rp.run_id = s.run_id AND sc.source_id = s.id)")
    rows = [_row(r) for r in conn.execute(text(
        f"SELECT s.id, s.source_ref, s.origin::text AS origin, s.title, s.url, s.domain, s.published_at, "
        f"s.reliability_score, d.source_ref AS duplicate_of, {cited} AS cited_in_final FROM sources s "
        f"LEFT JOIN sources d ON d.id = s.duplicate_of WHERE s.run_id = :r "
        f"ORDER BY {_BY_REF.format(col='s.source_ref')}"), {"r": run_id}).mappings()]
    if cited_only:
        rows = [r for r in rows if r["cited_in_final"]]
    chunks: dict[Any, list[dict[str, Any]]] = {}
    if include_chunks:
        for c in conn.execute(text(
                "SELECT source_id, chunk_ref, chunk_index, text, token_count, retrieval_score FROM source_chunks "
                "WHERE run_id = :r AND source_id IS NOT NULL ORDER BY chunk_index"), {"r": run_id}).mappings():
            chunks.setdefault(c["source_id"], []).append({k: v for k, v in _row(c).items() if k != "source_id"})
    for r in rows:
        r["chunks"] = chunks.get(r["id"], []) if include_chunks else None
        del r["id"]
    return rows


def claims(conn: Connection, run_id: str, status: str | None, subject: str | None,
           include_evidence: bool) -> tuple[dict[str, int], list[dict[str, Any]]]:
    allc = [_row(r) for r in conn.execute(text(
        f"SELECT id, claim_ref, text, subject, status::text AS status, confidence, independent_source_count, "
        f"conflict_group_id, rationale FROM claims WHERE run_id = :r ORDER BY {_BY_REF.format(col='claim_ref')}"),
        {"r": run_id}).mappings()]
    summary: dict[str, int] = {}
    for c in allc:
        summary[c["status"]] = summary.get(c["status"], 0) + 1
    rows = [c for c in allc if (not status or c["status"] == status)
            and (not subject or subject.lower() in c["subject"].lower())]
    ev: dict[Any, list[dict[str, Any]]] = {}
    if include_evidence:
        for e in conn.execute(text(
                "SELECT ce.claim_id, sc.chunk_ref, ce.stance::text AS stance, ce.extracted_value, "
                "coalesce(ce.excerpt, left(sc.text, 300)) AS excerpt, s.url FROM claim_evidence ce "
                "JOIN claims c ON c.id = ce.claim_id JOIN source_chunks sc ON sc.id = ce.chunk_id "
                "LEFT JOIN sources s ON s.id = sc.source_id WHERE c.run_id = :r ORDER BY sc.chunk_ref"),
                {"r": run_id}).mappings():
            ev.setdefault(e["claim_id"], []).append({k: v for k, v in e.items() if k != "claim_id"})
    for c in rows:
        c["evidence"] = ev.get(c["id"], []) if include_evidence else None
        del c["id"]
    return summary, rows


def citation_rows(conn: Connection, run_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(text(
        "SELECT rc.section_key, rc.statement_idx, c.claim_ref, c.status::text AS claim_status, sc.chunk_ref, "
        "s.title AS source_title, s.url, left(sc.text, 300) AS excerpt FROM reports rp "
        "JOIN report_citations rc ON rc.revision_id = rp.revision_id LEFT JOIN claims c ON c.id = rc.claim_id "
        "JOIN source_chunks sc ON sc.id = rc.chunk_id LEFT JOIN sources s ON s.id = sc.source_id "
        "WHERE rp.run_id = :r ORDER BY rc.section_key, rc.statement_idx, sc.chunk_ref"), {"r": run_id}).mappings()]


def revisions(conn: Connection, run_id: str, include_content: bool) -> tuple[int | None, list[dict[str, Any]]]:
    selected = conn.execute(text("SELECT rr.revision FROM reports rp JOIN report_revisions rr "
                                 "ON rr.id = rp.revision_id WHERE rp.run_id = :r"), {"r": run_id}).scalar()
    rows = conn.execute(text(
        "SELECT rr.revision, rr.created_at, rr.changes_made, rr.content, c.overall_score, c.passed, "
        "c.hard_gate_failures, c.feedback, c.score_factual_grounding, c.score_completeness, "
        "c.score_source_coverage, c.score_confidence_calibration, c.score_clarity, c.id AS critique_id "
        "FROM report_revisions rr LEFT JOIN critiques c ON c.revision_id = rr.id "
        "WHERE rr.run_id = :r ORDER BY rr.revision"), {"r": run_id}).mappings()
    out = []
    for r in rows:
        crit = None if r["critique_id"] is None else {
            "overall_score": float(r["overall_score"]), "passed": r["passed"],
            "hard_gate_failures": r["hard_gate_failures"], "feedback": r["feedback"],
            "scores": {"factual_grounding": float(r["score_factual_grounding"]),
                       "completeness": float(r["score_completeness"]),
                       "source_coverage": float(r["score_source_coverage"]),
                       "confidence_calibration": float(r["score_confidence_calibration"]),
                       "clarity": float(r["score_clarity"])}}
        out.append({"revision": r["revision"], "created_at": r["created_at"], "changes_made": r["changes_made"],
                    "critique": crit, "content": r["content"] if include_content else None})
    return selected, out


def report_for_export(conn: Connection, run_id: str, revision: int | None) -> dict[str, Any] | None:
    """The selected final report, or one specific draft when `revision` is given."""
    if revision is not None:
        row = conn.execute(text("SELECT revision, content, markdown FROM report_revisions "
                                "WHERE run_id = :r AND revision = :n"), {"r": run_id, "n": revision}).mappings().first()
    else:
        row = conn.execute(text("SELECT rr.revision, rp.content, rp.markdown FROM reports rp JOIN report_revisions rr "
                                "ON rr.id = rp.revision_id WHERE rp.run_id = :r"), {"r": run_id}).mappings().first()
    return dict(row) if row else None


def label_claim(conn: Connection, run_id: str, claim_ref: str, grounded: bool, error_type: str | None,
                notes: str | None) -> bool:
    cid = conn.execute(text("SELECT id FROM claims WHERE run_id = :r AND claim_ref = :c"),
                       {"r": run_id, "c": claim_ref}).scalar()
    if cid is None:
        return False
    conn.execute(text(
        "INSERT INTO claim_labels (claim_id, grounded, error_type, notes) VALUES (:c, :g, :e, :n) "
        "ON CONFLICT (claim_id) DO UPDATE SET grounded = :g, error_type = :e, notes = :n, labeled_at = now()"),
        {"c": cid, "g": grounded, "e": error_type, "n": notes})
    return True


def delete_run(conn: Connection, run_id: str) -> None:
    conn.execute(text("DELETE FROM research_runs WHERE id = :r"), {"r": run_id})


def summary_metrics(conn: Connection, filters: dict[str, Any]) -> dict[str, Any]:
    where, params = ["TRUE"], {}
    if filters.get("report_type"):
        where.append("r.report_type = CAST(:rt AS report_type)")
        params["rt"] = filters["report_type"]
    if filters.get("from"):
        where.append("r.created_at >= :f")
        params["f"] = filters["from"]
    if filters.get("to"):
        where.append("r.created_at <= :t")
        params["t"] = filters["to"]
    row = conn.execute(text(
        "SELECT count(*) AS runs, round(avg(m.duration_ms)/1000.0, 1) AS avg_seconds_per_report, "
        "round((percentile_cont(0.5) WITHIN GROUP (ORDER BY m.duration_ms)/1000.0)::numeric, 1) AS p50_seconds, "
        "round(avg(m.independent_sources_cited), 2) AS avg_sources_per_report, "
        "round(100.0 * avg(m.first_pass_passed::int), 1) AS first_pass_rate_pct, "
        "round(avg(m.iterations_used), 2) AS avg_iterations, round(avg(m.total_cost_usd), 3) AS avg_cost_usd, "
        "round(avg(m.final_score - m.first_score), 3) AS avg_score_lift "
        f"FROM v_run_metrics m JOIN research_runs r ON r.id = m.run_id WHERE {' AND '.join(where)}"),
        params).mappings().one()
    return {k: (None if v is None else float(v)) if k != "runs" else int(v) for k, v in row.items()}
