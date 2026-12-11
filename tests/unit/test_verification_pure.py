from dataclasses import dataclass

import numpy as np
import pytest

from agents.verification_rules import (
    cluster,
    components,
    confidence,
    decide_status,
    independent_count,
    is_contradiction,
    normalize_unit,
    numbers_agree,
    parse_number,
    parse_period,
    periods_comparable,
    same_position,
    same_unit,
)


@dataclass
class F:
    value: str | None = None
    unit: str | None = None
    time_period: str | None = None


def test_decide_status():
    assert decide_status(0, False, 0, 2) == "unsupported"
    assert decide_status(3, True, 0, 2) == "unsupported"  # nothing supports it at all
    assert decide_status(2, True, 2, 2) == "conflicting"
    assert decide_status(2, False, 2, 2) == "verified"
    assert decide_status(1, False, 1, 2) == "low_confidence"
    assert decide_status(1, False, 1, 1) == "verified"


@pytest.mark.parametrize("a,b,expected", [
    ("15.0%", "15%", True), ("15%", "10%", False), ("20", "20.4", True), ("20", "20.5", False),
    ("$1,200", "1200", True), ("1.2M", "1,200,000", True), ("2 million", "2.1 million", False),
    ("0", "0", True), ("text", "15", False), (None, "15", False),
])
def test_numbers_agree(a, b, expected):
    assert numbers_agree(a, b) is expected


def test_parse_number_edges():
    assert parse_number("3 tiers") == 3 and parse_number("$20 per seat") == 20
    assert parse_number("10-15%") is None and parse_number("n/a") is None
    assert parse_number("-5%") == -5


def test_units():
    assert normalize_unit("15%", None) == "percent" == normalize_unit("15", "percent")
    assert normalize_unit("$20", None) == "usd" == normalize_unit("20", "USD")
    assert normalize_unit("20", None) is None


def test_periods():
    assert parse_period("Q1 2026") == (2026 * 12, 2026 * 12 + 2)
    assert parse_period("2024-2026") == (2024 * 12, 2026 * 12 + 11)
    assert parse_period("recently") is None
    assert periods_comparable("2025", "Q3 2025") and not periods_comparable("2025", "2026")
    assert periods_comparable(None, "2026") and periods_comparable("last year", "2026")


def test_is_contradiction():
    assert not is_contradiction(F("15%", None, "2025"), F("10%", None, "2026"), "supports")
    assert is_contradiction(F("15%", None, "2025"), F("10%", None, "2025"), "neutral")
    assert is_contradiction(F("15%", None, None), F("10%", None, "2026"), "neutral")  # missing
    assert not is_contradiction(F("20", "usd", "2025"), F("20", "eur", "2025"), "contradicts")
    assert not is_contradiction(F("$20", None, "2025"), F("18", "EUR", "2025"), "neutral")
    assert not is_contradiction(F("15%", None, "2025"), F("15.1%", None, "2025"), "contradicts")
    assert is_contradiction(F("Acme is private", None, None), F("Acme is public", None, None), "contradicts")
    assert not is_contradiction(F("a", None, None), F("b", None, None), "neutral")


def test_confidence_bounds_cap_and_monotonic():
    vals = [confidence(s, n, r, m) for s in ("verified", "low_confidence", "conflicting", "unsupported")
            for n in range(6) for r in (0, 0.5, 1) for m in (0, 0.5, 1)]
    assert all(0 <= v <= 1 for v in vals)
    assert confidence("conflicting", 3, 1, 1) == 0.40
    assert confidence("verified", 1, 0.6, 0.8) < confidence("verified", 2, 0.6, 0.8) \
        < confidence("verified", 3, 0.6, 0.8)
    assert confidence("unsupported", 0, 0, 0) == 0


def ch(ref, group, dup=None):
    return {"chunk_ref": ref, "publisher_group": group, "duplicate_of": dup}


def test_independence():
    a, b, c = ch("S1-C1", "a.com"), ch("S2-C1", "a.com"), ch("S3-C1", "b.com")
    by = {x["chunk_ref"]: x for x in (a, b, c)}
    assert independent_count([a, b], by) == 1  # same domain counts once
    assert independent_count([a, c], by) == 2
    wire1, wire2 = ch("S4-C1", "wire"), ch("S5-C1", "wire")  # syndicated: same publisher group
    assert independent_count([wire1, wire2], {**by, "S4-C1": wire1, "S5-C1": wire2}) == 1
    internal = [ch("S6-C1", "internal"), ch("S7-C1", "internal")]  # two internal docs: one source
    assert independent_count(internal, {x["chunk_ref"]: x for x in internal}) == 1
    copy = ch("S8-C1", "blog.net", dup="S3-C1")  # near-duplicate collapses onto the original
    assert independent_count([c, copy], {**by, "S8-C1": copy}) == 1
    loop1, loop2 = ch("X-C1", "g1", "X-C2"), ch("X-C2", "g2", "X-C1")  # cyclic marks must not hang
    assert independent_count([loop1], {"X-C1": loop1, "X-C2": loop2}) == 1


def test_cluster_and_merge_and_components():
    sim = np.array([[1, .9, .2], [.9, 1, .2], [.2, .2, 1]])
    assert cluster(["Acme", "acme ", "Acme"], [None, None, None], sim) == [[0, 1], [2]]
    assert cluster(["Acme", "Globex", "x"], [None] * 3, sim) == [[0], [1], [2]]  # subject differs
    assert cluster(["Acme", "Acme", "x"], ["2025", "2026", None], sim) == [[0], [1], [2]]
    assert same_position(F("15%", None, "2025"), F("15.0%", None, None))
    assert not same_position(F("15%", None, "2025"), F("15%", None, "2026"))
    assert not same_position(F("15%"), F("10%")) and not same_position(F("private"), F("15%"))
    assert same_position(F("Private"), F("private ")) and same_position(F(None), F(None))
    adj = {(0, 1), (1, 0)}
    assert components(3, lambda i, j: (i, j) in adj) == [[0, 1], [2]]


def test_live_unit_phrasings_compare_as_the_same_measure():
    # real Gemini output for one Notion price: free-text units that differ only in wording
    assert normalize_unit("$15/user/mo", "USD per user per month") == "usd"
    assert normalize_unit("$20", "USD per member per month") == "usd"
    assert normalize_unit("$10", "per month") == "usd"  # symbol in the value, unit is only a qualifier
    assert normalize_unit("20", "dollars/seat") == "usd"
    assert normalize_unit("7", "seats") == "seats" and normalize_unit("7", "per month") is None
    a = F("$15/user/mo", "USD per user per month")
    b = F("$20", "USD per member per month")
    assert same_unit(a, b) and is_contradiction(a, b, "neutral")  # type: ignore[arg-type]
    assert not same_unit(F("$10", "USD per month"), F("$120", "USD per year"))  # billing period differs
    assert not is_contradiction(F("$10", "usd"), F("$10.1", "USD per user per month"), "neutral")
