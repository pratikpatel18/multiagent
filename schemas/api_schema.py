from typing import Any, Literal

from pydantic import BaseModel, Field


class ResearchOptions(BaseModel):
    max_iterations: int = Field(3, ge=1, le=5)
    pass_threshold: float = Field(0.80, ge=0.5, le=0.95)
    max_subqueries: int = Field(5, ge=1, le=8)
    use_internal_kb: bool = True
    use_web_search: bool = True
    min_independent_sources: int = Field(2, ge=1, le=4)
    max_cost_usd: float = Field(1.0, gt=0)
    include_domains: list[str] = []
    exclude_domains: list[str] = []


class ResearchRequest(BaseModel):
    query: str = Field(min_length=5, max_length=2000)
    report_type: Literal["competitor_brief", "sales_call_prep", "regulatory_summary"] = (
        "competitor_brief"
    )
    options: ResearchOptions = Field(default_factory=ResearchOptions)
    metadata: dict[str, Any] = {}


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[dict[str, Any]] = []
    request_id: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody


class RunSummary(BaseModel):
    run_id: str
    query: str
    report_type: str
    status: Literal["queued", "running", "completed", "failed", "cancelled"]
    outcome: Literal["passed", "best_effort", "cancelled", "failed"] | None = None
    final_score: float | None = None
    iterations_used: int = 0
    total_cost_usd: float = 0.0
    created_at: str
    links: dict[str, str] = {}


class RunCreated(BaseModel):
    run_id: str
    status: Literal["queued", "running", "completed", "failed", "cancelled"]
    query: str
    report_type: str
    created_at: str
    links: dict[str, str]


class RunListItem(BaseModel):
    run_id: str
    query: str
    report_type: str
    status: str
    outcome: str | None = None
    final_score: float | None = None
    iterations_used: int = 0
    duration_ms: int | None = None
    total_cost_usd: float | None = None
    created_at: str
    completed_at: str | None = None


class RunList(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[RunListItem]


class ClaimLabel(BaseModel):
    grounded: bool
    error_type: Literal["false_verified", "false_conflict", "wrong_chunk", "other"] | None = None
    notes: str | None = Field(None, max_length=2000)
