import pytest
from pydantic import ValidationError

from schemas.report_schema import CitedStatement, ConflictNote, FeedbackItem, FinalReport, Report

ST = {"text": "Competitor raised prices by 15%.", "confidence_label": "verified"}


def report(statements=None, table=None, **kw):
    d = {
        "title": "t", "query": "q query", "report_type": "competitor_brief",
        "executive_summary": {"key": "exec", "title": "Summary",
                              "statements": statements if statements is not None
                              else [{**ST, "citations": ["S1-C1"]}], "table": table},
        "sections": [{"key": "findings", "title": "Findings", "statements": []}],
        "confidence_notes": {}, "sources": [{"source_ref": "S1", "title": "x", "domain": "a.com",
                                             "origin": "web", "retrieved_at": "2026-01-01T00:00:00Z"}],
        "generated_at": "2026-01-01T00:00:00Z", **kw,
    }
    return d


def test_report_accepts_uncited_final_rejects():
    d = report([{**ST, "citations": []}])
    Report.model_validate(d)
    with pytest.raises(ValidationError):
        FinalReport.model_validate(d)


def test_final_rejects_bad_citation_format():
    with pytest.raises(ValidationError, match="bad citation"):
        FinalReport.model_validate(report([{**ST, "citations": ["S3C2"]}]))


def test_final_rejects_uncited_numeric_cell():
    table = {"columns": ["a", "b"], "rows": [[{"text": "Plan"}, {"text": "$20", "citations": []}]]}
    with pytest.raises(ValidationError, match="table cell"):
        FinalReport.model_validate(report(table=table))
    table["rows"][0][1]["citations"] = ["S1-C1"]
    FinalReport.model_validate(report(table=table))


def test_conflict_needs_two_positions():
    p = CitedStatement(**ST, citations=["S1-C1"])
    with pytest.raises(ValidationError):
        ConflictNote(topic="x", positions=[p])
    ConflictNote(topic="x", positions=[p, p])


def test_feedback_instruction_min_length():
    with pytest.raises(ValidationError):
        FeedbackItem(section_key="a", issue="b", severity="minor", instruction="too short")


def test_roundtrip():
    r = Report.model_validate(report())
    again = Report.model_validate_json(r.model_dump_json())
    assert again.model_dump_json() == r.model_dump_json()
