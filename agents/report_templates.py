"""Report-type templates: one graph, three section sets (FEATURES A14). Used by Synthesis and
by the HG4 structure check in Critique."""

# (key, title, required)
TEMPLATES: dict[str, list[tuple[str, str, bool]]] = {
    "competitor_brief": [("overview", "Overview", True),
                         ("findings", "Competitor findings", True),
                         ("pricing", "Pricing comparison", False)],
    "sales_call_prep": [("company_overview", "Company overview", True),
                        ("recent_news", "Recent news and funding", True),
                        ("pain_points", "Likely pain points", False)],
    "regulatory_summary": [("scope", "Scope and applicability", True),
                           ("obligations", "Key obligations", True),
                           ("deadlines", "Deadlines and penalties", False)],
}
SUMMARY_KEY = "executive_summary"
MAX_SUMMARY_WORDS = 150


def required_keys(report_type: str) -> list[str]:
    return [k for k, _, req in TEMPLATES[report_type] if req]


def section_help(report_type: str) -> str:
    return "\n".join(f"- key `{k}`, title \"{t}\" ({'required' if r else 'optional, only if the claims support it'})"
                     for k, t, r in TEMPLATES[report_type])
