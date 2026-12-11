"""Pure helpers for the dashboard (no Streamlit): SSE parsing, safe text, small view-models."""
import json
import re
from collections.abc import Iterable, Iterator
from typing import Any

CITE = re.compile(r"S\d+-C\d+")
AGENTS = ["retrieval", "verification", "synthesis", "critique"]
STATUS_ICON = {"verified": "🟢", "low_confidence": "🟡", "conflicting": "🔴", "unsupported": "⚪"}
STATUS_COLOUR: dict[str, Any] = {"verified": "green", "low_confidence": "orange", "conflicting": "red", "unsupported": "gray"}
STEP_ICON = {"running": "⏳", "succeeded": "✅", "failed": "❌", "skipped": "⏭️"}


def escape_md(text: str) -> str:
    """Source-derived text is shown as text, never as markdown, links, images or LaTeX."""
    return re.sub(r"([\\`*_{}\[\]()#+!|<>~$:-])", r"\\\1", text)


def parse_sse(lines: Iterable[str]) -> Iterator[tuple[str, dict[str, Any]]]:
    """(event, data) pairs from the lines of a text/event-stream; comments (: ping) are skipped."""
    event = "message"
    data: list[str] = []
    for line in lines:
        if line == "":
            if data:
                try:
                    yield event, json.loads("\n".join(data))
                except ValueError:
                    pass  # a malformed event is dropped, not fatal
            event, data = "message", []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())


def fmt_duration(ms: float | None) -> str:
    if ms is None:
        return "-"
    s = ms / 1000
    return f"{s:.1f}s" if s < 60 else f"{int(s // 60)}m {int(s % 60)}s"


def score_rows(revisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per critiqued draft, for the critique-loop chart."""
    return [{"revision": r["revision"], "score": r["critique"]["overall_score"], "passed": r["critique"]["passed"],
             "gate_failures": ", ".join(r["critique"]["hard_gate_failures"]) or "none"}
            for r in revisions if r.get("critique")]


def loop_verdict(run: dict[str, Any], selected: int | None) -> str:
    if run.get("outcome") == "passed":
        return f"Passed at revision {selected}" if selected else "Passed"
    if run.get("outcome") == "best_effort":
        return "Best effort: a human should review this report"
    return run.get("status", "")


def agent_rows(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group trace steps per agent, in pipeline order, so each agent gets one expander."""
    return [{"agent": a, "steps": [s for s in steps if s["agent"] == a]} for a in AGENTS if any(s["agent"] == a for s in steps)]
