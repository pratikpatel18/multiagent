"""Report viewer: statements as plain text with a clickable popover per [S#-C#] citation (E4)."""
from typing import Any

import streamlit as st

from dashboard.helpers import STATUS_COLOUR, escape_md


def citation_lookup(citations: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """chunk_ref -> {source_title, url, excerpt}, from /citations."""
    return {ch["chunk_ref"]: ch for c in citations for ch in c["chunks"]}


def statement(st_: dict[str, Any], lookup: dict[str, dict[str, Any]]) -> None:
    label = st_.get("confidence_label")
    if label and label != "verified":
        st.badge(label.replace("_", " "), color=STATUS_COLOUR.get(label, "gray"))
    st.markdown(escape_md(st_["text"]))
    cites = st_.get("citations", [])
    if cites:
        cols = st.columns(min(len(cites), 6) + 1)
        for col, cid in zip(cols, cites[:6], strict=False):
            ch = lookup.get(cid)
            with col.popover(cid):
                if ch is None:
                    st.write("Source not found for this citation.")
                    continue
                st.markdown(f"**{escape_md(ch.get('source_title') or 'Untitled')}**")
                if ch.get("url"):
                    st.link_button("Open source", ch["url"])
                st.text(ch.get("excerpt", ""))  # st.text: the source's own words, never rendered as markdown/HTML


def _table(tb: dict[str, Any], lookup: dict[str, dict[str, Any]]) -> None:
    st.table([{col: escape_md(" ".join([cell["text"], *[f"[{c}]" for c in cell.get("citations", [])]]))
               for col, cell in zip(tb["columns"], row, strict=False)} for row in tb["rows"]])


def render_section(sec: dict[str, Any], lookup: dict[str, dict[str, Any]]) -> None:
    st.subheader(sec["title"])
    for s in sec.get("statements", []):
        statement(s, lookup)
    if sec.get("table"):
        _table(sec["table"], lookup)


def render_report(report: dict[str, Any], lookup: dict[str, dict[str, Any]]) -> None:
    st.header(report["title"])
    render_section(report["executive_summary"], lookup)
    for sec in report["sections"]:
        render_section(sec, lookup)
    with st.expander(f"Sources ({len(report['sources'])})"):
        for s in report["sources"]:
            st.markdown(f"**{s['source_ref']}** {escape_md(s['title'])}  \n{s['domain']} · {s['origin']}")
