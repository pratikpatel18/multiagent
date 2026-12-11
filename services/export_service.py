"""DOCX export of a report (JSON and Markdown come straight from the database)."""
import io
from typing import Any

from docx import Document

from schemas.report_schema import CitedStatement, Report, ReportSection


def _line(s: CitedStatement) -> str:
    return s.text + "".join(f" [{c}]" for c in s.citations)


def _section(doc: Any, sec: ReportSection) -> None:
    doc.add_heading(sec.title, level=2)
    for s in sec.statements:
        doc.add_paragraph(_line(s), style="List Bullet")
    if sec.table:
        t = doc.add_table(rows=1, cols=len(sec.table.columns))
        t.style = "Table Grid"
        for i, name in enumerate(sec.table.columns):
            t.rows[0].cells[i].text = name
        for row in sec.table.rows:
            cells = t.add_row().cells
            for i, c in enumerate(row):
                cells[i].text = c.text + "".join(f" [{x}]" for x in c.citations)


def to_docx(r: Report) -> bytes:
    doc = Document()
    doc.add_heading(r.title, level=1)
    doc.add_paragraph(f"Query: {r.query} · revision {r.revision} · {r.generated_at}")
    for sec in [r.executive_summary, *r.sections]:
        _section(doc, sec)
    n = r.confidence_notes
    if n.conflicts or n.low_confidence or n.limitations:
        doc.add_heading("Confidence notes", level=2)
        for c in n.conflicts:
            doc.add_paragraph(f"Conflict: {c.topic}").runs[0].bold = True
            for p in c.positions:
                doc.add_paragraph(_line(p), style="List Bullet")
            if c.note:
                doc.add_paragraph(c.note)
        for s in n.low_confidence:
            doc.add_paragraph(_line(s), style="List Bullet")
        for x in n.limitations:
            doc.add_paragraph(f"Limitation: {x}", style="List Bullet")
    doc.add_heading("Sources", level=2)
    for src in r.sources:
        doc.add_paragraph(f"[{src.source_ref}] {src.title} ({src.domain})" + (f" {src.url}" if src.url else ""),
                          style="List Bullet")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
