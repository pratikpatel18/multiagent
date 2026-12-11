"""Phase 7: sweep the HG6 cosine cutoff over the labelled pairs in eval/calibration_pairs.json."""
import json
from pathlib import Path

from core.embed_service import cosine
from tools.citation_checker import MIN_COSINE

pairs = json.loads((Path(__file__).resolve().parent.parent / "eval" / "calibration_pairs.json").read_text("utf-8"))
for p in pairs:
    p["cos"] = cosine(p["statement"], p["chunk"])
by = {k: sorted(round(p["cos"], 2) for p in pairs if p["kind"] == k) for k in ("pos", "hard_neg", "easy_neg")}
print(f"n={len(pairs)} (current cutoff {MIN_COSINE})")
for k, v in by.items():
    print(f"  {k:9s} n={len(v):2d} min={v[0]:.2f} median={v[len(v) // 2]:.2f} max={v[-1]:.2f}")
print("\ncutoff | kept supported | rejected easy_neg | rejected hard_neg | accuracy")
pos = [p for p in pairs if p["supports"]]
easy = [p for p in pairs if p["kind"] == "easy_neg"]
hard = [p for p in pairs if p["kind"] == "hard_neg"]
for t in [x / 100 for x in range(15, 61, 5)]:
    tp, e, h = (sum(p["cos"] >= t for p in pos), sum(p["cos"] < t for p in easy),
                sum(p["cos"] < t for p in hard))
    print(f"{t:6.2f} | {tp:2d}/{len(pos)}          | {e:2d}/{len(easy)}               "
          f"| {h:2d}/{len(hard)}              | {(tp + e + h) / len(pairs):.2f}")
