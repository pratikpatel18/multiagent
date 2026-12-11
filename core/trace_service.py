"""Repository functions for runs. Add more as each agent needs them."""
import json
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text


def create_run(
    conn: Connection,
    query: str,
    report_type: str = "competitor_brief",
    config: dict[str, Any] | None = None,
    api_key_id: UUID | None = None,
    idempotency_key: str | None = None,
    max_iterations: int = 3,
    metadata: dict[str, Any] | None = None,
) -> UUID:
    row = conn.execute(
        text(
            "INSERT INTO research_runs (query, report_type, config, api_key_id, idempotency_key, max_iterations, metadata) "
            "VALUES (:q, CAST(:rt AS report_type), CAST(:cfg AS jsonb), :k, :ik, :mi, CAST(:md AS jsonb)) RETURNING id"
        ),
        {"q": query, "rt": report_type, "cfg": json.dumps(config or {}), "k": api_key_id,
         "ik": idempotency_key, "mi": max_iterations, "md": json.dumps(metadata or {})},
    ).one()
    return row[0]


def update_status(
    conn: Connection, run_id: UUID, status: str, outcome: str | None = None,
    error_code: str | None = None, error_message: str | None = None,
) -> None:
    conn.execute(
        text(
            "UPDATE research_runs SET status = CAST(:s AS run_status), "
            "outcome = CAST(:o AS run_outcome), error_code = :ec, error_message = :em, "
            "started_at = CASE WHEN :s = 'running' THEN coalesce(started_at, now()) ELSE started_at END, "
            "completed_at = CASE WHEN :s IN ('completed','failed','cancelled') THEN now() "
            "ELSE completed_at END WHERE id = :id"
        ),
        {"s": status, "o": outcome, "ec": error_code, "em": error_message, "id": run_id},
    )


def get_run(conn: Connection, run_id: UUID) -> dict[str, Any] | None:
    row = conn.execute(
        text("SELECT * FROM research_runs WHERE id = :id"), {"id": run_id}
    ).mappings().first()
    return dict(row) if row else None


def record_llm_call(conn: Connection, call: dict[str, Any]) -> None:
    """Ledger row for one LLM call; `call` is what LLMClient's recorder passes."""
    conn.execute(
        text(
            "INSERT INTO llm_calls (run_id, purpose, model, effort, prompt_tokens, "
            "completion_tokens, latency_ms, cost_usd, success, error) VALUES "
            "(:run_id, :purpose, :model, :effort, :prompt_tokens, :completion_tokens, "
            ":latency_ms, :cost_usd, :success, :error)"
        ),
        call,
    )


def open_trace(conn: Connection, run_id: str, step_index: int, agent: str, iteration: int,
               prompt_version: str | None, input_summary: dict[str, Any]) -> int:
    return conn.execute(
        text(
            "INSERT INTO agent_traces (run_id, step_index, agent, iteration, prompt_version, "
            "input_summary) VALUES (:r, :s, CAST(:a AS agent_name), :i, :pv, CAST(:inp AS jsonb)) "
            "RETURNING id"
        ),
        {"r": run_id, "s": step_index, "a": agent, "i": iteration, "pv": prompt_version,
         "inp": json.dumps(input_summary, default=str)},
    ).scalar_one()


def close_trace(conn: Connection, trace_id: int, status: str, output_summary: dict[str, Any],
                tokens_in: int, tokens_out: int, cost_usd: float,
                tool_calls: list[dict[str, Any]], error: str | None = None) -> None:
    conn.execute(
        text(
            "UPDATE agent_traces SET status = CAST(:st AS step_status), "
            "output_summary = CAST(:o AS jsonb), tool_calls = CAST(:tc AS jsonb), "
            "tokens_in = :ti, tokens_out = :to, cost_usd = :c, error = :e, ended_at = now(), "
            "duration_ms = (extract(epoch FROM (clock_timestamp() - started_at)) * 1000)::int "
            "WHERE id = :id"
        ),
        {"st": status, "o": json.dumps(output_summary, default=str),
         "tc": json.dumps(tool_calls, default=str), "ti": tokens_in, "to": tokens_out,
         "c": cost_usd, "e": error, "id": trace_id},
    )


def update_retrieval_stats(conn: Connection, run_id: str, sub_queries: list[str],
                           search_calls: int) -> None:
    conn.execute(
        text("UPDATE research_runs SET sub_queries = CAST(:sq AS jsonb), "
             "search_calls = search_calls + :n WHERE id = :id"),
        {"sq": json.dumps(sub_queries), "n": search_calls, "id": run_id})


def is_cancel_requested(conn: Connection, run_id: str) -> bool:
    return bool(conn.execute(text("SELECT cancel_requested FROM research_runs WHERE id = :id"),
                             {"id": run_id}).scalar())


def insert_sources(conn: Connection, rows: list[dict[str, Any]]) -> None:
    if rows:
        conn.execute(
            text(
                "INSERT INTO sources (id, run_id, source_ref, origin, document_id, url, title, "
                "domain, publisher_group, published_at, content_hash, reliability_score, "
                "sub_query_index) VALUES (:id, :run_id, :source_ref, CAST(:origin AS source_origin), "
                ":document_id, :url, :title, :domain, :publisher_group, :published_at, "
                ":content_hash, :reliability_score, :sub_query_index)"
            ), rows)


def set_source_duplicates(conn: Connection, pairs: list[tuple[str, str]]) -> None:
    for src, dup_of in pairs:
        conn.execute(text("UPDATE sources SET duplicate_of = :d WHERE id = :s"),
                     {"d": dup_of, "s": src})


def insert_chunks(conn: Connection, rows: list[dict[str, Any]]) -> None:
    if rows:
        conn.execute(
            text(
                "INSERT INTO source_chunks (id, run_id, source_id, chunk_ref, chunk_index, text, "
                "token_count, char_start, char_end, embedding_model, retrieval_score, "
                "sub_query_index) VALUES (:id, :run_id, :source_id, :chunk_ref, :chunk_index, "
                ":text, :token_count, :char_start, :char_end, :embedding_model, "
                ":retrieval_score, :sub_query_index)"
            ), rows)


def get_internal_chunks(conn: Connection, faiss_ids: list[int]) -> list[dict[str, Any]]:
    if not faiss_ids:
        return []
    rows = conn.execute(
        text(
            "SELECT sc.faiss_id, sc.text, sc.token_count, sc.char_start, sc.char_end, "
            "sc.document_id, d.title, d.source_uri, d.content_hash, d.ingested_at "
            "FROM source_chunks sc JOIN documents d ON d.id = sc.document_id "
            "WHERE sc.faiss_id = ANY(:ids) AND d.is_active"
        ),
        {"ids": faiss_ids},
    ).mappings().all()
    return [dict(r) for r in rows]


def insert_claims(conn: Connection, rows: list[dict[str, Any]]) -> None:
    if rows:
        conn.execute(
            text(
                "INSERT INTO claims (id, run_id, claim_ref, text, subject, value, unit, time_period, "
                "sub_query_index, status, confidence, independent_source_count, conflict_group_id, "
                "rationale) VALUES (:id, :run_id, :claim_ref, :text, :subject, :value, :unit, "
                ":time_period, :sub_query_index, CAST(:status AS claim_status), :confidence, "
                ":independent_source_count, :conflict_group_id, :rationale)"
            ), rows)


def insert_evidence(conn: Connection, rows: list[dict[str, Any]]) -> None:
    if rows:
        conn.execute(
            text(
                "INSERT INTO claim_evidence (claim_id, chunk_id, stance, extracted_value, "
                "similarity, excerpt) VALUES (:claim_id, :chunk_id, "
                "CAST(:stance AS evidence_stance), :extracted_value, :similarity, :excerpt)"
            ), rows)


def get_claim_ids(conn: Connection, run_id: str) -> dict[str, str]:
    rows = conn.execute(text("SELECT claim_ref, id FROM claims WHERE run_id = :r"), {"r": run_id})
    return {r[0]: str(r[1]) for r in rows}


def insert_revision(conn: Connection, run_id: str, revision: int, content: dict[str, Any],
                    markdown: str, changes_made: list[dict[str, Any]]) -> str:
    return str(conn.execute(
        text("INSERT INTO report_revisions (run_id, revision, content, markdown, changes_made) "
             "VALUES (:r, :n, CAST(:c AS jsonb), :m, CAST(:ch AS jsonb)) RETURNING id"),
        {"r": run_id, "n": revision, "c": json.dumps(content), "m": markdown,
         "ch": json.dumps(changes_made)}).scalar_one())


def insert_report_citations(conn: Connection, rows: list[dict[str, Any]]) -> None:
    if rows:
        conn.execute(
            text("INSERT INTO report_citations (revision_id, section_key, statement_idx, claim_id, "
                 "chunk_id) VALUES (:revision_id, :section_key, :statement_idx, :claim_id, :chunk_id) "
                 "ON CONFLICT DO NOTHING"), rows)


def get_revision_id(conn: Connection, run_id: str, revision: int) -> str:
    return str(conn.execute(text("SELECT id FROM report_revisions WHERE run_id = :r AND revision = :n"),
                            {"r": run_id, "n": revision}).scalar_one())


def insert_critique(conn: Connection, run_id: str, revision_id: str, c: dict[str, Any],
                    threshold: float) -> None:
    sc = c["scores"]
    conn.execute(text(
        "INSERT INTO critiques (run_id, revision_id, iteration, score_factual_grounding, "
        "score_completeness, score_source_coverage, score_confidence_calibration, score_clarity, "
        "overall_score, pass_threshold, hard_gate_failures, passed, feedback, citation_check) VALUES "
        "(:r, :rev, :it, :a, :b, :c, :d, :e, :o, :th, CAST(:g AS jsonb), :p, CAST(:f AS jsonb), "
        "CAST(:cc AS jsonb))"),
        {"r": run_id, "rev": revision_id, "it": c["iteration"], "a": sc["factual_grounding"],
         "b": sc["completeness"], "c": sc["source_coverage"], "d": sc["confidence_calibration"],
         "e": sc["clarity"], "o": c["overall_score"], "th": threshold,
         "g": json.dumps(c["hard_gate_failures"]), "p": c["passed"], "f": json.dumps(c["feedback"]),
         "cc": json.dumps(c["citation_check"])})


def insert_report(conn: Connection, run_id: str, revision_id: str, title: str, content: dict[str, Any],
                  markdown: str, score: float | None, outcome: str) -> None:
    conn.execute(
        text("INSERT INTO reports (run_id, revision_id, title, content, markdown, overall_score, outcome) "
             "VALUES (:r, :rev, :t, CAST(:c AS jsonb), :m, :s, CAST(:o AS run_outcome))"),
        {"r": run_id, "rev": revision_id, "t": title, "c": json.dumps(content), "m": markdown,
         "s": score, "o": outcome})


def set_run_totals(conn: Connection, run_id: str, iterations_used: int, final_score: float | None,
                   passed: bool | None, warnings: list[dict[str, Any]]) -> None:
    """Totals are summed from the llm_calls ledger, so the two can never disagree."""
    conn.execute(text(
        "UPDATE research_runs SET iterations_used = :it, final_score = :sc, passed_critique = :p, "
        "warnings = CAST(:w AS jsonb), "
        "total_input_tokens = (SELECT coalesce(sum(prompt_tokens), 0) FROM llm_calls WHERE run_id = :id), "
        "total_output_tokens = (SELECT coalesce(sum(completion_tokens), 0) FROM llm_calls WHERE run_id = :id), "
        "total_cost_usd = (SELECT coalesce(sum(cost_usd), 0) FROM llm_calls WHERE run_id = :id), "
        "duration_ms = (extract(epoch FROM now() - coalesce(started_at, created_at)) * 1000)::int "
        "WHERE id = :id"),
        {"it": iterations_used, "sc": final_score, "p": passed, "w": json.dumps(warnings), "id": run_id})


def request_cancel(conn: Connection, run_id: str) -> bool:
    """Flag a queued or running run; the run notices at its next check. False if it already finished."""
    return conn.execute(text("UPDATE research_runs SET cancel_requested = TRUE WHERE id = :id "
                             "AND status IN ('queued', 'running')"), {"id": run_id}).rowcount > 0


def fail_orphans(conn: Connection) -> int:
    """At startup nothing can still be running, so queued / running rows were interrupted."""
    return conn.execute(text(
        "UPDATE research_runs SET status = 'failed', outcome = 'failed', error_code = 'INTERRUPTED', "
        "error_message = 'The service restarted while this run was in progress.', completed_at = now() "
        "WHERE status IN ('queued', 'running')")).rowcount


# --- read side for the API ----------------------------------------------------------------------
_SORTS = {"created_at": "created_at", "duration_ms": "duration_ms", "final_score": "final_score"}


def find_idempotent_run(conn: Connection, api_key_id: str, key: str) -> dict[str, Any] | None:
    """The run this key already started. A key older than 24 h is released first, so it can be reused."""
    conn.execute(text("UPDATE research_runs SET idempotency_key = NULL WHERE api_key_id = :k AND "
                      "idempotency_key = :ik AND created_at < now() - interval '24 hours'"),
                 {"k": api_key_id, "ik": key})
    row = conn.execute(text("SELECT * FROM research_runs WHERE api_key_id = :k AND idempotency_key = :ik"),
                       {"k": api_key_id, "ik": key}).mappings().first()
    return dict(row) if row else None


def count_active_runs(conn: Connection) -> int:
    return int(conn.execute(text("SELECT count(*) FROM research_runs WHERE status IN ('queued', 'running')")).scalar_one())


def list_runs(conn: Connection, filters: dict[str, Any], sort: str, limit: int, offset: int
              ) -> tuple[int, list[dict[str, Any]]]:
    where, params = [], {"limit": limit, "offset": offset}
    for col in ("status", "outcome", "report_type"):
        if filters.get(col):
            where.append(f"{col} = CAST(:{col} AS {'run_status' if col == 'status' else 'run_outcome' if col == 'outcome' else 'report_type'})")
            params[col] = filters[col]
    if filters.get("q"):
        where.append("position(lower(:q) in lower(query)) > 0")
        params["q"] = filters["q"]
    if filters.get("created_after"):
        where.append("created_at >= :created_after")
        params["created_after"] = filters["created_after"]
    if filters.get("created_before"):
        where.append("created_at <= :created_before")
        params["created_before"] = filters["created_before"]
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    col = _SORTS[sort.lstrip("-")]  # KeyError is impossible: the router validates the name
    order = f"{col} {'DESC' if sort.startswith('-') else 'ASC'} NULLS LAST, created_at DESC"
    total = int(conn.execute(text(f"SELECT count(*) FROM research_runs {clause}"), params).scalar_one())
    rows = conn.execute(text(f"SELECT * FROM research_runs {clause} ORDER BY {order} LIMIT :limit OFFSET :offset"),
                        params).mappings().all()
    return total, [dict(r) for r in rows]


def run_progress(conn: Connection, run_id: str) -> dict[str, Any]:
    cur = conn.execute(text("SELECT agent, iteration FROM agent_traces WHERE run_id = :r "
                            "ORDER BY step_index DESC LIMIT 1"), {"r": run_id}).first()
    done = conn.execute(text("SELECT count(*) FROM agent_traces WHERE run_id = :r AND status <> 'running'"),
                        {"r": run_id}).scalar_one()
    return {"current_agent": cur[0] if cur else None, "iteration": cur[1] if cur else 0, "steps_completed": int(done)}


def run_metrics(conn: Connection, run_id: str) -> dict[str, Any]:
    rows = conn.execute(text("SELECT status::text, count(*) FROM claims WHERE run_id = :r GROUP BY status"),
                        {"r": run_id}).all()
    claims = {str(k): int(v) for k, v in rows}
    cited = conn.execute(text(
        "SELECT count(DISTINCT s.domain) FROM reports rp JOIN report_citations rc ON rc.revision_id = rp.revision_id "
        "JOIN source_chunks sc ON sc.id = rc.chunk_id JOIN sources s ON s.id = sc.source_id WHERE rp.run_id = :r"),
        {"r": run_id}).scalar_one()
    return {"independent_sources_cited": int(cited), "claims": claims}


def get_report_content(conn: Connection, run_id: str) -> dict[str, Any] | None:
    row = conn.execute(text("SELECT content FROM reports WHERE run_id = :r"), {"r": run_id}).first()
    return row[0] if row else None
