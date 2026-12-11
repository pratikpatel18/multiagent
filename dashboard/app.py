"""Streamlit dashboard: Research · History · Documents · Metrics. Talks to the API over HTTP only.
Run: streamlit run dashboard/app.py   (env: API_BASE_URL, API_KEY)"""
import os
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so `dashboard.*` imports work under `streamlit run`

from dashboard.api_client import ACTIVE, ApiClient, ApiError
from dashboard.components.conflicts_view import render_claims, render_conflicts, render_labelling
from dashboard.components.report_view import citation_lookup, render_report
from dashboard.components.trace_view import render_agents, render_timeline
from dashboard.helpers import fmt_duration, loop_verdict, score_rows

PAGES = ["Research", "History", "Documents", "Metrics"]
REPORT_TYPES = ["competitor_brief", "sales_call_prep", "regulatory_summary"]

st.set_page_config(page_title="Research Reports", page_icon="🔎", layout="wide")


def client() -> ApiClient:
    if "client" not in st.session_state:  # tests inject one
        st.session_state["client"] = ApiClient(os.environ.get("API_BASE_URL", "http://localhost:8000"),
                                               os.environ.get("API_KEY", ""))
    return st.session_state["client"]


def open_run(run_id: str) -> None:
    st.session_state["run_id"], st.session_state["page"] = run_id, "Research"


def fail(e: ApiError) -> None:
    st.error(f"{e.message}" if e.code != "UNREACHABLE" else f"{e.message}. Is the API running?")


# ---- Research -------------------------------------------------------------------------------------------
def page_research(c: ApiClient) -> None:
    st.title("Research")
    with st.form("new_run"):
        query = st.text_area("What do you want to research?", height=90, placeholder="Compare pricing of the top 3 SaaS analytics tools")
        rtype = st.selectbox("Report type", REPORT_TYPES, format_func=lambda t: t.replace("_", " ").title())
        with st.expander("Advanced options"):
            iters = st.slider("Maximum revision loops", 1, 5, 3)
            thr = st.slider("Pass threshold", 0.5, 0.95, 0.8, 0.05)
            kb = st.checkbox("Use my uploaded documents", True)
            web = st.checkbox("Search the web", True)
            cost = st.number_input("Maximum cost (USD)", 0.05, 5.0, 1.0, 0.05)
        go = st.form_submit_button("Start research", type="primary")
    if go:
        try:
            run = c.start_run(query, rtype, {"max_iterations": iters, "pass_threshold": thr, "use_internal_kb": kb,
                                             "use_web_search": web, "max_cost_usd": cost})
            st.session_state["run_id"] = run["run_id"]
        except ApiError as e:
            fail(e)
            return
    if rid := st.session_state.get("run_id"):
        try:
            show_run(c, rid)
        except ApiError as e:
            fail(e)


def show_run(c: ApiClient, rid: str) -> None:
    run = c.get_run(rid)
    st.divider()
    st.caption(f"Run {rid} · {run['query']}")
    if run["status"] in ACTIVE:
        live(c, rid)
        return
    steps = c.trace(rid)
    if run["status"] == "failed":
        st.error(f"The run failed: {run.get('error', {}).get('message', 'unknown error')} ({run.get('error', {}).get('code')})")
        render_timeline(steps)
        render_agents(steps)
        return
    if run["status"] == "cancelled":
        st.warning("This run was cancelled.")
        render_agents(steps)
        return
    selected, revs = c.revisions(rid)
    (st.success if run["outcome"] == "passed" else st.warning)(loop_verdict(run, selected))
    m = run["metrics"]
    a, b, d, e = st.columns(4)
    a.metric("Score", f"{run['final_score']:.2f}" if run["final_score"] is not None else "-")
    b.metric("Time", fmt_duration(m["duration_ms"]))
    d.metric("Cost", f"${m['total_cost_usd']:.4f}")
    e.metric("Sources cited", m["independent_sources_cited"])
    for w in run.get("warnings") or []:
        st.warning(str(w))
    claims, cites = c.claims(rid), c.citations(rid)
    lookup = citation_lookup(cites)
    t_report, t_conf, t_loop, t_trace, t_export = st.tabs(["Report", "Confidence & conflicts", "Critique loop", "Agents", "Export"])
    with t_report:
        render_report(run["report"], lookup)
    with t_conf:
        render_conflicts(run["report"]["confidence_notes"], lookup)
        st.subheader("All claims")
        render_claims(claims)
        st.subheader("Spot-check a claim")
        render_labelling(c, rid, claims)
    with t_loop:
        rows = score_rows(revs)
        if rows:
            st.line_chart(rows, x="revision", y="score")
            st.dataframe(rows, use_container_width=True, hide_index=True)
            threshold = (run.get("config") or {}).get("pass_threshold")
            if threshold:
                st.caption(f"Pass threshold {threshold}")
        for r in revs:
            if r["critique"] and r["critique"]["feedback"]:
                with st.expander(f"Revision {r['revision']}: feedback given to the writer"):
                    for f in r["critique"]["feedback"]:
                        st.markdown(f"- **{f['severity']}** · {f['section_key']}: {f['instruction']}")
    with t_trace:
        render_timeline(steps)
        render_agents(steps)
    with t_export:
        x, y, z = st.columns(3)
        x.download_button("Markdown", c.export(rid, "md"), f"report_{rid[:8]}.md", "text/markdown")
        y.download_button("Word (.docx)", c.export(rid, "docx"), f"report_{rid[:8]}.docx",
                          "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        z.download_button("JSON", c.export(rid, "json"), f"report_{rid[:8]}.json", "application/json")


def live(c: ApiClient, rid: str) -> None:
    """Follow a running run: every event (or poll tick) redraws the timeline from the trace."""
    if st.button("Cancel run"):
        c.cancel(rid)
        st.rerun()
    box, note = st.empty(), st.empty()
    for ev, data in c.events(rid):
        steps = c.trace(rid)
        running = next((s["agent"] for s in reversed(steps) if s["status"] == "running"), None)
        with box.container():
            render_timeline(steps, running)
        if ev == "critique_result":
            note.info(f"Critique {data['iteration']}: score {data['overall_score']:.2f}, "
                      + ("passed" if data["passed"] else "needs revision"))
        if ev == "run_finished":
            break
    st.rerun()


# ---- History --------------------------------------------------------------------------------------------
def page_history(c: ApiClient) -> None:
    st.title("History")
    runs = c.list_runs(limit=50)
    if not runs["items"]:
        st.info("No runs yet. Start one on the Research page.")
        return
    for r in runs["items"]:
        a, b, d, t, f = st.columns([5, 2, 1, 1, 2])
        a.markdown(r["query"][:90])
        b.caption(f"{r['status']} · {r['outcome'] or ''}")
        d.caption(f"{r['final_score']:.2f}" if r["final_score"] is not None else "-")
        t.caption(fmt_duration(r["duration_ms"]))
        with f:
            g, h = st.columns(2)
            g.button("Open", key=f"o{r['run_id']}", on_click=open_run, args=(r["run_id"],))
            if r["status"] not in ACTIVE and h.button("Delete", key=f"d{r['run_id']}"):
                c.delete_run(r["run_id"])
                st.rerun()


# ---- Documents ------------------------------------------------------------------------------------------
def page_documents(c: ApiClient) -> None:
    st.title("Documents")
    st.caption("Files you add here can be used as internal sources (.txt .md .pdf .docx).")
    up = st.file_uploader("Add a document", type=["txt", "md", "pdf", "docx"])
    dtype = st.selectbox("Type", ["other", "competitor_brief", "policy", "report"])
    if up and st.button("Upload"):
        try:
            with st.spinner("Reading and indexing…"):
                d = c.upload(up.name, up.getvalue(), up.name.rsplit(".", 1)[0], dtype)
            st.success(f"Added {d['title']} ({d['num_chunks']} chunks)")
        except ApiError as e:
            fail(e)
    docs = c.documents(limit=100)["items"]
    for d in docs:
        a, b, x = st.columns([6, 2, 1])
        a.markdown(f"**{d['title']}** · {d['doc_type']}")
        b.caption(f"{d['num_chunks']} chunks")
        if x.button("Delete", key=f"del{d['document_id']}"):
            c.delete_document(d["document_id"])
            st.rerun()
    if not docs:
        st.info("No documents yet.")
    elif st.button("Rebuild search index"):
        st.success(f"Reindexed {c.reindex()['vectors']} vectors")


# ---- Metrics --------------------------------------------------------------------------------------------
def page_metrics(c: ApiClient) -> None:
    st.title("Metrics")
    m = c.metrics()
    if not m["runs"]:
        st.info("No completed runs yet.")
        return
    a, b, d, e = st.columns(4)
    a.metric("Completed runs", m["runs"])
    b.metric("Average time per report", fmt_duration((m["avg_seconds_per_report"] or 0) * 1000))
    d.metric("Passed first time", f"{m['first_pass_rate_pct']:.0f}%" if m["first_pass_rate_pct"] is not None else "-")
    e.metric("Average cost", f"${m['avg_cost_usd']:.4f}" if m["avg_cost_usd"] is not None else "-")
    st.caption(f"Average sources per report: {m['avg_sources_per_report']} · average revisions: {m['avg_iterations']}"
               f" · average score lift from revising: {m['avg_score_lift']}")
    st.caption("Manual-baseline speed-up and spot-check accuracy come from benchmarks (a later phase).")


def main() -> None:
    c = client()
    st.sidebar.title("🔎 Research")
    page = st.sidebar.radio("Page", PAGES, key="page", label_visibility="collapsed")
    try:
        health = c.health()
        st.sidebar.caption("API: ✅ ready" if health.get("status") == "ok" else "API: ⚠️ degraded")
    except Exception:  # noqa: BLE001 - any failure to reach the API gets the same friendly message
        st.error("Cannot reach the API. Check API_BASE_URL and that the server is running.")
        st.stop()
    try:
        {"Research": page_research, "History": page_history, "Documents": page_documents, "Metrics": page_metrics}[page](c)
    except ApiError as e:
        fail(e)


main()
