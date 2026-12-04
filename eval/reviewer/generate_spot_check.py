"""Generate eval/reviewer/SPOT_CHECK.md - 15 judged cases for a human to verify.

  python eval/reviewer/generate_spot_check.py [--split holdout] [--config ...]

The judge is an LLM, so it is the part of this eval least able to vouch for
itself. This file puts its decisions in front of a person: for each case, the
injected bug, the comment the reviewer produced, and the judge's verdict with
its reason - plus a checkbox for whether the verdict was right.

Sampling is stratified by (bug type, verdict) and seeded, so the sample is
reproducible and deliberately includes both accepted and rejected comments. A
sample of only accepted ones would check whether the judge is too generous and
never whether it is too harsh, and the dev run showed it being too harsh.
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))

import argparse
import json
import random
from collections import Counter, defaultdict

from eval.reviewer.dataset import EVAL_ROOT, load_cases, materialise
from eval.reviewer.matching import MATCH_TOLERANCE_LINES

RESULTS_DIR = EVAL_ROOT / "results"
SEED = 20261123
SAMPLE_SIZE = 15
SNIPPET_LINES = 12


def load_records(split: str, config: str) -> list[dict]:
    path = RESULTS_DIR / f"{config}-{split}.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def judged_items(records: list[dict]) -> list[dict]:
    """Flatten to one row per judged comment."""
    items = []
    for record in records:
        for judgement in record.get("judged", []):
            items.append({
                "id": record["id"],
                "repo": record["repo"],
                "bug_type": record["bug_type"],
                "bug_description": record["bug_description"],
                "gold_start": record["gold_start"],
                "gold_end": record["gold_end"],
                "caught": record["caught"],
                **judgement,
            })
    return items


def stratified(items: list[dict], size: int) -> list[dict]:
    """Seeded sample, spread over bug type and balanced across verdicts."""
    rng = random.Random(SEED)
    accepted = [i for i in items if i["match"]]
    rejected = [i for i in items if not i["match"]]

    # Aim for half of each where both exist, so the sample can expose a judge
    # that is too harsh as readily as one that is too generous.
    want_accepted = min(len(accepted), size // 2)
    want_rejected = min(len(rejected), size - want_accepted)
    want_accepted = min(len(accepted), size - want_rejected)

    def pick(pool: list[dict], count: int) -> list[dict]:
        by_type: dict[str, list[dict]] = defaultdict(list)
        for item in pool:
            by_type[item["bug_type"]].append(item)
        chosen: list[dict] = []
        # Round-robin across bug types so one type cannot dominate.
        order = sorted(by_type, key=lambda t: (-len(by_type[t]), t))
        for group in order:
            rng.shuffle(by_type[group])
        index = 0
        while len(chosen) < count and any(by_type.values()):
            group = order[index % len(order)]
            if by_type[group]:
                chosen.append(by_type[group].pop())
            index += 1
        return chosen

    sample = pick(accepted, want_accepted) + pick(rejected, want_rejected)
    return sorted(sample, key=lambda i: (i["bug_type"], i["id"]))


def snippet_for(case_id: str, cases_by_id: dict, gold_start: int) -> list[str]:
    case = cases_by_id.get(case_id)
    if case is None:
        return []
    material = materialise(case)
    if material is None:
        return []
    lines = material.head_content.splitlines()
    low = max(0, gold_start - 1 - SNIPPET_LINES // 2)
    high = min(len(lines), low + SNIPPET_LINES)
    return [f"{n + 1:5}|{lines[n]}" for n in range(low, high)]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", default="holdout")
    # The config whose judgements actually matter is the one being shipped.
    parser.add_argument("--config", default="B-single-context")
    args = parser.parse_args()

    records = load_records(args.split, args.config)
    if not records:
        print(f"no results for {args.config}-{args.split}; run the eval first")
        return 2

    items = judged_items(records)
    if not items:
        print("no judged comments in those results - nothing landed within "
              f"{MATCH_TOLERANCE_LINES} lines of a gold range")
        return 2

    cases_by_id = {c.id: c for c in load_cases(EVAL_ROOT / "cases.jsonl")}
    sample = stratified(items, SAMPLE_SIZE)

    verdicts = Counter("accepted" if i["match"] else "rejected" for i in sample)
    lines: list[str] = [
        "# Reviewer spot check: is the judge right?",
        "",
        f"{len(sample)} of {len(items)} judged comments from "
        f"`{args.config}` on the **{args.split}** split, stratified by bug type "
        f"and balanced across verdicts, seeded with `{SEED}`. Regenerate with "
        "`python eval/reviewer/generate_spot_check.py`.",
        "",
        f"Sampled: {verdicts.get('accepted', 0)} the judge accepted, "
        f"{verdicts.get('rejected', 0)} it rejected.",
        "",
        "A comment counts as catching the bug when it lands within "
        f"{MATCH_TOLERANCE_LINES} lines of the gold range **and** the judge "
        "agrees it describes the injected defect. Every row below already "
        "passed the line test, so what is being checked here is only the "
        "judge's call.",
        "",
        "For each one: was the judge's verdict correct? Tick if yes. If no, say "
        "which way it erred - a wrongly accepted comment inflates recall, a "
        "wrongly rejected one deflates it.",
        "",
        "---",
        "",
    ]

    for position, item in enumerate(sample, start=1):
        verdict = "ACCEPTED - counted as catching the bug" if item["match"] else \
                  "REJECTED - not counted"
        lines += [
            f"## {position}. `{item['id']}`  ·  {item['repo']}  ·  {item['bug_type']}",
            "",
            f"**Injected:** {item['bug_description']}",
            "",
            f"**Gold location:** lines {item['gold_start']}-{item['gold_end']}",
            "",
        ]
        snippet = snippet_for(item["id"], cases_by_id, item["gold_start"])
        if snippet:
            lines += ["```", *snippet, "```", ""]
        lines += [
            f"**Reviewer said** (line {item['line']}, from the "
            f"`{item.get('author', '?')}` check):",
            "",
            f"> {item['problem']}",
            "",
            f"**Judge verdict:** {verdict}",
            "",
            f"**Judge reasoning:** {item['why'] or '(none given)'}",
            "",
            "- [ ] the judge was right",
            "",
            "---",
            "",
        ]

    out = EVAL_ROOT / "SPOT_CHECK.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {out} with {len(sample)} judged comments "
          f"({verdicts.get('accepted', 0)} accepted, "
          f"{verdicts.get('rejected', 0)} rejected)")
    return 0


if __name__ == "__main__":
    _sys.exit(main())
