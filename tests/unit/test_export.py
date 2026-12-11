import io

from docx import Document

from schemas.report_schema import Report
from services.export_service import to_docx


def st(text, cites, label="verified"):
    return {"text": text, "citations": cites, "claim_ref": "C1", "confidence_label": label}


def test_docx_keeps_tables_conflicts_limitations_and_sources():
    report = Report.model_validate({
        "title": "Acme", "query": "q", "report_type": "competitor_brief", "generated_at": "2026-12-11", "revision": 2,
        "executive_summary": {"key": "executive_summary", "title": "Summary", "statements": [st("Acme costs money.", ["S1-C1"])]},
        "sections": [{"key": "pricing", "title": "Pricing", "statements": [],
                      "table": {"columns": ["Plan", "Price"], "rows": [[{"text": "Pro"}, {"text": "$20", "citations": ["S1-C1"]}]]}}],
        "confidence_notes": {"conflicts": [{"topic": "Pro price", "note": "Sources disagree.",
                                            "positions": [st("Pro is $20.", ["S1-C1"], "conflicting"), st("Pro is $25.", ["S2-C1"], "conflicting")]}],
                             "low_confidence": [st("One source says X.", ["S2-C1"], "low_confidence")], "limitations": ["Best effort."]},
        "sources": [{"source_ref": "S1", "title": "Acme pricing", "url": "https://a.com/p", "domain": "a.com",
                     "origin": "web", "retrieved_at": "2026-12-11"}]})
    doc = Document(io.BytesIO(to_docx(report)))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "Conflict: Pro price" in text and "Pro is $25. [S2-C1]" in text and "Limitation: Best effort." in text
    assert "[S1] Acme pricing (a.com) https://a.com/p" in text
    assert [c.text for c in doc.tables[0].rows[1].cells] == ["Pro", "$20 [S1-C1]"]
