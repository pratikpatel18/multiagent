"""POST /research, GET /research, GET /research/{id}. Thin: validation and shaping only."""
import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.exc import IntegrityError

from api.deps import Principal, authenticate, rate_limited
from api.errors import ApiError
from core import trace_service as ts
from schemas.api_schema import ResearchRequest, RunCreated, RunList

router = APIRouter(prefix="/research", tags=["research"])


def _iso(v: Any) -> Any:
    return v.isoformat().replace("+00:00", "Z") if isinstance(v, datetime) else v


def _num(v: Any) -> float | None:
    return None if v is None else float(v)


def _links(rid: str) -> dict[str, str]:
    return {"self": f"/research/{rid}", "stream": f"/research/{rid}/stream",
            "trace": f"/research/{rid}/trace", "report": f"/research/{rid}/report"}


def _created(run: dict[str, Any]) -> dict[str, Any]:
    rid = str(run["id"])
    return {"run_id": rid, "status": run["status"], "query": run["query"], "report_type": run["report_type"],
            "created_at": _iso(run["created_at"]), "links": _links(rid)}


def _item(r: dict[str, Any]) -> dict[str, Any]:
    return {"run_id": str(r["id"]), "query": r["query"], "report_type": r["report_type"], "status": r["status"],
            "outcome": r["outcome"], "final_score": _num(r["final_score"]), "iterations_used": r["iterations_used"],
            "duration_ms": r["duration_ms"], "total_cost_usd": _num(r["total_cost_usd"]),
            "created_at": _iso(r["created_at"]), "completed_at": _iso(r["completed_at"])}


@router.post("", status_code=202, response_model=RunCreated)
async def start_run(req: ResearchRequest, request: Request,
                    principal: Principal = Depends(authenticate)) -> dict[str, Any]:
    # shortcut: the DB calls below are short and run on the event loop; move to a threadpool if they grow
    rate_limited(request, principal=principal)
    st, engine, svc = request.app.state, request.app.state.engine, request.app.state.run_service
    ik = request.headers.get("Idempotency-Key")
    if ik:
        with engine.begin() as c:
            if existing := ts.find_idempotent_run(c, principal.key_id, ik):
                return _created(existing)
    with engine.connect() as c:
        if ts.count_active_runs(c) >= st.settings.max_concurrent_runs:
            raise ApiError(429, "TOO_MANY_RUNS", f"At most {st.settings.max_concurrent_runs} runs can be active at once",
                           headers={"Retry-After": "10"})
    options = req.options.model_dump(include=req.options.model_fields_set)  # only what the client chose
    try:
        rid = svc.create(req.query, req.report_type, options, api_key_id=principal.key_id,
                         idempotency_key=ik, metadata=req.metadata)
    except IntegrityError:  # a parallel request with the same Idempotency-Key won the race
        with engine.begin() as c:
            existing = ts.find_idempotent_run(c, principal.key_id, ik or "")
        if existing is None:
            raise
        return _created(existing)
    svc.start(rid)
    with engine.connect() as c:
        run = ts.get_run(c, uuid.UUID(rid))
    assert run is not None
    return _created(run)


@router.get("", response_model=RunList)
def list_runs(request: Request, _: Principal = Depends(authenticate),
              status: Literal["queued", "running", "completed", "failed", "cancelled"] | None = None,
              outcome: Literal["passed", "best_effort", "cancelled", "failed"] | None = None,
              report_type: Literal["competitor_brief", "sales_call_prep", "regulatory_summary"] | None = None,
              q: str | None = Query(None, max_length=200), created_after: datetime | None = None,
              created_before: datetime | None = None,
              sort: Literal["created_at", "-created_at", "duration_ms", "-duration_ms", "final_score",
                            "-final_score"] = "-created_at",
              limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)) -> dict[str, Any]:
    filters = {"status": status, "outcome": outcome, "report_type": report_type, "q": q,
               "created_after": created_after, "created_before": created_before}
    with request.app.state.engine.connect() as c:
        total, rows = ts.list_runs(c, filters, sort, limit, offset)
    return {"total": total, "limit": limit, "offset": offset, "items": [_item(r) for r in rows]}


@router.get("/{run_id}")
def get_run(run_id: str, request: Request, _: Principal = Depends(authenticate)) -> dict[str, Any]:
    try:
        uid = uuid.UUID(run_id)
    except ValueError:
        raise ApiError(404, "NOT_FOUND", "Run not found") from None
    with request.app.state.engine.connect() as c:
        run = ts.get_run(c, uid)
        if run is None:
            raise ApiError(404, "NOT_FOUND", "Run not found")
        out: dict[str, Any] = {**_created(run), "started_at": _iso(run["started_at"]),
                               "completed_at": _iso(run["completed_at"]), "warnings": run["warnings"]}
        if run["status"] in ("queued", "running"):
            out["progress"] = {**ts.run_progress(c, run_id), "sub_queries": run["sub_queries"]}
        elif run["status"] == "completed":
            out.update(outcome=run["outcome"], iterations_used=run["iterations_used"],
                       final_score=_num(run["final_score"]), passed_critique=run["passed_critique"],
                       metrics={"duration_ms": run["duration_ms"], "tokens_in": run["total_input_tokens"],
                                "tokens_out": run["total_output_tokens"], "total_cost_usd": _num(run["total_cost_usd"]),
                                "search_calls": run["search_calls"], **ts.run_metrics(c, run_id)},
                       report=ts.get_report_content(c, run_id))
        elif run["status"] == "failed":
            out["error"] = {"code": run["error_code"], "message": run["error_message"]}
        else:  # cancelled
            out["outcome"] = run["outcome"]
    return out
