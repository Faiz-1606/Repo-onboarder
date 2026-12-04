"""Score the five reviewer configs against the seeded-bug dataset.

  python eval/reviewer/run_reviewer_eval.py --split dev
  python eval/reviewer/run_reviewer_eval.py --split holdout
  python eval/reviewer/run_reviewer_eval.py --config C-multi-context --limit 5

Writes eval/reviewer/results/<config>-<split>.jsonl and summary-<split>.json.

## How a bug counts as caught

Two conditions, both required, from the brief:

1. **Location.** A comment's line is within +/-3 lines of the gold range. The
   tolerance lives in `matching.py` and is shared with the dataset validator.
2. **Description.** An LLM judge confirms the comment describes the injected
   bug *type*. Without this, a comment saying "this line is too long" would
   count as catching an off-by-one that happens to be on the same line.

The judge is only asked about comments that already pass the location test, so
it costs a handful of short calls per config rather than one per comment.

## What a false positive is

* On a **clean** case, every comment is a false positive by construction -
  there is no bug to find.
* On a **bugged** case, a comment that does not match the gold is a false
  positive. That is slightly harsh: the real commit may contain a real defect
  the reviewer legitimately spotted. It is reported separately from the clean
  rate for exactly that reason, and the clean rate is the one to trust.
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))

import argparse
import json
import statistics
import time
from collections import Counter
from dataclasses import asdict

from backend.config import CODE_COLLECTION
from backend.ingest import _code_chunk_text
from backend.vectorstore import RepoVectorStore, TfidfEmbedder
from chunkers.repo import chunk_repo, is_non_library_path
from eval.reviewer.dataset import EVAL_ROOT, REPOS_DIR, Case, load_cases, materialise
from eval.reviewer.matching import MATCH_TOLERANCE_LINES, points_at
from reviewer.config import TEST_COLLECTION
from reviewer.llm import LLMClient, describe_backend
from reviewer.pipeline import CONFIGS, review

RESULTS_DIR = EVAL_ROOT / "results"

JUDGE_SYSTEM = """You decide whether a code review comment describes a specific known defect.

You are given a description of what was done to the code, and one review
comment that points at the right lines.

Judge against the DESCRIPTION of what was done, not against any category name.
Different wording for the same defect IS a match. For example, if the
description says an exception was replaced with a silent no-op, then a comment
saying "this error is now ignored and will fail silently" is a match, even
though it never uses the words "deleted error handling".

Say no when the comment is about a different problem: a style or naming point,
an unrelated issue elsewhere, or a vague worry that names no concrete defect.

Reply with ONLY JSON: {"match": true|false, "why": "<short reason>"}"""


# --- index ------------------------------------------------------------------


def build_repo_index(repo: str, cache: dict) -> RepoVectorStore | None:
    """Index one repo into library and test collections.

    TF-IDF on purpose: the reviewer's context lookups are exact-name payload
    filters, so the vectors barely matter. See D6 in DECISIONS.md.
    """
    if repo in cache:
        return cache[repo]

    repo_path = REPOS_DIR / repo
    if not (repo_path / ".git").exists():
        cache[repo] = None
        return None

    import tempfile

    store = RepoVectorStore(
        _Path(tempfile.mkdtemp(prefix=f"reviewer_idx_{repo}_")),
        embedder_factory=TfidfEmbedder,
    )

    # One walk, split two ways: the library half goes where the Q&A path looks,
    # the test half into its own collection so the reviewer can find tests
    # without reversing the exclusion default.
    all_chunks, _seen = chunk_repo(repo_path, exclude_non_library=False)
    library = [c for c in all_chunks if not is_non_library_path(c.file_path)]
    tests = [c for c in all_chunks if is_non_library_path(c.file_path)]

    for collection, chunks in ((CODE_COLLECTION, library), (TEST_COLLECTION, tests)):
        if chunks:
            store.index(
                collection,
                [_code_chunk_text(c) for c in chunks],
                [asdict(c) for c in chunks],
            )

    cache[repo] = store
    return store


# --- judging ----------------------------------------------------------------


def judge_comment(client: LLMClient, case: Case, comment: dict) -> tuple[bool, str]:
    """Does this comment describe the injected bug?"""
    # The description leads and the category label is withheld entirely. An
    # earlier version passed `bug_type` first and the judge compared against the
    # LABEL: it rejected "this error is now ignored and will fail silently" as
    # not matching "deleted_error_handling", which is the same defect in
    # different words. Judging against the label measures vocabulary, not
    # whether the reviewer found the bug.
    user = (
        f"What was done to the code: {case.bug_description}\n"
        f"Location: {case.file} lines {case.gold_start}-{case.gold_end}\n\n"
        f"Review comment:\n"
        f"  line {comment['line']}\n"
        f"  problem: {comment['problem']}\n"
        f"  evidence: {comment.get('evidence', '')[:400]}\n"
    )
    result = client.complete(JUDGE_SYSTEM, user, agent="judge")
    if result.error:
        return False, f"judge error: {result.error}"

    from reviewer.schema import extract_json_object

    payload = extract_json_object(result.text) or {}
    match = payload.get("match")
    if isinstance(match, str):
        match = match.strip().lower() in ("true", "yes")
    return bool(match), str(payload.get("why", ""))[:200]


def score_case(
    client: LLMClient,
    case: Case,
    comments: list[dict],
) -> dict:
    """Match one case's comments against its gold bug."""
    if case.is_clean:
        # No bug: every comment is a false positive, and no judging is needed.
        return {
            "caught": False,
            "false_positives": len(comments),
            "judged": [],
            "located_but_wrong_bug": 0,
        }

    located = [
        c for c in comments
        if points_at(c["line"], case.gold_start, case.gold_end)
    ]
    judged = []
    caught = False
    for comment in located:
        match, why = judge_comment(client, case, comment)
        judged.append({
            "line": comment["line"], "problem": comment["problem"][:200],
            "author": comment.get("author", ""), "match": match, "why": why,
        })
        caught = caught or match

    matched_lines = {j["line"] for j in judged if j["match"]}
    return {
        "caught": caught,
        # A comment is a false positive unless it is one that matched.
        "false_positives": sum(1 for c in comments if c["line"] not in matched_lines),
        "judged": judged,
        "located_but_wrong_bug": sum(1 for j in judged if not j["match"]),
    }


# --- metrics ----------------------------------------------------------------
#
# An error is not a miss. These markers mark a failure of the *infrastructure*
# between the reviewer and the model - a refused call, a dropped connection -
# as opposed to a failure of the reviewer itself.
#
# The distinction is load-bearing. A case whose LLM calls were refused produces
# no comments, and scoring that as "the reviewer did not find the bug" would
# report a rate-limit as a quality result. The first holdout attempt made the
# danger concrete: configs A and B completed with every call succeeding, then
# config C lost 55 of 98 calls to HTTP 429 on a free-tier token ceiling. Had
# those cases been scored, multi-agent would have looked far worse than it is,
# from a number that measured a quota rather than a reviewer.
#
# So an affected case is reported as *unmeasured* and left out of recall
# entirely, rather than being counted either way.
INFRA_ERROR_MARKERS = (
    "HTTP 429",
    "HTTP 5",
    "ConnectError",
    "ConnectTimeout",
    "ReadTimeout",
    "RequestError",
    "exhausted retries",
    "malformed response",
    "judge error",
)

# "no changed units could be mapped from the diff" is deliberately NOT in that
# list: that is the reviewer genuinely failing to see the code, which is a real
# miss and must stay in the denominator.


def infra_failed(errors: list[str]) -> bool:
    return any(marker in error for error in errors for marker in INFRA_ERROR_MARKERS)


def summarise(records: list[dict]) -> dict:
    measured = [r for r in records if not r.get("infra_failed")]
    bugged = [r for r in measured if r["bug_type"]]
    clean = [r for r in measured if not r["bug_type"]]

    def rate(rows, key="caught"):
        return round(sum(1 for r in rows if r[key]) / len(rows), 4) if rows else None

    by_type: dict[str, dict] = {}
    for bug_type in sorted({r["bug_type"] for r in bugged if r["bug_type"]}):
        rows = [r for r in bugged if r["bug_type"] == bug_type]
        by_type[bug_type] = {
            "n": len(rows),
            "caught": sum(1 for r in rows if r["caught"]),
            "recall": rate(rows),
        }

    by_language: dict[str, dict] = {}
    for language in sorted({r["language"] for r in bugged}):
        rows = [r for r in bugged if r["language"] == language]
        by_language[language] = {"n": len(rows), "recall": rate(rows)}

    def mean(values):
        return round(statistics.fmean(values), 2) if values else 0.0

    def p95(values):
        if not values:
            return 0.0
        ordered = sorted(values)
        return round(ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))], 2)

    return {
        "n_cases": len(records),
        # Cost and latency are averaged over measured cases too: a case whose
        # calls were refused records 0 tokens, which would drag the mean down
        # and make a throttled config look cheap.
        "n_measured": len(measured),
        "n_unmeasured": len(records) - len(measured),
        "n_bugged": len(bugged),
        "n_clean": len(clean),
        "bugs_caught": sum(1 for r in bugged if r["caught"]),
        "recall": rate(bugged),
        "by_bug_type": by_type,
        "by_language": by_language,
        "fp_per_clean_pr": mean([r["false_positives"] for r in clean]),
        "fp_per_bugged_pr": mean([r["false_positives"] for r in bugged]),
        "clean_prs_with_zero_comments": sum(
            1 for r in clean if r["n_comments"] == 0
        ),
        "comments_per_pr": mean([r["n_comments"] for r in measured]),
        "located_but_wrong_bug_total": sum(r["located_but_wrong_bug"] for r in bugged),
        "llm_calls_per_pr": mean([r["usage"]["calls"] for r in measured]),
        "live_calls_per_pr": mean([r["usage"]["live_calls"] for r in measured]),
        "tokens_per_pr": mean([r["usage"]["total_tokens"] for r in measured]),
        "latency_p50_s": round(statistics.median(
            [r["wall_seconds"] for r in measured]), 2) if measured else 0.0,
        "latency_p95_s": p95([r["wall_seconds"] for r in measured]),
        "cases_with_errors": sum(1 for r in records if r["errors"]),
        "cases_with_no_units": sum(
            1 for r in records if "no changed units" in " ".join(r["errors"])
        ),
        # How often a response was unreadable as JSON and had to be recovered
        # field-by-field. Disclosed rather than buried: a config leaning on
        # the salvage path is a config whose output contract is not holding.
        "cases_needing_salvage": sum(
            1 for r in records
            if any(run.get("salvaged") for run in r.get("agent_runs", []))
        ),
        "agent_runs_needing_salvage": sum(
            sum(1 for run in r.get("agent_runs", []) if run.get("salvaged"))
            for r in records
        ),
    }


def paired(a: list[dict], b: list[dict]) -> dict:
    """Per-bugged-case win/loss on catching the bug.

    A pair is dropped unless BOTH sides were measured. Comparing a config that
    ran against one whose calls were refused is not a comparison of the two
    designs, and counting it as a win for the one that ran would be the worst
    kind of wrong number: directional, plausible, and purely an artefact.
    """
    by_id_b = {r["id"]: r for r in b}
    wins = losses = both = neither = unmeasured = 0
    for record in a:
        if not record["bug_type"]:
            continue
        other = by_id_b.get(record["id"])
        if other is None:
            continue
        if record.get("infra_failed") or other.get("infra_failed"):
            unmeasured += 1
            continue
        if record["caught"] and not other["caught"]:
            wins += 1
        elif other["caught"] and not record["caught"]:
            losses += 1
        elif record["caught"]:
            both += 1
        else:
            neither += 1
    return {"wins": wins, "losses": losses, "both": both, "neither": neither,
            "unmeasured": unmeasured}


# --- run --------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", default="dev", choices=["dev", "holdout", "all"])
    parser.add_argument("--config", default="all")
    parser.add_argument("--limit", type=int, default=0, help="first N cases, for a smoke run")
    parser.add_argument("--cases", default=str(EVAL_ROOT / "cases.jsonl"))
    args = parser.parse_args()

    cases = load_cases(_Path(args.cases))
    if args.split != "all":
        cases = [c for c in cases if c.split == args.split]
    if args.limit:
        cases = cases[: args.limit]
    if not cases:
        print("no cases selected")
        return 2

    config_names = list(CONFIGS) if args.config == "all" else [args.config]
    for name in config_names:
        if name not in CONFIGS:
            print(f"no such config: {name}")
            return 2

    client = LLMClient()
    print(f"backend : {json.dumps(describe_backend())}")
    print(f"split   : {args.split} ({len(cases)} cases, "
          f"{sum(1 for c in cases if not c.is_clean)} bugged)")
    print(f"configs : {', '.join(config_names)}")
    print(f"match   : +/-{MATCH_TOLERANCE_LINES} lines plus an LLM judge")
    print(flush=True)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    index_cache: dict = {}
    all_records: dict[str, list[dict]] = {}
    summaries: dict[str, dict] = {}

    for name in config_names:
        config = CONFIGS[name]
        records: list[dict] = []
        started_config = time.perf_counter()
        print(f"--- {name} ---", flush=True)

        for position, case in enumerate(cases, start=1):
            material = materialise(case)
            if material is None:
                print(f"  [{position}/{len(cases)}] {case.id}: SKIPPED "
                      f"(does not materialise)", flush=True)
                continue

            store = build_repo_index(case.repo, index_cache) if config.include_context else None
            result = review(
                material.diff_text,
                material.head_files,
                config,
                client,
                store=store,
                repo_path=REPOS_DIR / case.repo if config.include_context else None,
            )
            comments = [c.model_dump() for c in result.comments]
            scored = score_case(client, case, comments)

            records.append({
                "id": case.id, "repo": case.repo, "language": case.language,
                "split": case.split, "bug_type": case.bug_type,
                "bug_description": case.bug_description,
                "gold_start": case.gold_start, "gold_end": case.gold_end,
                "config": name,
                "n_comments": len(comments), "comments": comments,
                "units": result.units, "skipped_units": result.skipped_units,
                "candidates_before_critic": result.candidates_before_critic,
                "usage": result.usage, "wall_seconds": round(result.wall_seconds, 2),
                # Kept per case so the report can state how often the output
                # contract held, per agent, rather than only per review.
                "agent_runs": result.as_dict()["agent_runs"],
                "errors": result.errors,
                # The judge is an LLM call too, so a refused judge call is just
                # as capable of turning a real catch into a recorded miss. Its
                # failures arrive in the judgement's "why" field, prefixed
                # "judge error:", which INFRA_ERROR_MARKERS matches.
                "infra_failed": infra_failed(
                    result.errors + [j["why"] for j in scored.get("judged", [])]
                ),
                **scored,
            })

            if records[-1]["infra_failed"]:
                flag = "SKIP"  # not measured: the calls were refused
            elif scored["caught"]:
                flag = "HIT "
            elif scored["false_positives"]:
                flag = "fp"
            else:
                flag = "--"
            print(f"  [{position}/{len(cases)}] {case.id:34} {flag} "
                  f"comments={len(comments)} calls={result.usage['calls']} "
                  f"{result.wall_seconds:5.1f}s", flush=True)

            # Written per case, not per config. The first holdout attempt was
            # killed 16 cases into config C and every one of them was lost,
            # because the file was only written once the config finished.
            results_path = RESULTS_DIR / f"{name}-{args.split}.jsonl"
            results_path.write_text(
                "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
            )

        all_records[name] = records
        summaries[name] = summarise(records)
        s = summaries[name]
        unmeasured = f", UNMEASURED {s['n_unmeasured']}" if s["n_unmeasured"] else ""
        print(f"  => recall {s['recall']} ({s['bugs_caught']}/{s['n_bugged']}), "
              f"fp/clean {s['fp_per_clean_pr']}, calls/PR {s['llm_calls_per_pr']}, "
              f"tokens/PR {s['tokens_per_pr']}, "
              f"waited {client.waited_s}s for quota{unmeasured}, "
              f"config wall {time.perf_counter() - started_config:.0f}s", flush=True)
        print(flush=True)

    pairs = {}
    names = list(all_records)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            pairs[f"{a} vs {b}"] = paired(all_records[a], all_records[b])

    summary = {
        "split": args.split,
        "backend": describe_backend(),
        "match_tolerance_lines": MATCH_TOLERANCE_LINES,
        "case_counts": {
            "total": len(cases),
            "bugged": sum(1 for c in cases if not c.is_clean),
            "clean": sum(1 for c in cases if c.is_clean),
            "by_bug_type": dict(Counter(c.bug_type or "clean" for c in cases)),
            "by_repo": dict(Counter(c.repo for c in cases)),
            "by_language": dict(Counter(c.language for c in cases)),
        },
        "configs": summaries,
        "paired": pairs,
    }
    (RESULTS_DIR / f"summary-{args.split}.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )

    for store in index_cache.values():
        if store is not None:
            store.close()

    print(f"wrote {RESULTS_DIR / f'summary-{args.split}.json'}")
    return 0


if __name__ == "__main__":
    _sys.exit(main())
