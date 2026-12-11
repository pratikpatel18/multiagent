"""The demo seed: offline, free, idempotent, and it really shows a conflict and a fail-then-pass revision."""
import pytest
from sqlalchemy import text

from config import Settings
from scripts import seed_demo_data as seed


@pytest.fixture(autouse=True)
def _clean(engine):
    yield
    with engine.begin() as c:
        c.execute(text("DELETE FROM research_runs"))


async def test_seed_shows_a_conflict_and_a_failed_then_passed_revision_at_zero_cost(engine):
    rid = await seed.seed(engine, Settings(_env_file=None))
    with engine.connect() as c:
        run = c.execute(text("SELECT status, outcome, iterations_used, total_cost_usd, passed_critique, total_input_tokens "
                             "FROM research_runs WHERE id = :i"), {"i": rid}).one()
        crit = c.execute(text("SELECT iteration, passed, hard_gate_failures FROM critiques WHERE run_id = :i ORDER BY iteration"),
                         {"i": rid}).all()
        conflicts = c.execute(text("SELECT claim_ref, value FROM claims c JOIN claim_evidence e ON e.claim_id = c.id "
                                   "WHERE run_id = :i AND status = 'conflicting' AND stance = 'supports'"
                                   "  AND conflict_group_id IS NOT NULL ORDER BY claim_ref"), {"i": rid}).all()
        report = c.execute(text("SELECT content, markdown FROM reports WHERE run_id = :i"), {"i": rid}).one()
    assert (run.status, run.outcome, run.iterations_used, float(run.total_cost_usd), run.passed_critique) == (
        "completed", "passed", 2, 0.0, True)
    assert [(x.iteration, x.passed, x.hard_gate_failures) for x in crit] == [(1, False, ["HG1"]), (2, True, [])]
    assert {c.claim_ref for c in conflicts} == {"C1", "C2"}
    notes = report.content["confidence_notes"]["conflicts"]
    assert len(notes) == 1 and len(notes[0]["positions"]) == 2  # both sides are shown
    assert "20 dollars" in report.markdown and "25 dollars" in report.markdown


async def test_seeding_twice_changes_nothing_and_reset_recreates_it(engine):
    s = Settings(_env_file=None)
    first = await seed.seed(engine, s)
    assert await seed.seed(engine, s) == first
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM research_runs")).scalar_one() == 1
    again = await seed.seed(engine, s, reset=True)
    assert again != first
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM research_runs")).scalar_one() == 1


async def test_the_seed_command_prints_what_it_made(engine, monkeypatch, capsys):
    monkeypatch.setattr(seed, "get_engine", lambda: engine)
    monkeypatch.setattr(seed, "get_settings", lambda: Settings(_env_file=None))
    await seed.main(reset=False)
    out = capsys.readouterr().out
    assert "completed/passed" in out and "2 revisions" in out and "2 conflicting claims" in out
    await seed.main(reset=True)
    assert "demo run" in capsys.readouterr().out
