"""Pure verification rules: no LLM, no DB. Unit-tested first (AGENTS.md section 4)."""
import re
from collections.abc import Callable, Sequence
from typing import Any, Protocol


class Facts(Protocol):
    value: str | None
    unit: str | None
    time_period: str | None


# --- numbers and units ---------------------------------------------------------------------
_NUM = re.compile(r"([-+]?\d*\.?\d+)\s*(thousand|million|billion|trillion|bn|mm|k|m|b|t)?(?![a-z])")
_RANGE = re.compile(r"\d\s*(?:-|–|—|to)\s*[$€£₹]?\d")
_MULT = {"thousand": 1e3, "k": 1e3, "million": 1e6, "mm": 1e6, "m": 1e6, "billion": 1e9,
         "bn": 1e9, "b": 1e9, "trillion": 1e12, "t": 1e12}
_UNIT_ALIASES = {"%": "percent", "percent": "percent", "pct": "percent", "$": "usd",
                 "usd": "usd", "dollar": "usd", "dollars": "usd", "€": "eur", "eur": "eur",
                 "euro": "eur", "euros": "eur", "£": "gbp", "gbp": "gbp", "pound": "gbp",
                 "pounds": "gbp", "₹": "inr", "inr": "inr", "rupee": "inr", "rupees": "inr"}
_SYMBOLS = "%$€£₹"


def parse_number(v: str | None) -> float | None:
    """'15%' -> 15.0, '$1,200' -> 1200.0, '1.2M' -> 1.2e6; ranges and text -> None."""
    if v is None:
        return None
    s = v.strip().lower().replace(",", "")
    if _RANGE.search(s):
        return None  # shortcut: ranges are non-numeric, so the judge decides
    m = _NUM.search(s)
    if not m:
        return None
    return float(m.group(1)) * _MULT.get(m.group(2) or "", 1.0)


def is_numeric(v: str | None) -> bool:
    return parse_number(v) is not None


def numbers_agree(a: str | None, b: str | None, tol: float = 0.02) -> bool:
    x, y = parse_number(a), parse_number(b)
    if x is None or y is None:
        return False
    return abs(x - y) <= tol * max(abs(x), abs(y))


_UNIT_WORD = re.compile(r"[a-z]+|[%$€£₹]")
_BILLING = re.compile(r"(?:per|/|a)\s*(year|yr|annum|annual|month|mo)\b")


def normalize_unit(value: str | None, unit: str | None) -> str | None:
    """Base measure only: a currency or percent found in the unit text wins ('USD per user per
    month' -> usd), then a symbol in the value ('$20'); otherwise the unit without its 'per ...' part."""
    u = (unit or "").strip().lower()
    for w in _UNIT_WORD.findall(u):
        if w in _UNIT_ALIASES:
            return _UNIT_ALIASES[w]
    for ch in _SYMBOLS:
        if value and ch in value:
            return _UNIT_ALIASES[ch]
    base = re.split(r"\bper\b|/", u)[0].strip()
    return base or None


def billing_period(unit: str | None) -> str | None:
    m = _BILLING.search((unit or "").lower())
    return None if not m else ("year" if m[1] in ("year", "yr", "annum", "annual") else "month")


def same_unit(a: Facts, b: Facts) -> bool:
    # Missing on one side counts as different: different units are not compared.
    if normalize_unit(a.value, a.unit) != normalize_unit(b.value, b.unit):
        return False
    pa, pb = billing_period(a.unit), billing_period(b.unit)
    return pa is None or pb is None or pa == pb  # $10 per month vs $120 per year is not a conflict


# --- time periods --------------------------------------------------------------------------
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_MONTH_RE = re.compile(r"\b(" + "|".join(_MONTHS) + r")[a-z]*\b")


def parse_period(s: str | None) -> tuple[int, int] | None:
    """Period -> (first_month, last_month) as year*12+month; None if no year is found.
    shortcut: fiscal years are read as calendar years; 'Q1-Q2 2025' reads as Q1 only."""
    if not s:
        return None
    t = s.lower()
    years = [int(y) for y in re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", t)]
    if not years:
        return None
    y0, y1 = min(years), max(years)
    if y0 != y1:
        return y0 * 12, y1 * 12 + 11
    q, h, mo = re.search(r"\bq([1-4])\b", t), re.search(r"\bh([12])\b", t), _MONTH_RE.search(t)
    if q:
        a = (int(q[1]) - 1) * 3
        return y0 * 12 + a, y0 * 12 + a + 2
    if h:
        a = (int(h[1]) - 1) * 6
        return y0 * 12 + a, y0 * 12 + a + 5
    if mo:
        i = _MONTHS.index(mo[1])
        return y0 * 12 + i, y0 * 12 + i
    return y0 * 12, y0 * 12 + 11


def periods_comparable(p1: str | None, p2: str | None) -> bool:
    """True when the periods overlap or either is missing: an undated disagreement is shown."""
    a, b = parse_period(p1), parse_period(p2)
    return a is None or b is None or (a[0] <= b[1] and b[0] <= a[1])


# --- contradiction, status, confidence -----------------------------------------------------
def is_contradiction(a: Facts, b: Facts, judge_stance: str) -> bool:
    if not periods_comparable(a.time_period, b.time_period):
        return False  # 15% in 2025 vs 10% in 2026 is a change, not a conflict
    if is_numeric(a.value) and is_numeric(b.value):
        return same_unit(a, b) and not numbers_agree(a.value, b.value)
    return judge_stance == "contradicts"  # non-numeric facts: the judge decides


def decide_status(n_independent: int, has_contradiction: bool, n_supporting: int,
                  min_ind: int) -> str:
    if n_supporting == 0:
        return "unsupported"
    if has_contradiction:
        return "conflicting"
    if n_independent >= min_ind:
        return "verified"
    return "low_confidence"


def confidence(status: str, n_ind: int, mean_reliability: float, mean_similarity: float) -> float:
    base = 0.60 * min(n_ind, 3) / 3 + 0.25 * mean_reliability + 0.15 * mean_similarity
    base = max(0.0, base)
    return min(base, 0.40) if status == "conflicting" else min(base, 1.0)


# --- independence --------------------------------------------------------------------------
def independent_count(supporting: Sequence[dict[str, Any]], by_ref: dict[str, dict[str, Any]]) -> int:
    """Distinct publisher groups; a near-duplicate chunk counts as the chunk it copies."""
    groups = set()
    for ch in supporting:
        seen = set()
        while ch.get("duplicate_of") in by_ref and ch["chunk_ref"] not in seen:
            seen.add(ch["chunk_ref"])
            ch = by_ref[ch["duplicate_of"]]
        groups.add(ch["publisher_group"])
    return len(groups)


# --- clustering and merging ----------------------------------------------------------------
def cluster(subjects: Sequence[str], periods: Sequence[str | None], sim: Any,
            threshold: float = 0.80) -> list[list[int]]:
    """Union claims with the same subject (case-insensitive), cosine >= threshold and
    comparable periods. `sim[i][j]` is the cosine of claim texts."""
    n = len(subjects)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(n):
        for j in range(i + 1, n):
            if (subjects[i].strip().lower() == subjects[j].strip().lower()
                    and sim[i][j] >= threshold and periods_comparable(periods[i], periods[j])):
                parent[find(j)] = find(i)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def same_position(a: Facts, b: Facts) -> bool:
    """Do two claims state the same value for comparable periods (so they merge)?"""
    if not periods_comparable(a.time_period, b.time_period):
        return False
    if is_numeric(a.value) and is_numeric(b.value):
        return same_unit(a, b) and numbers_agree(a.value, b.value)
    if is_numeric(a.value) != is_numeric(b.value):
        return False
    return (a.value or "").strip().lower() == (b.value or "").strip().lower()


def components(n: int, edges: Callable[[int, int], bool]) -> list[list[int]]:
    """Connected components of the graph on range(n) with the given edge test."""
    seen: set[int] = set()
    out = []
    for s in range(n):
        if s in seen:
            continue
        comp, stack = [], [s]
        while stack:
            x = stack.pop()
            if x in seen:
                continue
            seen.add(x)
            comp.append(x)
            stack += [y for y in range(n) if y not in seen and edges(x, y)]
        out.append(sorted(comp))
    return out
