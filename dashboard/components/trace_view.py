"""Live timeline and per-agent expanders (E2, E3)."""
from typing import Any

import streamlit as st

from dashboard.helpers import STEP_ICON, agent_rows, fmt_duration


def render_timeline(steps: list[dict[str, Any]], current: str | None = None) -> None:
    from dashboard.helpers import AGENTS
    cols = st.columns(len(AGENTS))
    for col, agent in zip(cols, AGENTS, strict=True):
        mine = [s for s in steps if s["agent"] == agent]
        if not mine:
            icon, note = ("⏳", "running") if agent == current else ("⚪", "pending")
        else:
            last = mine[-1]
            icon, note = STEP_ICON.get(last["status"], "⚪"), fmt_duration(sum(s["duration_ms"] or 0 for s in mine))
        col.markdown(f"**{icon} {agent.title()}**")
        col.caption(note)


def render_agents(steps: list[dict[str, Any]]) -> None:
    for row in agent_rows(steps):
        total = sum(s["duration_ms"] or 0 for s in row["steps"])
        with st.expander(f"{row['agent'].title()}: {len(row['steps'])} step(s), {fmt_duration(total)}"):
            for s in row["steps"]:
                st.markdown(f"{STEP_ICON.get(s['status'], '')} **iteration {s['iteration']}**: {s['status']}, "
                            f"{fmt_duration(s['duration_ms'])}, {s['tokens_in'] or 0}→{s['tokens_out'] or 0} tokens, "
                            f"${float(s['cost_usd'] or 0):.4f}")
                if s.get("output_summary"):
                    st.json(s["output_summary"], expanded=False)
