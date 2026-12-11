import pytest

from agents.hard_gates import hard_gates, overall, structure_errors
from schemas.report_schema import Report
from tools.citation_checker import check_citations

CH = {"S1-C1": "Acme raised the Pro plan price by 15% in 2025.", "S2-C1": "Acme introduced a Team tier in 2025.",
      "S3-C1": "Acme raised the Pro plan price by 10% in 2025."}


def st(text, cites, ref=None, label="verified"):
    return {"text": text, "citations": cites, "claim_ref": ref, "confidence_label": label}


def rep(**kw):
    d = {"title": "T", "query": "q", "report_type": "competitor_brief",
         "executive_summary": {"key": "executive_summary", "title": "S",
                               "statements": [st("Acme introduced a Team tier in 2025.", ["S2-C1"], "C1")]},
         "sections": [{"key": "overview", "title": "O", "statements": [st("Acme introduced a Team tier in 2025.", ["S2-C1"], "C1")]},
                      {"key": "findings", "title": "F", "statements": [st("Acme raised the Pro plan price by 15% in 2025.", ["S1-C1"], "C2")]}],
         "confidence_notes": {}, "sources": [{"source_ref": "S1", "title": "t", "domain": "a.com", "origin": "web", "retrieved_at": "x"}],
         "generated_at": "x", "revision": 1}
    d.update(kw)
    return Report.model_validate(d)


CLAIMS = [{"claim_ref": "C1", "status": "verified", "text": "Acme introduced a Team tier in 2025."},
          {"claim_ref": "C2", "status": "verified", "text": "Acme raised the Pro plan price by 15% in 2025."}]


def gates(r, claims=CLAIMS):
    return hard_gates(r, check_citations(r, CH, lambda a, b: 0.9), claims)


def sections(**over):
    s = rep().model_dump()["sections"]
    s[1]["statements"][0].update(over)
    return s


def test_clean_report_passes_all_gates():
    assert gates(rep()) == []


def test_hg1_uncited_sentence_only():
    assert gates(rep(sections=sections(citations=[]))) == ["HG1"]


def test_hg2_unknown_id_only():
    assert gates(rep(sections=sections(citations=["S99-C1"]))) == ["HG2"]


def test_hg3_hidden_conflict_and_clears_when_shown():
    claims = CLAIMS + [{"claim_ref": "C3", "status": "conflicting", "text": "x"},
                       {"claim_ref": "C4", "status": "conflicting", "text": "y"}]
    assert gates(rep(), claims) == ["HG3"]
    notes = {"conflicts": [{"topic": "price", "positions": [st("Acme raised the Pro plan price by 15% in 2025.", ["S1-C1"], "C3", "conflicting"),
                                                           st("Acme raised the Pro plan price by 10% in 2025.", ["S3-C1"], "C4", "conflicting")]}]}
    assert gates(rep(confidence_notes=notes), claims) == []


def test_hg4_missing_section_and_long_summary():
    r = rep(sections=rep().model_dump()["sections"][:1])
    assert gates(r) == ["HG4"] and "findings" in structure_errors(r)[0]
    long = rep(executive_summary={"key": "executive_summary", "title": "S",
                                  "statements": [st(" ".join(["w"] * 151), ["S2-C1"], "C1")]})
    assert "HG4" in gates(long) and "151 words" in structure_errors(long)[0]


def test_hg5_unsupported_leak_by_text_and_by_ref():
    leak = CLAIMS + [{"claim_ref": "C9", "status": "unsupported", "text": "Acme introduced a Team tier in 2025."}]
    assert gates(rep(), leak) == ["HG5"]
    ref = CLAIMS + [{"claim_ref": "C2", "status": "unsupported", "text": "zzz"}]
    assert "HG5" in gates(rep(), ref[:1] + ref[2:])


def test_hg6_citation_exists_but_does_not_support():
    assert gates(rep(sections=sections(text="Acme raised the Pro plan price by 40% in 2025."))) == ["HG6"]
    r = rep(sections=sections(text="Acme opened a new office in Paris last spring.", citations=["S2-C1"]))
    assert hard_gates(r, check_citations(r, CH, lambda a, b: 0.1), CLAIMS) == ["HG6"]


def test_overall_is_weighted_sum():
    s = {"factual_grounding": 0.8, "completeness": 0.6, "source_coverage": 0.5,
         "confidence_calibration": 1, "clarity": 0.9}
    assert overall(s) == pytest.approx(0.8 * 0.35 + 0.6 * 0.25 + 0.5 * 0.20 + 0.10 + 0.9 * 0.10)
    assert overall({k: 1 for k in s}) == 1.0
