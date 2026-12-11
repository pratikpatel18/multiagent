import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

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


DEFAULT_TEST_URL = "postgresql+psycopg://research:change-me@127.0.0.1:5432/research_test"


def _unavailable(msg: str) -> None:
    if os.environ.get("CI"):
        raise RuntimeError(msg)  # in CI a missing database is a failure, never a silent skip
    pytest.skip(msg)


@pytest.fixture(scope="session")
def engine():
    url = make_url(os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_URL))
    if "test" not in (url.database or ""):
        pytest.exit(f"refusing to wipe database {url.database!r}: its name must contain 'test'", 2)
    try:
        admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            exists = c.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"),
                               {"n": url.database}).scalar()
            if not exists:
                c.execute(text(f'CREATE DATABASE "{url.database}"'))
        admin.dispose()
        eng = create_engine(url)
        with eng.connect() as c:
            c.execute(text("SELECT 1"))
    except Exception as e:  # noqa: BLE001
        _unavailable(f"test database unreachable ({e.__class__.__name__}); see TESTING.md")
        return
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
