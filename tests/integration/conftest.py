"""Shared fixture for the API tests: an app wired to the test database and a scripted service."""
import httpx
import pytest
from sqlalchemy import text

from api.deps import seed_api_key
from api.main import create_app
from config import Settings
from services.run_service import RunService
from tools.faiss_retriever import FaissRetriever


@pytest.fixture
def make_app(engine, tmp_path):
    seed_api_key(engine, "apikey", 10)
    clients = []

    def make(run_service=None, faiss=None, **settings):
        s = Settings(_env_file=None, **settings)
        svc = run_service or RunService(engine, s)
        svc.start = lambda rid: None  # type: ignore[method-assign]  # most tests only need the queued row
        faiss = faiss or FaissRetriever(tmp_path / "idx", embed=lambda t: __import__("numpy").zeros((len(t), 384), "float32"))
        app = create_app(s, engine, svc, faiss)
        app.state.model_loaded = True
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t")
        clients.append(c)
        return app, c
    yield make
    with engine.begin() as c:
        c.execute(text("DELETE FROM research_runs"))
        c.execute(text("DELETE FROM api_keys"))
        c.execute(text("DELETE FROM documents"))
