import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

CITE_ID = re.compile(r"^S\d+-C\d+$")
_HAS_NUMBER = re.compile(r"\d")


class CitedStatement(BaseModel):
    text: str = Field(min_length=10)
    citations: list[str] = []  # may be empty in a draft (HG1); FinalReport forbids it
    claim_ref: str | None = None
    confidence_label: Literal["verified", "low_confidence", "conflicting"]


class TableCell(BaseModel):
    text: str
    citations: list[str] = []  # required when text contains a number (HG1)
    claim_ref: str | None = None


class ReportTable(BaseModel):
    columns: list[str] = Field(min_length=2)
    rows: list[list[TableCell]] = Field(min_length=1)


class ReportSection(BaseModel):
    key: str
    title: str
    statements: list[CitedStatement] = []
    table: ReportTable | None = None


class ConflictNote(BaseModel):
    topic: str
    positions: list[CitedStatement] = Field(min_length=2)  # always both sides
    note: str = ""


class ConfidenceNotes(BaseModel):
    conflicts: list[ConflictNote] = []
    low_confidence: list[CitedStatement] = []
    limitations: list[str] = []


class SourceEntry(BaseModel):
    source_ref: str
    title: str
    url: str | None = None
    domain: str
    origin: Literal["web", "internal"]
    published_at: str | None = None
    retrieved_at: str


class Report(BaseModel):  # what Synthesis returns: a draft
    title: str
    query: str
    report_type: Literal["competitor_brief", "sales_call_prep", "regulatory_summary"]
    executive_summary: ReportSection
    sections: list[ReportSection] = Field(min_length=1)
    confidence_notes: ConfidenceNotes
    sources: list[SourceEntry] = Field(min_length=1)
    generated_at: str
    revision: int = 1


class FinalReport(Report):  # what finalize stores and the API returns
    @model_validator(mode="after")
    def _strict_citations(self) -> "FinalReport":
        def check(cites: list[str], where: str) -> None:
            if not cites:
                raise ValueError(f"{where}: missing citation")
            for c in cites:
                if not CITE_ID.match(c):
                    raise ValueError(f"{where}: bad citation id {c!r}")

        notes = self.confidence_notes
        stmts = [(s.key, st) for s in [self.executive_summary, *self.sections] for st in s.statements]
        stmts += [("confidence_notes", st) for cn in notes.conflicts for st in cn.positions]
        stmts += [("confidence_notes", st) for st in notes.low_confidence]
        for key, st in stmts:
            check(st.citations, f"{key} statement {st.text[:30]!r}")
        for s in [self.executive_summary, *self.sections]:
            if s.table:
                for row in s.table.rows:
                    for cell in row:
                        if cell.citations or _HAS_NUMBER.search(cell.text):
                            check(cell.citations, f"{s.key} table cell {cell.text!r}")
        return self


class RubricScores(BaseModel):  # explicit fields: structured outputs reject open dicts
    factual_grounding: float
    completeness: float
    source_coverage: float
    confidence_calibration: float
    clarity: float

    @field_validator("*")
    @classmethod
    def _unit_range(cls, v: float) -> float:
        if not 0 <= v <= 1:
            raise ValueError("score must be between 0 and 1")
        return v


class FeedbackItem(BaseModel):
    section_key: str
    issue: str
    severity: Literal["critical", "major", "minor"]
    instruction: str = Field(min_length=15)


class CritiqueResult(BaseModel):
    iteration: int
    scores: RubricScores
    overall_score: float = Field(ge=0, le=1)
    hard_gate_failures: list[str] = []
    passed: bool
    feedback: list[FeedbackItem] = []
    citation_check: dict = {}
