"""Trace, sources, claims, citations, revisions and claim labels for one run."""
from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from api.deps import Principal, authenticate, get_run_or_404
from api.errors import ApiError
from core import read_service as rd
from schemas.api_schema import ClaimLabel
from schemas.report_schema import Report
from tools.citation_checker import iter_items

router = APIRouter(prefix="/research/{run_id}", tags=["evidence"])
Statuses = "verified|low_confidence|conflicting|unsupported"


@router.get("/trace")
def trace(run_id: str, request: Request, since_step: int = Query(0, ge=0),
          _: Principal = Depends(authenticate)) -> dict[str, Any]:
    get_run_or_404(request, run_id)
    with request.app.state.engine.connect() as c:
        return {"steps": rd.trace_steps(c, run_id, since_step)}


@router.get("/sources")
def sources(run_id: str, request: Request, include_chunks: bool = False, cited_only: bool = False,
            _: Principal = Depends(authenticate)) -> dict[str, Any]:
    get_run_or_404(request, run_id)
    with request.app.state.engine.connect() as c:
        return {"sources": rd.sources(c, run_id, include_chunks, cited_only)}


@router.get("/claims")
def claims(run_id: str, request: Request, status: str | None = Query(None, pattern=f"^({Statuses})$"),
           subject: str | None = Query(None, max_length=200), include_evidence: bool = False,
           _: Principal = Depends(authenticate)) -> dict[str, Any]:
    get_run_or_404(request, run_id)
    with request.app.state.engine.connect() as c:
        summary, rows = rd.claims(c, run_id, status, subject, include_evidence)
    return {"summary": summary, "claims": rows}


@router.get("/citations")
def citations(run_id: str, request: Request, _: Principal = Depends(authenticate)) -> dict[str, Any]:
    get_run_or_404(request, run_id)
    with request.app.state.engine.connect() as c:
        rows, rep = rd.citation_rows(c, run_id), rd.report_for_export(c, run_id, None)
    texts = {}
    if rep:
        texts = {(k, i): t for k, i, t, _c, _cell in iter_items(Report.model_validate(rep["content"]))}
    grouped: dict[tuple[str, int], dict[str, Any]] = {}
    for r in rows:
        key = (r["section_key"], r["statement_idx"])
        g = grouped.setdefault(key, {"section_key": key[0], "statement_idx": key[1], "statement": texts.get(key),
                                     "claim_ref": r["claim_ref"], "claim_status": r["claim_status"], "chunks": []})
        g["chunks"].append({k: r[k] for k in ("chunk_ref", "source_title", "url", "excerpt")})
    return {"citations": list(grouped.values())}


@router.get("/revisions")
def revisions(run_id: str, request: Request, include_content: bool = False,
              _: Principal = Depends(authenticate)) -> dict[str, Any]:
    get_run_or_404(request, run_id)
    with request.app.state.engine.connect() as c:
        selected, rows = rd.revisions(c, run_id, include_content)
    return {"selected_revision": selected, "revisions": rows}


@router.post("/claims/{claim_ref}/label")
def label(run_id: str, claim_ref: str, body: ClaimLabel, request: Request,
          _: Principal = Depends(authenticate)) -> dict[str, Any]:
    get_run_or_404(request, run_id)
    with request.app.state.engine.begin() as c:
        if not rd.label_claim(c, run_id, claim_ref, body.grounded, body.error_type, body.notes):
            raise ApiError(404, "NOT_FOUND", "Claim not found")
    return {"claim_ref": claim_ref, **body.model_dump()}
