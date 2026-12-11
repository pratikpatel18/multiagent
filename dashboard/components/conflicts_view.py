"""Claims table with confidence colours, conflicts side by side, and spot-check labelling (E5, E10)."""
from typing import Any

import streamlit as st

from dashboard.components.report_view import statement
from dashboard.helpers import STATUS_ICON


def render_conflicts(notes: dict[str, Any], lookup: dict[str, dict[str, Any]]) -> None:
    for cn in notes.get("conflicts", []):
        st.markdown(f"##### 🔴 {cn['topic']}")
        cols = st.columns(len(cn["positions"]))
        for col, pos in zip(cols, cn["positions"], strict=True):
            with col, st.container(border=True):
                statement(pos, lookup)
        if cn.get("note"):
            st.caption(cn["note"])
    for st_ in notes.get("low_confidence", []):
        statement(st_, lookup)
    for lim in notes.get("limitations", []):
        st.caption(f"Limitation: {lim}")


def render_claims(claims: list[dict[str, Any]]) -> None:
    st.dataframe([{"": STATUS_ICON.get(c["status"], ""), "claim": c["claim_ref"], "status": c["status"],
                   "confidence": round(c["confidence"], 2), "independent sources": c["independent_source_count"],
                   "text": c["text"]} for c in claims], use_container_width=True, hide_index=True)


def render_labelling(client: Any, run_id: str, claims: list[dict[str, Any]]) -> None:
    """Spot-check: record whether a claim really is supported by its sources (feeds the metrics page)."""
    with st.form("label_form", clear_on_submit=True):
        ref = st.selectbox("Claim", [c["claim_ref"] for c in claims],
                           format_func=lambda r: f"{r}: " + next(c["text"] for c in claims if c["claim_ref"] == r)[:90])
        grounded = st.radio("Is it supported by the cited sources?", ["Grounded", "Not grounded"], horizontal=True)
        err = st.selectbox("If not grounded, what went wrong?", [None, "false_verified", "false_conflict", "wrong_chunk", "other"])
        notes = st.text_input("Notes (optional)")
        if st.form_submit_button("Save label"):
            client.label_claim(run_id, ref, grounded == "Grounded", None if grounded == "Grounded" else err, notes)
            st.success(f"Saved label for {ref}")
