"""Generate eval/SPOT_CHECK.md - 15 gold labels for a human to verify by hand.

Stratified by question type and seeded, so the sample is reproducible and not
quietly reselected until it looks good.

  python eval/generate_spot_check.py
"""

from __future__ import annotations

# Running this as a script puts eval/ on sys.path, not the project root.
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import json
import random
from collections import defaultdict
from pathlib import Path

from eval.corpus import load_corpus, pinned_commits

EVAL_ROOT = Path(__file__).resolve().parent
SEED = 20261120
SAMPLE_SIZE = 15
MAX_SNIPPET_LINES = 25


def load_gold() -> list[dict]:
    path = EVAL_ROOT / "gold.jsonl"
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def stratified_sample(gold: list[dict], size: int) -> list[dict]:
    """Proportional by type, seeded, then ordered by id for a stable file."""
    by_type: dict[str, list[dict]] = defaultdict(list)
    for row in gold:
        by_type[row["type"]].append(row)

    rng = random.Random(SEED)
    picked: list[dict] = []
    # Largest strata first so rounding leftovers land somewhere sensible.
    order = sorted(by_type, key=lambda t: -len(by_type[t]))

    for qtype in order:
        share = round(size * len(by_type[qtype]) / len(gold))
        share = max(1, min(share, len(by_type[qtype])))
        picked.extend(rng.sample(sorted(by_type[qtype], key=lambda r: r["id"]), share))

    # Trim or top up to land exactly on `size`.
    while len(picked) > size:
        picked.pop()
    if len(picked) < size:
        remaining = [r for r in sorted(gold, key=lambda r: r["id"]) if r not in picked]
        picked.extend(rng.sample(remaining, size - len(picked)))

    return sorted(picked, key=lambda r: r["id"])


def main() -> int:
    gold = load_gold()
    sample = stratified_sample(gold, SAMPLE_SIZE)
    commits = pinned_commits()

    corpora = {}
    for repo in sorted({row["repo"] for row in sample}):
        corpus = load_corpus(repo, commits[repo])
        corpora[repo] = {
            (p["file_path"], p["start_line"], p["end_line"]): p
            for p in corpus.code_payloads
        }
    commit_lookup = {}
    for repo in sorted({row["repo"] for row in sample}):
        corpus = load_corpus(repo, commits[repo])
        commit_lookup[repo] = {p["commit_hash"]: p for p in corpus.commit_payloads}

    lines: list[str] = []
    lines.append("# Gold-set spot check")
    lines.append("")
    lines.append(
        f"{len(sample)} of {len(gold)} questions, stratified by type, "
        f"seeded with `{SEED}` so the sample is reproducible. Regenerate with "
        "`python eval/generate_spot_check.py`."
    )
    lines.append("")
    lines.append(
        "For each one: does the cited location actually answer the question? "
        "Tick the box if yes. If no, say what is wrong - that is a label error "
        "and belongs in `LABEL_CHANGES.md`."
    )
    lines.append("")
    counts: dict[str, int] = defaultdict(int)
    for row in sample:
        counts[row["type"]] += 1
    lines.append("Sampled: " + ", ".join(f"{n} {t}" for t, n in sorted(counts.items())))
    lines.append("")
    lines.append("---")
    lines.append("")

    for i, row in enumerate(sample, start=1):
        lines.append(f"## {i}. `{row['id']}`  ·  {row['repo']}  ·  {row['type']}  ·  {row['split']}")
        lines.append("")
        lines.append(f"**Question:** {row['question']}")
        lines.append("")

        if row["type"] == "unanswerable":
            lines.append("**Gold:** deliberately empty - the repository has no such feature.")
            lines.append("")
            lines.append(f"**Claim to check:** {row['evidence']}")
            lines.append("")
            lines.append("- [ ] correct (the repo really does not have this)")

        elif row["gold_commits"]:
            lines.append("**Gold commits:**")
            lines.append("")
            for sha in row["gold_commits"]:
                payload = commit_lookup[row["repo"]].get(sha)
                if payload is None:
                    lines.append(f"- `{sha[:12]}` **NOT IN INDEXED WINDOW**")
                    continue
                subject = payload["message"].splitlines()[0] if payload["message"] else ""
                lines.append(f"- `{sha[:12]}`  ({payload['date'][:10]})  {subject}")
            lines.append("")
            lines.append(f"**Evidence:** {row['evidence']}")
            lines.append("")
            lines.append("- [ ] correct")

        else:
            for span in row["gold"]:
                payload = corpora[row["repo"]].get(
                    (span["file"], span["start"], span["end"])
                )
                location = f"{span['file']}:{span['start']}-{span['end']}"
                lines.append(f"**Gold:** `{location}`")
                lines.append("")
                if payload is None:
                    lines.append("> **SPAN DID NOT RESOLVE**")
                    lines.append("")
                    continue
                source_lines = payload["source"].splitlines()
                shown = source_lines[:MAX_SNIPPET_LINES]
                lines.append("```python")
                lines.extend(shown)
                if len(source_lines) > MAX_SNIPPET_LINES:
                    lines.append(
                        f"# ... {len(source_lines) - MAX_SNIPPET_LINES} more lines "
                        f"(span is {span['start']}-{span['end']})"
                    )
                lines.append("```")
                lines.append("")
            lines.append(f"**Evidence:** {row['evidence']}")
            lines.append("")
            lines.append("- [ ] correct")

        lines.append("")
        lines.append("---")
        lines.append("")

    out = EVAL_ROOT / "SPOT_CHECK.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {out} with {len(sample)} questions "
          f"({', '.join(f'{n} {t}' for t, n in sorted(counts.items()))})")
    return 0


if __name__ == "__main__":
    _sys.exit(main())
