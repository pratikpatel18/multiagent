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
) -> UUID:
    row = conn.execute(
        text(
            "INSERT INTO research_runs (query, report_type, config, api_key_id, idempotency_key) "
            "VALUES (:q, CAST(:rt AS report_type), CAST(:cfg AS jsonb), :k, :ik) RETURNING id"
        ),
        {"q": query, "rt": report_type, "cfg": json.dumps(config or {}), "k": api_key_id,
         "ik": idempotency_key},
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
