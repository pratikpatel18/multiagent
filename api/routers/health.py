"""GET /health: no auth, never calls an external API."""
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

router = APIRouter(tags=["health"])
VERSION = "0.1.0"


@router.get("/health")
def health(request: Request) -> JSONResponse:
    st = request.app.state
    db_ok = True
    try:
        with st.engine.connect() as c:
            c.execute(text("SELECT 1"))
            internal = int(c.execute(text("SELECT count(*) FROM source_chunks "
                                          "WHERE run_id IS NULL AND faiss_id IS NOT NULL")).scalar_one())
    except Exception:  # noqa: BLE001 - any failure means "not ready"; the details belong in logs, not here
        db_ok, internal = False, 0
    faiss_ok = st.faiss is not None
    checks: dict[str, Any] = {
        "database": "ok" if db_ok else "down",
        "faiss": {"vectors": st.faiss.ntotal if faiss_ok else 0,
                  "consistent_with_db": bool(faiss_ok and db_ok and st.faiss.is_consistent(internal))},
        "embedding_model": "loaded" if st.model_loaded else "not_loaded",
        "llm_configured": bool(st.settings.llm_api_key),
        "search_configured": bool(st.settings.tavily_api_key.get_secret_value())}
    ready = db_ok and checks["faiss"]["consistent_with_db"]
    return JSONResponse({"status": "ok" if ready else "degraded", "version": VERSION, "checks": checks},
                        status_code=200 if ready else 503)
