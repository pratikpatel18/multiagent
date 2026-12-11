import operator
from typing import Annotated, Any, TypedDict


class ResearchState(TypedDict, total=False):
    # inputs
    run_id: str
    query: str
    report_type: str
    options: dict[str, Any]
    # retrieval
    sub_queries: list[str]
    chunks: list[dict[str, Any]]
    # verification
    claims: list[dict[str, Any]]
    # loop
    iteration: int
    max_iterations: int
    drafts: Annotated[list[dict[str, Any]], operator.add]
    critiques: Annotated[list[dict[str, Any]], operator.add]
    feedback: list[dict[str, Any]]
    # control
    stop_reason: str
    warnings: Annotated[list[dict[str, Any]], operator.add]
    step_counter: int
    # final
    final_report: dict[str, Any]
    final_revision: int
    passed: bool
    outcome: str
    error_code: str
