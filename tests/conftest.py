import os

import pytest
from sqlalchemy import create_engine, text

from db.session import apply_schema, drop_all

REQUIRED = {
    "ANTHROPIC_API_KEY": "sk-ant-test-key-123456",
    "TAVILY_API_KEY": "tvly-test-key-123456",
    "POSTGRES_PASSWORD": "pw",
    "API_KEY": "apikey",
}


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.chdir(os.path.dirname(__file__))  # avoid picking up a developer's .env
    for k, v in REQUIRED.items():
        monkeypatch.setenv(k, v)
    return monkeypatch


@pytest.fixture(scope="session")
def engine():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("set TEST_DATABASE_URL (see docker-compose.dev.yml) to run DB tests")
    eng = create_engine(url)
    try:
        with eng.connect() as c:
            c.execute(text("SELECT 1"))
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"database unreachable: {e.__class__.__name__}")
    drop_all(eng)
    apply_schema(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def conn(engine):
    with engine.connect() as c:
        tx = c.begin()
        yield c
        tx.rollback()


@pytest.fixture
def new_run(engine):
    from core import trace_service as ts
    ids = []

    def make() -> str:
        with engine.begin() as c:
            ids.append(ts.create_run(c, "compare acme and globex pricing"))
        return str(ids[-1])
    yield make
    with engine.begin() as c:
        for rid in ids:
            c.execute(text("DELETE FROM research_runs WHERE id = :i"), {"i": rid})


@pytest.fixture
def run_id(new_run):
    return new_run()
