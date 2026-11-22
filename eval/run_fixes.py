"""Measure the index-hygiene and abstention fixes against the baseline.

Scores the same questions three ways - dev, the seen holdout, and the fresh
holdout2 - across the retrieval configs below, then fits every abstention rule
on dev only and applies it unchanged to both holdouts.

  python eval/run_fixes.py                       # everything
  python eval/run_fixes.py --config exclude      # one retrieval config
  python eval/run_fixes.py --repos hono          # one repo, for a fast check
  python eval/run_fixes.py --no-rerank           # skip the expensive config

The ranking metrics, hit definition and paired counts are imported from
`run_eval.py` rather than reimplemented, so baseline and fixed numbers are
produced by identical scoring code.

## Retrieval configs

  baseline        dense, full index, expansion on - the shipped behaviour the
                  first eval measured
  exclude         dense over an index built with EXCLUDE_NON_LIBRARY_CODE on
  downrank-N      dense over the full index, multiplying non-library scores by
                  N at query time, over-fetching first so the penalty can
                  promote library code from below the cutoff
  rerank          the winning config plus a cross-encoder over the top 20

## Abstention rules, all fitted on dev

  floor-COSINE    the shipped rule: abstain when top-1 cosine < t
  margin          abstain when top-1 minus top-k < t - no extra model
  reranker        abstain when the best cross-encoder logit < t
  identifier      abstain when the question names a symbol absent from the index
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
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from backend.abstain import identifier_abstains, margin
from backend.config import CODE_COLLECTION, COMMIT_COLLECTION
from backend.retrieve import classify_query
from eval.corpus import load_corpus, pinned_commits
from eval.retrieval import DENSE, RepoIndex, RetrievalConfig, retrieve
from eval.run_eval import (
    gold_collection,
    first_hit_rank,
    grouped,
    is_hit,
    latency_stats,
    paired_counts,
    ranking_metrics,
    router_accuracy,
)

EVAL_ROOT = Path(__file__).resolve().parent
RESULTS_DIR = EVAL_ROOT / "results" / "fixes"

RANKING_K = 10
RERANK_TOP_N = 20

# Retrieval configs. (label, config, needs_excluded_index)
def build_configs(include_rerank: bool) -> list[tuple[str, RetrievalConfig, bool]]:
    configs = [
        ("baseline", RetrievalConfig(
            name="baseline", vectors=DENSE, expansion=True, score_floor=None), False),
        ("exclude", RetrievalConfig(
            name="exclude", vectors=DENSE, expansion=True, score_floor=None,
            exclude_non_library=True), True),
    ]
    # Three penalties, tuned on dev. 0.9 is a nudge, 0.6 is close to exclusion.
    for penalty in (0.9, 0.8, 0.6):
        label = f"downrank-{penalty}"
        configs.append((label, RetrievalConfig(
            name=label, vectors=DENSE, expansion=True, score_floor=None,
            non_library_penalty=penalty), False))
    if include_rerank:
        configs.append(("exclude+rerank", RetrievalConfig(
            name="exclude+rerank", vectors=DENSE, expansion=True, score_floor=None,
            exclude_non_library=True, rerank_top_n=RERANK_TOP_N), True))
    return configs


def load_gold_files() -> list[dict]:
    """Every question from both gold files, each carrying its own split."""
    rows: list[dict] = []
    for filename in ("gold.jsonl", "gold_holdout2.jsonl"):
        path = EVAL_ROOT / filename
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


def expansion_diagnostic(row: dict, results: list) -> dict:
    """Does call-graph expansion ever contribute the gold span?

    hit@k cannot answer this, because expansion appends after the ranked hits.
    This counts directly: how many expanded chunks came back, and whether any
    of them is a hit the ranked list did not already contain.
    """
    expanded = [r for r in results if r.via_expansion]
    ranked = [r for r in results if not r.via_expansion]
    ranked_keys = {r.key for r in ranked}

    hits_in_expansion = [r for r in expanded if is_hit(row, r)]
    unique_hits = [r for r in hits_in_expansion if r.key not in ranked_keys]
    ranked_already_hit = any(is_hit(row, r) for r in ranked)

    return {
        "n_expanded": len(expanded),
        "expansion_hits": len(hits_in_expansion),
        "expansion_unique_hits": len(unique_hits),
        "expansion_rescued": bool(unique_hits) and not ranked_already_hit,
    }


def abstention_features(row: dict, results: list, store) -> dict:
    """Everything the abstention rules need, computed once per question."""
    code = [r for r in results if r.collection == CODE_COLLECTION]
    commits = [r for r in results if r.collection == COMMIT_COLLECTION]

    # The margin is read from whichever collection produced the best result,
    # since that is the list a reader would actually be shown first.
    primary = code if (code and (not commits or code[0].score >= commits[0].score)) else commits
    scores = [r.score for r in primary]

    rerank_logits = [r.rerank_score for r in results if r.rerank_score is not None]

    return {
        "top1_score": max((r.score for r in results), default=None),
        "margin": margin(scores),
        "n_primary": len(scores),
        "best_rerank_logit": max(rerank_logits, default=None),
        # Production rule, asked of the real index via the exact-name filter.
        "identifier_abstains": identifier_abstains(row["question"], store),
    }


def evaluate(
    label: str,
    config: RetrievalConfig,
    gold: list[dict],
    indexes: dict[tuple[str, bool], RepoIndex],
) -> list[dict]:
    records = []
    for row in gold:
        index = indexes[(row["repo"], config.exclude_non_library)]

        started = time.perf_counter()
        results = retrieve(row["question"], k=RANKING_K, config=config, index=index)
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        rank = first_hit_rank(row, results)
        predicted = classify_query(row["question"])

        record = {
            "id": row["id"],
            "repo": row["repo"],
            "type": row["type"],
            "split": row["split"],
            "question": row["question"],
            "config": label,
            "k": RANKING_K,
            "gold_route": row["route"],
            "predicted_route": predicted,
            "route_correct": predicted == row["route"],
            "first_hit_rank": rank,
            "reciprocal_rank": (1.0 / rank) if rank else 0.0,
            "hit_at_1": bool(rank and rank <= 1),
            "hit_at_5": bool(rank and rank <= 5),
            "hit_at_10": bool(rank and rank <= 10),
            "n_results": len(results),
            "latency_ms": round(elapsed_ms, 2),
        }
        record.update(expansion_diagnostic(row, results))
        record.update(
            abstention_features(row, results, index.stores[config.vectors])
        )
        record["results"] = [asdict(r) for r in results[:10]]
        records.append(record)
    return records


# --- abstention ------------------------------------------------------------

def _prf(records: list[dict], predicate) -> dict:
    """Precision/recall/F1 with "abstain" as the positive class."""
    abstained_correct = abstained_total = unanswerable_total = 0
    for record in records:
        truly_unanswerable = record["type"] == "unanswerable"
        abstained = predicate(record)
        unanswerable_total += truly_unanswerable
        abstained_total += abstained
        abstained_correct += abstained and truly_unanswerable
    precision = abstained_correct / abstained_total if abstained_total else 0.0
    recall = abstained_correct / unanswerable_total if unanswerable_total else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return {
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "n_abstained": abstained_total,
        "n_unanswerable": unanswerable_total,
        "n_questions": len(records),
    }


def _sweep(dev: list[dict], field: str, direction: str) -> dict | None:
    """Pick the threshold on dev that maximises F1 for a "< t" rule."""
    values = sorted({r[field] for r in dev if r[field] is not None})
    if not values:
        return None
    candidates = list(values) + [(a + b) / 2 for a, b in zip(values, values[1:])]

    def predicate_for(t):
        def predicate(record):
            value = record[field]
            if value is None:
                return False  # no evidence either way: answer it
            return value < t if direction == "below" else value > t
        return predicate

    best = None
    for t in sorted(set(candidates)):
        metrics = _prf(dev, predicate_for(t))
        metrics["threshold"] = round(t, 4)
        if best is None or (metrics["f1"], metrics["recall"]) > (best["f1"], best["recall"]):
            best = metrics
    return best


def abstention_report(records: list[dict]) -> dict:
    """Fit each rule on dev, then apply it unchanged to both holdouts."""
    by_split = {}
    for record in records:
        by_split.setdefault(record["split"], []).append(record)
    dev = by_split.get("dev", [])
    if not dev:
        return {}

    out: dict = {"distributions": {}, "rules": {}}

    for field in ("top1_score", "margin", "best_rerank_logit"):
        for label, subset in by_split.items():
            answerable = [r[field] for r in subset
                          if r["type"] != "unanswerable" and r[field] is not None]
            unanswerable = [r[field] for r in subset
                            if r["type"] == "unanswerable" and r[field] is not None]

            def describe(values):
                if not values:
                    return None
                return {
                    "n": len(values),
                    "min": round(min(values), 4),
                    "median": round(statistics.median(values), 4),
                    "max": round(max(values), 4),
                }

            out["distributions"].setdefault(field, {})[label] = {
                "answerable": describe(answerable),
                "unanswerable": describe(unanswerable),
            }

    # Rules that threshold a stored number, fitted on dev.
    for rule, field in (("floor-cosine", "top1_score"),
                        ("margin", "margin"),
                        ("reranker", "best_rerank_logit")):
        fitted = _sweep(dev, field, "below")
        if fitted is None:
            continue
        threshold = fitted["threshold"]

        def predicate(record, _f=field, _t=threshold):
            value = record[_f]
            return False if value is None else value < _t

        entry = {"fitted_on_dev": fitted, "applied": {}}
        for label, subset in by_split.items():
            entry["applied"][label] = _prf(subset, predicate)
        out["rules"][rule] = entry

    # The identifier rule has no threshold - it either fires or it does not.
    entry = {"fitted_on_dev": None, "applied": {}}
    for label, subset in by_split.items():
        entry["applied"][label] = _prf(subset, lambda r: r["identifier_abstains"])
    out["rules"]["identifier"] = entry

    # The shipped 0.6 floor, for reference: what does it actually do?
    entry = {"fitted_on_dev": {"threshold": 0.6, "note": "shipped value, not fitted"},
             "applied": {}}
    for label, subset in by_split.items():
        entry["applied"][label] = _prf(
            subset, lambda r: r["top1_score"] is not None and r["top1_score"] < 0.6
        )
    out["rules"]["floor-0.6-shipped"] = entry

    return out


def summarise(label: str, records: list[dict]) -> dict:
    out = {"config": label, "k": RANKING_K}
    for split in sorted({r["split"] for r in records}):
        subset = [r for r in records if r["split"] == split]
        answerable = [r for r in subset if r["type"] != "unanswerable"]
        out[split] = {
            "overall": ranking_metrics(subset),
            "by_type": grouped(subset, "type"),
            "by_repo": grouped(subset, "repo"),
            "router": router_accuracy(subset),
            "latency": latency_stats(subset),
            "expansion": {
                "questions_with_expansion": sum(1 for r in subset if r["n_expanded"]),
                "total_expanded_chunks": sum(r["n_expanded"] for r in subset),
                "expansion_contained_gold": sum(1 for r in answerable if r["expansion_hits"]),
                "expansion_rescued_question": sum(1 for r in answerable if r["expansion_rescued"]),
                "n_answerable": len(answerable),
            },
        }
    out["abstention"] = abstention_report(records)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="all")
    parser.add_argument("--repos", default="all")
    parser.add_argument("--no-rerank", action="store_true",
                        help="skip the cross-encoder config (slow, +190 MB)")
    args = parser.parse_args()

    gold = load_gold_files()
    if args.repos != "all":
        wanted = {r.strip() for r in args.repos.split(",")}
        gold = [r for r in gold if r["repo"] in wanted]

    configs = build_configs(include_rerank=not args.no_rerank)
    if args.config != "all":
        configs = [c for c in configs if c[0] == args.config]
        if not configs:
            print(f"no such config: {args.config}")
            return 2

    repos = sorted({r["repo"] for r in gold})
    commits = pinned_commits()
    needed_variants = sorted({excluded for _l, _c, excluded in configs})

    print(f"repos   : {', '.join(repos)}")
    print(f"configs : {', '.join(label for label, _c, _e in configs)}")
    print(f"splits  : {dict(Counter(r['split'] for r in gold))}")
    print(f"indexes : {len(repos)} repos x {len(needed_variants)} corpus variants")
    print(flush=True)

    indexes: dict[tuple[str, bool], RepoIndex] = {}
    corpus_stats: dict[str, dict] = {}
    for repo in repos:
        for excluded in needed_variants:
            corpus = load_corpus(repo, commits[repo], exclude_non_library=excluded)
            tag = "library-only" if excluded else "full"
            print(f"indexing {repo:9} [{tag:12}] "
                  f"{corpus.code_chunk_count:5} code + {corpus.commit_chunk_count} commits ...",
                  flush=True)
            index = RepoIndex(
                corpus, (DENSE,),
                tag="-libonly" if excluded else "-full",
                persist=True,
            )
            indexes[(repo, excluded)] = index
            reused = index.reused[DENSE]
            corpus_stats.setdefault(repo, {})[tag] = {
                "code_chunks": corpus.code_chunk_count,
                "commit_chunks": corpus.commit_chunk_count,
                "files_seen": corpus.files_seen,
                # A reused index reports the load time, not the build time, so
                # only a fresh build is quoted as an indexing cost.
                "index_seconds": None if reused else round(index.index_seconds[DENSE], 1),
                "reused_from_cache": reused,
            }
            print(f"    {index.index_seconds[DENSE]:7.1f}s"
                  f"{'  (reused from cache)' if reused else ''}", flush=True)
    print(flush=True)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    all_records: dict[str, list[dict]] = {}
    summaries: dict[str, dict] = {}

    for label, config, _excluded in configs:
        print(f"running {label} ...", flush=True)
        records = evaluate(label, config, gold, indexes)
        all_records[label] = records
        summaries[label] = summarise(label, records)
        (RESULTS_DIR / f"{label}.jsonl").write_text(
            "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
        )
        for split in ("dev", "holdout", "holdout2"):
            block = summaries[label].get(split)
            if block:
                m = block["overall"]
                print(f"    {split:9} hit@1={m['hit_at_1']:.3f} hit@5={m['hit_at_5']:.3f} "
                      f"hit@10={m['hit_at_10']:.3f} mrr={m['mrr']:.3f} (n={m['n']})",
                      flush=True)

    pairs = {}
    names = list(all_records)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            for split in ("dev", "holdout", "holdout2"):
                sa = [r for r in all_records[a] if r["split"] == split]
                sb = [r for r in all_records[b] if r["split"] == split]
                if sa and sb:
                    pairs[f"{a} vs {b} [{split}]"] = paired_counts(sa, sb)

    summary = {
        "ranking_k": RANKING_K,
        "rerank_top_n": RERANK_TOP_N,
        "question_counts": {
            "total": len(gold),
            "by_split": dict(Counter(r["split"] for r in gold)),
            "by_type": dict(Counter(r["type"] for r in gold)),
            "by_repo": dict(Counter(r["repo"] for r in gold)),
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

    print(f"\nwrote {RESULTS_DIR / 'summary.json'} and {len(all_records)} result files")
    return 0


if __name__ == "__main__":
    _sys.exit(main())
