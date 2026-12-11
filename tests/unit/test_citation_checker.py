from schemas.report_schema import Report
from tools.citation_checker import check_citations

CH = {"S1-C1": "Acme raised the price of its pro plan by 15% in 2025 to $20 per seat.",
      "S2-C1": "The cafeteria menu includes soup."}
cos = lambda a, b: 0.9 if "price" in b else 0.1


def rep(statements, table=None):
    return Report.model_validate({
        "title": "t", "query": "q query", "report_type": "competitor_brief",
        "executive_summary": {"key": "exec", "title": "S", "statements": statements, "table": table},
        "sections": [{"key": "f", "title": "F", "statements": []}], "confidence_notes": {},
        "sources": [{"source_ref": "S1", "title": "x", "domain": "a.com", "origin": "web",
                     "retrieved_at": "2026-01-01"}], "generated_at": "2026-01-01"})


def st(text, cites):
    return {"text": text, "citations": cites, "confidence_label": "verified"}


def run(statements, table=None):
    return check_citations(rep(statements, table), CH, cos)


def test_valid_passes():
    r = run([st("Acme raised pro plan prices by 15%.", ["S1-C1"]),
             st("Acme changed its subscription price recently.", ["S1-C1"])])
    assert r["ok"], r


def test_unknown_and_malformed_ids():
    r = run([st("Acme raised pro plan prices by 15%.", ["S9-C9"]),
             st("Acme raised pro plan prices by 15%.", ["S1C1"])])
    assert r["missing_ids"] == ["S9-C9", "S1C1"] and not r["ok"]


def test_uncited_statement():
    assert run([st("Acme raised pro plan prices.", [])])["uncited"]


def test_numeric_cells():
    t = {"columns": ["a", "b"], "rows": [[{"text": "Plan"}, {"text": "$99", "citations": ["S1-C1"]}],
                                          [{"text": "Pro"}, {"text": "$20"}]]}
    r = run([st("Acme raised pro plan prices.", ["S1-C1"])], t)
    assert r["numeric_mismatch"] == [{"section_key": "exec", "statement_idx": 2}]
    assert r["uncited"] == [{"section_key": "exec", "statement_idx": 4}]  # "Plan" label cell ignored


def test_numeric_tolerance_and_mismatch():
    assert run([st("The price rose 15.2% in 2025.", ["S1-C1"])])["ok"]
    assert run([st("The price rose 40% in 2025.", ["S1-C1"])])["numeric_mismatch"]


def test_weak_support():
    assert run([st("Acme added a new free tier for students.", ["S2-C1"])])["weak_support"]
