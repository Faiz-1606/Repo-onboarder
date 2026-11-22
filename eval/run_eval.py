"""Score retrieval configs against eval/gold.jsonl. No LLM is ever called.

  python eval/run_eval.py                     # every config, dev split
  python eval/run_eval.py --config tfidf      # one config
  python eval/run_eval.py --split all         # dev and holdout
  python eval/run_eval.py --repos requests    # one repo, for a fast check

Writes eval/results/<config>.jsonl (one line per question) and
eval/results/summary.json.

## Decisions that affect every number here, stated up front

**Hit.** A code result hits if it is the same file as a gold span and their
line ranges overlap. A commit result hits if its hash is in gold_commits.

**Which ranking is scored.** A question's gold lives in exactly one
collection, and the rank used is the position within *that* collection's
results. A code question is scored against the code ranking, a commit
question against the commit ranking. If the router never searched the
collection the gold lives in, the question is simply a miss.

The alternative - scoring the merged list the app returns - would conflate
retrieval quality with presentation order, because `format_context_for_llm`
emits all code before any commits. A commit question that the router sends to
"both" would then be unscoreable no matter how well the commit search did.
Router accuracy is reported separately, so routing failures are still counted;
they are just not smeared across the ranking metrics.

**k.** Configs A-C retrieve k=10, so hit@10 is well defined on the ranked
list. Call-graph expansion appends after the ranked hits, so at k=10 it lands
at rank 11+ and cannot move hit@1/5/10 at all. Config D therefore runs at
k=5, which is production's DEFAULT_TOP_K, where the appended expansions do
fall inside the top-10 window. Both k values are reported.

**The relevance floor is off for every config here.** Ranking metrics need the
unfiltered ranking; the floor is an *abstention* mechanism and is evaluated as
one, in the threshold section. `eval/parity_check.py` separately shows the
default config reproduces production with the floor on.
"""

from __future__ import annotations

# Running this as a script puts eval/ on sys.path, not the project root.
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import argparse
import json
import statistics
import time
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path

from backend.config import CODE_COLLECTION, COMMIT_COLLECTION
from backend.retrieve import classify_query
from eval.corpus import load_corpus, pinned_commits
from eval.retrieval import (
    DENSE,
    HYBRID,
    TFIDF,
    RepoIndex,
    RetrievalConfig,
    retrieve,
)

EVAL_ROOT = Path(__file__).resolve().parent
RESULTS_DIR = EVAL_ROOT / "results"

# A-C compare vectors at k=10. D compares expansion at production's k=5.
RANKING_K = 10
PRODUCTION_K = 5

CONFIGS: dict[str, RetrievalConfig] = {
    "tfidf": RetrievalConfig(name="tfidf", vectors=TFIDF, expansion=True, score_floor=None),
    "dense": RetrievalConfig(name="dense", vectors=DENSE, expansion=True, score_floor=None),
    "hybrid": RetrievalConfig(name="hybrid", vectors=HYBRID, expansion=True, score_floor=None),
    # Config D: filled in after A-C, as "<winner>-expansion-on/off" at k=5.
}

EXPANSION_CONFIGS: dict[str, tuple[RetrievalConfig, int]] = {}


def load_gold() -> list[dict]:
    path = EVAL_ROOT / "gold.jsonl"
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def gold_collection(row: dict) -> str:
    """The collection a question's gold evidence lives in."""
    return COMMIT_COLLECTION if row["gold_commits"] else CODE_COLLECTION


def is_hit(row: dict, result) -> bool:
    """Same file with overlapping lines, or a matching commit hash."""
    if result.collection == COMMIT_COLLECTION:
        return result.commit_hash in set(row["gold_commits"])

    for span in row["gold"]:
        if result.file != span["file"]:
            continue
        # Overlap, not containment: a chunk that covers part of the gold span
        # still points the reader at the right place.
        if result.start_line <= span["end"] and span["start"] <= result.end_line:
            return True
    return False


def first_hit_rank(row: dict, results: list) -> int | None:
    """1-based rank of the first hit within the gold's own collection."""
    wanted = gold_collection(row)
    rank = 0
    for result in results:
        if result.collection != wanted:
            continue
        rank += 1
        if is_hit(row, result):
            return rank
    return None


def top1_score(results: list) -> float | None:
    """Highest score among returned results, for the abstention analysis."""
    return max((r.score for r in results), default=None)


def evaluate_config(
    label: str,
    config: RetrievalConfig,
    k: int,
    gold: list[dict],
    indexes: dict[str, RepoIndex],
) -> list[dict]:
    """Run every question through one config. Returns per-question records."""
    records = []
    for row in gold:
        index = indexes[row["repo"]]

        started = time.perf_counter()
        results = retrieve(row["question"], k=k, config=config, index=index)
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        rank = first_hit_rank(row, results)
        predicted = classify_query(row["question"])

        records.append({
            "id": row["id"],
            "repo": row["repo"],
            "type": row["type"],
            "split": row["split"],
            "question": row["question"],
            "config": label,
            "k": k,
            "gold_route": row["route"],
            "predicted_route": predicted,
            "route_correct": predicted == row["route"],
            "first_hit_rank": rank,
            "reciprocal_rank": (1.0 / rank) if rank else 0.0,
            "hit_at_1": bool(rank and rank <= 1),
            "hit_at_5": bool(rank and rank <= 5),
            "hit_at_10": bool(rank and rank <= 10),
            "top1_score": top1_score(results),
            "n_results": len(results),
            "n_expansion_results": sum(1 for r in results if r.via_expansion),
            "latency_ms": round(elapsed_ms, 2),
            "results": [asdict(r) for r in results[:10]],
        })
    return records


def ranking_metrics(records: list[dict]) -> dict:
    """hit@1/5/10 and MRR over answerable questions only.

    Unanswerable questions are excluded: their correct outcome is returning
    nothing, which the abstention section scores. Including them would let a
    config look better simply by retrieving less.
    """
    answerable = [r for r in records if r["type"] != "unanswerable"]
    if not answerable:
        return {"n": 0}
    n = len(answerable)
    return {
        "n": n,
        "hit_at_1": round(sum(r["hit_at_1"] for r in answerable) / n, 4),
        "hit_at_5": round(sum(r["hit_at_5"] for r in answerable) / n, 4),
        "hit_at_10": round(sum(r["hit_at_10"] for r in answerable) / n, 4),
        "mrr": round(sum(r["reciprocal_rank"] for r in answerable) / n, 4),
    }


def abstention_analysis(dev: list[dict], holdout: list[dict]) -> dict:
    """Pick the abstain threshold on dev by F1, then apply it to holdout.

    Positive class is "abstain", i.e. predicting the repository cannot answer.
      precision = of the questions we abstained on, how many truly had no answer
      recall    = of the questions that truly had no answer, how many we caught
    """

    def split_scores(records):
        answerable, unanswerable = [], []
        for record in records:
            score = record["top1_score"]
            # No results at all is an abstention with no score to threshold;
            # treat it as the strongest possible abstain signal.
            value = -1.0 if score is None else score
            (unanswerable if record["type"] == "unanswerable" else answerable).append(value)
        return answerable, unanswerable

    def prf(records, threshold):
        abstained_correct = abstained_total = unanswerable_total = 0
        for record in records:
            score = record["top1_score"]
            value = -1.0 if score is None else score
            truly_unanswerable = record["type"] == "unanswerable"
            abstained = value < threshold
            unanswerable_total += truly_unanswerable
            abstained_total += abstained
            abstained_correct += abstained and truly_unanswerable
        precision = abstained_correct / abstained_total if abstained_total else 0.0
        recall = abstained_correct / unanswerable_total if unanswerable_total else 0.0
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
        return {
            "threshold": round(threshold, 4),
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "n_abstained": abstained_total,
            "n_unanswerable": unanswerable_total,
        }

    dev_answerable, dev_unanswerable = split_scores(dev)

    # Candidate thresholds: every observed dev score, plus midpoints.
    observed = sorted({v for v in dev_answerable + dev_unanswerable})
    candidates = list(observed)
    candidates += [
        (a + b) / 2 for a, b in zip(observed, observed[1:])
    ]
    candidates = sorted(set(candidates))

    best = max((prf(dev, t) for t in candidates), key=lambda m: (m["f1"], m["recall"]))

    def describe(values):
        if not values:
            return {}
        return {
            "n": len(values),
            "min": round(min(values), 4),
            "median": round(statistics.median(values), 4),
            "max": round(max(values), 4),
        }

    holdout_answerable, holdout_unanswerable = split_scores(holdout)
    return {
        "dev_top1_answerable": describe(dev_answerable),
        "dev_top1_unanswerable": describe(dev_unanswerable),
        "holdout_top1_answerable": describe(holdout_answerable),
        "holdout_top1_unanswerable": describe(holdout_unanswerable),
        "chosen_on_dev": best,
        "applied_to_holdout": prf(holdout, best["threshold"]) if holdout else None,
    }


def paired_counts(a: list[dict], b: list[dict]) -> dict:
    """Per-question win/loss between two configs, by reciprocal rank."""
    by_id_b = {r["id"]: r for r in b}
    wins = losses = ties = 0
    for record in a:
        other = by_id_b.get(record["id"])
        if other is None or record["type"] == "unanswerable":
            continue
        if record["reciprocal_rank"] > other["reciprocal_rank"]:
            wins += 1
        elif record["reciprocal_rank"] < other["reciprocal_rank"]:
            losses += 1
        else:
            ties += 1
    return {"wins": wins, "losses": losses, "ties": ties}


def grouped(records: list[dict], key: str) -> dict:
    out = {}
    for value in sorted({r[key] for r in records}):
        out[value] = ranking_metrics([r for r in records if r[key] == value])
    return out


def latency_stats(records: list[dict]) -> dict:
    values = sorted(r["latency_ms"] for r in records)
    if not values:
        return {}
    return {
        "n": len(values),
        "p50_ms": round(statistics.median(values), 2),
        "p95_ms": round(values[min(len(values) - 1, int(0.95 * len(values)))], 2),
        "mean_ms": round(statistics.fmean(values), 2),
    }


def router_accuracy(records: list[dict]) -> dict:
    total = len(records)
    correct = sum(r["route_correct"] for r in records)
    confusion = Counter((r["gold_route"], r["predicted_route"]) for r in records)
    return {
        "n": total,
        "accuracy": round(correct / total, 4) if total else 0.0,
        "confusion": {f"{g}->{p}": n for (g, p), n in sorted(confusion.items())},
    }


def summarise(label: str, records: list[dict]) -> dict:
    dev = [r for r in records if r["split"] == "dev"]
    holdout = [r for r in records if r["split"] == "holdout"]
    out = {"config": label, "k": records[0]["k"] if records else None}
    for split_name, subset in (("dev", dev), ("holdout", holdout)):
        if not subset:
            continue
        out[split_name] = {
            "overall": ranking_metrics(subset),
            "by_type": grouped(subset, "type"),
            "by_repo": grouped(subset, "repo"),
            "router": router_accuracy(subset),
            "latency": latency_stats(subset),
        }
    out["abstention"] = abstention_analysis(dev, holdout)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="all",
                        help="tfidf | dense | hybrid | expansion | all")
    parser.add_argument("--split", default="dev", choices=["dev", "holdout", "all"])
    parser.add_argument("--repos", default="all", help="comma-separated, or all")
    args = parser.parse_args()

    gold = load_gold()
    if args.split != "all":
        gold = [r for r in gold if r["split"] == args.split]
    if args.repos != "all":
        wanted = {r.strip() for r in args.repos.split(",")}
        gold = [r for r in gold if r["repo"] in wanted]
    if not gold:
        print("no questions selected")
        return 2

    repos = sorted({r["repo"] for r in gold})
    commits = pinned_commits()

    wanted_configs = (
        ["tfidf", "dense", "hybrid", "expansion"]
        if args.config == "all"
        else [args.config]
    )
    # Every vector type any selected config needs, so each index is built once.
    vector_types: set[str] = set()
    for name in wanted_configs:
        if name == "expansion":
            vector_types |= {TFIDF, DENSE}  # winner is not known until A-C run
        else:
            vector_types |= set(CONFIGS[name].stores_needed())

    print(f"repos   : {', '.join(repos)}")
    print(f"configs : {', '.join(wanted_configs)}")
    print(f"split   : {args.split}  ({len(gold)} questions)")
    print(f"vectors : {', '.join(sorted(vector_types))}")
    print()

    indexes: dict[str, RepoIndex] = {}
    corpus_stats = {}
    for repo in repos:
        corpus = load_corpus(repo, commits[repo])
        print(f"indexing {repo}@{corpus.commit[:12]} "
              f"({corpus.code_chunk_count} code, {corpus.commit_chunk_count} commits) ...",
              flush=True)
        index = RepoIndex(corpus, tuple(sorted(vector_types)))
        indexes[repo] = index
        corpus_stats[repo] = {
            "commit": corpus.commit,
            "code_chunks": corpus.code_chunk_count,
            "commit_chunks": corpus.commit_chunk_count,
            "files_seen": corpus.files_seen,
            "index_seconds": {k: round(v, 1) for k, v in index.index_seconds.items()},
        }
        for vectors, seconds in index.index_seconds.items():
            print(f"    {vectors:6} {seconds:7.1f}s", flush=True)
    print()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    all_records: dict[str, list[dict]] = {}
    summaries: dict[str, dict] = {}

    for name in [c for c in wanted_configs if c != "expansion"]:
        config = CONFIGS[name]
        print(f"running {name} at k={RANKING_K} ...", flush=True)
        records = evaluate_config(name, config, RANKING_K, gold, indexes)
        all_records[name] = records
        summaries[name] = summarise(name, records)
        (RESULTS_DIR / f"{name}.jsonl").write_text(
            "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
        )
        metrics = summaries[name].get("dev", summaries[name].get("holdout"))["overall"]
        print(f"    hit@1={metrics['hit_at_1']}  hit@5={metrics['hit_at_5']}  "
              f"hit@10={metrics['hit_at_10']}  mrr={metrics['mrr']}", flush=True)

    # Config D: the best of A-C by dev MRR (falling back to whichever split
    # was run), with expansion off vs on, at production's k.
    if "expansion" in wanted_configs:
        ranked = sorted(
            ((name, summaries[name].get("dev", summaries[name].get("holdout"))["overall"]["mrr"])
             for name in summaries),
            key=lambda kv: -kv[1],
        )
        winner = ranked[0][0]
        print(f"\nbest of A-C by MRR: {winner} ({ranked[0][1]}) "
              f"- running expansion on/off at k={PRODUCTION_K}", flush=True)

        for toggle in (True, False):
            label = f"{winner}-expansion-{'on' if toggle else 'off'}"
            base = CONFIGS[winner]
            config = RetrievalConfig(
                name=label, vectors=base.vectors, expansion=toggle,
                score_floor=None, rrf_k=base.rrf_k, fusion_depth=base.fusion_depth,
            )
            records = evaluate_config(label, config, PRODUCTION_K, gold, indexes)
            all_records[label] = records
            summaries[label] = summarise(label, records)
            (RESULTS_DIR / f"{label}.jsonl").write_text(
                "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
            )
            metrics = summaries[label].get("dev", summaries[label].get("holdout"))["overall"]
            expansions = sum(r["n_expansion_results"] for r in records)
            print(f"    {label:26} hit@1={metrics['hit_at_1']} hit@5={metrics['hit_at_5']} "
                  f"hit@10={metrics['hit_at_10']} mrr={metrics['mrr']} "
                  f"(expansion results: {expansions})", flush=True)

    pairs = {}
    names = list(all_records)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            for split_name in ("dev", "holdout"):
                subset_a = [r for r in all_records[a] if r["split"] == split_name]
                subset_b = [r for r in all_records[b] if r["split"] == split_name]
                if subset_a and subset_b:
                    pairs[f"{a} vs {b} [{split_name}]"] = paired_counts(subset_a, subset_b)

    summary = {
        "generated_for_split": args.split,
        "ranking_k": RANKING_K,
        "production_k": PRODUCTION_K,
        "question_counts": {
            "total": len(gold),
            "by_type": dict(Counter(r["type"] for r in gold)),
            "by_repo": dict(Counter(r["repo"] for r in gold)),
            "by_split": dict(Counter(r["split"] for r in gold)),
        },
        "corpus": corpus_stats,
        "configs": summaries,
        "paired": pairs,
    }
    (RESULTS_DIR / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )

    for index in indexes.values():
        index.close()

    print(f"\nwrote {RESULTS_DIR / 'summary.json'} and "
          f"{len(all_records)} per-question result files")
    return 0


if __name__ == "__main__":
    _sys.exit(main())
