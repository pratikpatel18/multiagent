import json
from pathlib import Path

from core.embed_service import cosine
from tools.citation_checker import MIN_COSINE

PAIRS = json.loads((Path(__file__).resolve().parents[2] / "eval" / "calibration_pairs.json").read_text("utf-8"))


def test_cutoff_keeps_most_supported_and_rejects_all_off_topic():
    cos = [(p, cosine(p["statement"], p["chunk"])) for p in PAIRS]
    pos = [c for p, c in cos if p["supports"]]
    assert len(PAIRS) >= 30
    assert sum(c >= MIN_COSINE for c in pos) / len(pos) >= 0.85  # recorded: 14/16
    assert all(c < MIN_COSINE for p, c in cos if p["kind"] == "easy_neg")
