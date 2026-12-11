"""GET /metrics/summary: the resume numbers, computed from completed runs."""
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request

from api.deps import Principal, authenticate
from core import read_service as rd

router = APIRouter(tags=["metrics"])


@router.get("/metrics/summary")
def summary(request: Request, from_: datetime | None = Query(None, alias="from"), to: datetime | None = None,
            report_type: Literal["competitor_brief", "sales_call_prep", "regulatory_summary"] | None = None,
            _: Principal = Depends(authenticate)) -> dict[str, Any]:
    with request.app.state.engine.connect() as c:
        out = rd.summary_metrics(c, {"from": from_, "to": to, "report_type": report_type})
    return {**out, "window": {"from": from_, "to": to, "report_type": report_type}}
