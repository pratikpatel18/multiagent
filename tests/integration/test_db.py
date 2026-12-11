import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from core import trace_service as ts

VIEWS = ["v_run_metrics", "v_summary_metrics", "v_benchmark_summary", "v_benchmark_accuracy"]


def test_insert_and_read_back(conn):
    rid = ts.create_run(conn, "what is acme pricing", config={"a": 1})
    ts.update_status(conn, rid, "running")
    row = ts.get_run(conn, rid)
    assert row["query"] == "what is acme pricing" and row["status"] == "running"
    assert row["config"] == {"a": 1} and row["started_at"] is not None


def test_finished_requires_outcome(conn):
    rid = ts.create_run(conn, "what is acme pricing")
    with pytest.raises(IntegrityError, match="chk_finished_has_outcome"):
        ts.update_status(conn, rid, "completed")


@pytest.mark.parametrize("view", VIEWS)
def test_views_select_empty_and_seeded(conn, view):
    conn.execute(text(f"SELECT * FROM {view}")).fetchall()
    rid = ts.create_run(conn, "what is acme pricing")
    ts.update_status(conn, rid, "completed", outcome="passed")
    conn.execute(text(f"SELECT * FROM {view}")).fetchall()
