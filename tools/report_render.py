"""Markdown rendering of a Report (also reused by the export service in Phase 11)."""
from schemas.report_schema import CitedStatement, Report, ReportSection


def _cites(cites: list[str]) -> str:
    return "".join(f" [{c}]" for c in cites)


def _stmt(s: CitedStatement) -> str:
    return f"- {s.text}{_cites(s.citations)}"


def _section(sec: ReportSection) -> list[str]:
    lines = [f"## {sec.title}", ""] + [_stmt(s) for s in sec.statements]
    if sec.table:
        t = sec.table
        lines += ["", "| " + " | ".join(t.columns) + " |", "|" + "---|" * len(t.columns)]
        lines += ["| " + " | ".join((c.text + _cites(c.citations)).replace("|", "\\|") for c in row) + " |"
                  for row in t.rows]
    return lines + [""]


def to_markdown(r: Report) -> str:
    out = [f"# {r.title}", "", f"*Query: {r.query}* · revision {r.revision} · {r.generated_at}", ""]
    for sec in [r.executive_summary, *r.sections]:
        out += _section(sec)
    n = r.confidence_notes
    if n.conflicts or n.low_confidence or n.limitations:
        out += ["## Confidence notes", ""]
        for c in n.conflicts:
            out += [f"**Conflict: {c.topic}**"] + [_stmt(p) for p in c.positions]
            out += [c.note] if c.note else []
        if n.low_confidence:
            out += ["**Lower-confidence claims**"] + [_stmt(s) for s in n.low_confidence]
        if n.limitations:
            out += ["**Limitations**"] + [f"- {x}" for x in n.limitations]
        out.append("")
    out += ["## Sources", ""]
    for s in r.sources:
        out.append(f"- [{s.source_ref}] {s.title} ({s.domain})" + (f" <{s.url}>" if s.url else ""))
    return "\n".join(out) + "\n"
