"""Pull the misses for each config and propose a category for each.

The categories are the ones the report uses:

  wrong-route      the router never searched the collection the gold lives in
  vocabulary       nothing was retrieved at all, or the gold symbol is absent
                   from the index vocabulary, so the query could not match
  chunk-boundary   something from the right file came back, but not the chunk
                   holding the answer - the answer was split across chunks
  ranked-too-low   the gold chunk was retrieved, just below the cutoff
  label-error      candidate: the gold may be wrong (reviewed by hand)
  other            none of the above

These are *proposals* from evidence in the result record. Every one quoted in
REPORT.md was read and confirmed by hand; the tool exists so the sample is not
cherry-picked.

  python eval/failure_analysis.py [--split dev] [--limit 10]
"""

from __future__ import annotations

# Running this as a script puts eval/ on sys.path, not the project root.
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import argparse
import json
from collections import Counter
from pathlib import Path

from backend.config import CODE_COLLECTION, COMMIT_COLLECTION

EVAL_ROOT = Path(__file__).resolve().parent
RESULTS_DIR = EVAL_ROOT / "results"


def load_gold() -> dict[str, dict]:
    path = EVAL_ROOT / "gold.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return {row["id"]: row for row in rows}


def gold_collection(row: dict) -> str:
    return COMMIT_COLLECTION if row["gold_commits"] else CODE_COLLECTION


def categorise(record: dict, gold: dict) -> tuple[str, str]:
    """Propose a category and the evidence for it."""
    wanted = gold_collection(gold)
    results = record["results"]
    searched = {r["collection"] for r in results}

    # The rank the harness computed is within the gold's collection, so a
    # non-None rank here means it was found but below the cutoff.
    rank = record["first_hit_rank"]
    if rank is not None:
        return "ranked-too-low", f"gold found at rank {rank}, outside the top {record['k']}"

    # Checked BEFORE routing on purpose. An empty result set makes `searched`
    # empty too, which would otherwise be blamed on the router; but if nothing
    # came back at all the route is irrelevant - the query vector was empty, so
    # `RepoVectorStore.search` bailed at its `if not any(vector)` guard.
    if not results:
        return "vocabulary", "nothing retrieved at all (query shares no indexed term)"

    if wanted not in searched:
        if not record["route_correct"]:
            return ("wrong-route",
                    f"labelled {record['gold_route']}, router said "
                    f"{record['predicted_route']}, so {wanted.split('_')[0]} was never searched")
        return "wrong-route", f"no results from {wanted} even though the route allowed it"

    if wanted == CODE_COLLECTION:
        gold_files = {span["file"] for span in gold["gold"]}
        code = [r for r in results if r["collection"] == CODE_COLLECTION]
        hit_files = {r["file"] for r in code}
        if gold_files & hit_files:
            overlap = sorted(gold_files & hit_files)
            return ("chunk-boundary",
                    f"retrieved from the right file ({', '.join(overlap)}) but not the "
                    f"chunk holding the answer")

        # The dominant cause on this corpus, so it gets named rather than
        # disappearing into "other": tests/ and docs_src/ are indexed
        # alongside the library, and a behaviour question matches a test that
        # exercises the behaviour more closely than the code implementing it.
        non_library = [r for r in code if _is_non_library(r["file"])]
        if code and len(non_library) / len(code) >= 0.5:
            return ("test-crowding",
                    f"{len(non_library)}/{len(code)} retrieved chunks are test or "
                    f"example code; rank 1 is {code[0]['file']}")

    return "other", f"{len(results)} results, none in the gold location"


def _is_non_library(path: str) -> bool:
    """Test, example or documentation source rather than the library itself."""
    low = path.lower()
    return (
        "test" in low
        or low.startswith(("docs_src/", "examples/"))
        or "/docs_src/" in low
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", default="dev", choices=["dev", "holdout", "all"])
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()

    gold = load_gold()
    files = sorted(RESULTS_DIR.glob("*.jsonl"))
    if not files:
        print(f"no result files in {RESULTS_DIR}; run run_eval.py first")
        return 2

    for path in files:
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if args.split != "all":
            records = [r for r in records if r["split"] == args.split]

        # A miss is an answerable question whose gold never appeared in the
        # top k. Unanswerable questions are scored by the threshold instead.
        misses = [
            r for r in records
            if r["type"] != "unanswerable" and not r["hit_at_10"]
        ]
        tagged = [(r, *categorise(r, gold[r["id"]])) for r in misses]
        counts = Counter(category for _r, category, _why in tagged)

        print(f"\n{'=' * 78}")
        print(f"{path.stem}  [{args.split}]  "
              f"{len(misses)} misses of {sum(1 for r in records if r['type'] != 'unanswerable')} answerable")
        print(f"  categories: {dict(counts)}")
        print(f"{'=' * 78}")

        for record, category, why in tagged[: args.limit]:
            row = gold[record["id"]]
            print(f"\n[{category}] {record['id']} ({record['repo']}, {record['type']})")
            print(f"  Q: {record['question']}")
            target = (
                ", ".join(f"{s['file']}:{s['start']}-{s['end']}" for s in row["gold"])
                or ", ".join(h[:12] for h in row["gold_commits"])
            )
            print(f"  gold: {target}")
            print(f"  why : {why}")
            top = record["results"][:3]
            for i, result in enumerate(top, start=1):
                if result["collection"] == COMMIT_COLLECTION:
                    where = f"commit {result['commit_hash'][:12]}"
                else:
                    where = f"{result['file']}:{result['start_line']}-{result['end_line']}"
                flag = " (expansion)" if result["via_expansion"] else ""
                print(f"       {i}. {result['score']:.3f}  {where}{flag}")

    return 0


if __name__ == "__main__":
    _sys.exit(main())
