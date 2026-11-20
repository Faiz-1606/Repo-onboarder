"""Which dev findings replicate on holdout, and how much of any gap is type mix?

The holdout split is small (12 answerable) and its type mix differs from dev,
so a raw dev-vs-holdout comparison conflates "the finding did not hold up" with
"holdout asked proportionally more of the hard question type". This computes a
mix-adjusted expectation: each config's dev per-type MRR re-weighted by the
holdout type counts. The gap that remains after that is what dev failed to
predict.

  python eval/replication_check.py
"""

from __future__ import annotations

# Running this as a script puts eval/ on sys.path, not the project root.
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import json
from pathlib import Path

EVAL_ROOT = Path(__file__).resolve().parent
SUMMARY = EVAL_ROOT / "results" / "summary.json"

ANSWERABLE_TYPES = ("commit", "identifier", "nl")


def main() -> int:
    s = json.loads(SUMMARY.read_text(encoding="utf-8"))
    configs = [c for c in ("tfidf", "dense", "hybrid") if c in s["configs"]]

    # Holdout type counts, taken from any config's holdout by_type block.
    anchor = s["configs"][configs[0]]["holdout"]["by_type"]
    holdout_n = {t: anchor[t]["n"] for t in ANSWERABLE_TYPES if t in anchor}
    total = sum(holdout_n.values())

    print(f"holdout answerable type mix: {holdout_n}  (total {total})")
    dev_anchor = s["configs"][configs[0]]["dev"]["by_type"]
    print(f"dev     answerable type mix: "
          f"{ {t: dev_anchor[t]['n'] for t in ANSWERABLE_TYPES if t in dev_anchor} }")
    print()

    print("mix-adjusted: dev per-type MRR re-weighted by the holdout type counts")
    print(f"{'config':8} {'dev MRR':>8} {'expected':>9} {'actual':>8} {'gap':>7}")
    for name in configs:
        dev_by_type = s["configs"][name]["dev"]["by_type"]
        expected = sum(
            dev_by_type[t]["mrr"] * n for t, n in holdout_n.items()
        ) / total
        dev_mrr = s["configs"][name]["dev"]["overall"]["mrr"]
        actual = s["configs"][name]["holdout"]["overall"]["mrr"]
        print(f"{name:8} {dev_mrr:8.3f} {expected:9.3f} {actual:8.3f} {actual - expected:+7.3f}")

    print()
    print("per-type MRR, dev -> holdout")
    print(f"{'config':8} " + " ".join(f"{t:>22}" for t in ANSWERABLE_TYPES))
    for name in configs:
        dev_by_type = s["configs"][name]["dev"]["by_type"]
        hold_by_type = s["configs"][name]["holdout"]["by_type"]
        cells = []
        for t in ANSWERABLE_TYPES:
            d = dev_by_type.get(t, {}).get("mrr")
            h = hold_by_type.get(t, {}).get("mrr")
            cells.append(f"{d:.2f} -> {h:.2f} (n={hold_by_type.get(t, {}).get('n', 0)})")
        print(f"{name:8} " + " ".join(f"{c:>22}" for c in cells))

    print()
    print("findings that replicate exactly")
    for name in configs + [c for c in s["configs"] if c not in configs]:
        pass
    exp_pairs = [k for k in s["paired"] if "expansion-on vs" in k and "expansion-off" in k]
    for key in sorted(exp_pairs):
        counts = s["paired"][key]
        print(f"  expansion on vs off {key[key.index('['):]:11} "
              f"wins={counts['wins']} losses={counts['losses']} ties={counts['ties']}")
    for name in configs:
        a = s["configs"][name]["abstention"]
        print(f"  {name:8} router/floor: dev unanswerable top1 min "
              f"{a['dev_top1_unanswerable']['min']:.3f}, holdout min "
              f"{a['holdout_top1_unanswerable']['min']:.3f}")
    return 0


if __name__ == "__main__":
    _sys.exit(main())
