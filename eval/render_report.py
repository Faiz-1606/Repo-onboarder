"""Render eval/results/summary.json into markdown tables.

Every number in REPORT.md comes from here rather than being retyped, so the
report cannot drift from the run that produced it. REPORT.md carries marker
pairs like

    <!-- TABLE:dev_overall -->
    <!-- /TABLE:dev_overall -->

and `--inject` replaces whatever sits between each pair with the freshly
rendered table.

  python eval/render_report.py            # print every table
  python eval/render_report.py --inject    # rewrite REPORT.md in place
"""

from __future__ import annotations

# Running this as a script puts eval/ on sys.path, not the project root.
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import argparse
import json
import re
from pathlib import Path

EVAL_ROOT = Path(__file__).resolve().parent
SUMMARY = EVAL_ROOT / "results" / "summary.json"
REPORT = EVAL_ROOT / "REPORT.md"

# Order configs predictably: the three vector types, then the expansion pair.
def config_order(names: list[str]) -> list[str]:
    head = [n for n in ("tfidf", "dense", "hybrid") if n in names]
    tail = sorted(n for n in names if n not in head)
    return head + tail


def table(headers: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |",
           "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        out.append("| " + " | ".join(str(c) for c in row) + " |")
    return "\n".join(out)


def pct(value) -> str:
    return "-" if value is None else f"{100 * value:.1f}%"


def num(value, places=3) -> str:
    return "-" if value is None else f"{value:.{places}f}"


def t_setup(s: dict) -> str:
    rows = []
    for repo, info in sorted(s["corpus"].items()):
        index = info["index_seconds"]
        rows.append([
            repo,
            f"`{info['commit'][:12]}`",
            info["files_seen"],
            info["code_chunks"],
            info["commit_chunks"],
            f"{index.get('tfidf', float('nan')):.0f}s" if "tfidf" in index else "-",
            f"{index.get('dense', float('nan')):.0f}s" if "dense" in index else "-",
        ])
    return table(
        ["repo", "pinned commit", "files chunked", "code chunks",
         "commit chunks", "index (tfidf)", "index (dense)"],
        rows,
    )


def t_questions(s: dict) -> str:
    counts = s["question_counts"]
    rows = [["by type", ", ".join(f"{k}: {v}" for k, v in sorted(counts["by_type"].items()))],
            ["by repo", ", ".join(f"{k}: {v}" for k, v in sorted(counts["by_repo"].items()))],
            ["by split", ", ".join(f"{k}: {v}" for k, v in sorted(counts["by_split"].items()))],
            ["total", counts["total"]]]
    return table(["grouping", "counts"], rows)


def _overall_rows(s: dict, split: str) -> list[list[str]]:
    rows = []
    for name in config_order(list(s["configs"])):
        block = s["configs"][name].get(split)
        if not block:
            continue
        m = block["overall"]
        rows.append([
            f"`{name}`", s["configs"][name]["k"], m["n"],
            pct(m["hit_at_1"]), pct(m["hit_at_5"]), pct(m["hit_at_10"]), num(m["mrr"]),
        ])
    return rows


def t_overall(s: dict, split: str) -> str:
    return table(["config", "k", "n", "hit@1", "hit@5", "hit@10", "MRR"],
                 _overall_rows(s, split))


def t_by(s: dict, split: str, key: str) -> str:
    groups: list[str] = []
    for name in s["configs"]:
        block = s["configs"][name].get(split)
        if block:
            groups.extend(block[key])
    ordered = sorted(set(groups))
    rows = []
    for name in config_order(list(s["configs"])):
        block = s["configs"][name].get(split)
        if not block:
            continue
        row = [f"`{name}`"]
        for group in ordered:
            m = block[key].get(group)
            row.append("-" if not m or not m.get("n") else f"{pct(m['hit_at_5'])} / {num(m['mrr'],2)}")
        rows.append(row)
    return table(["config"] + [f"{g} (hit@5 / MRR)" for g in ordered], rows)


def t_router(s: dict, split: str) -> str:
    rows = []
    for name in config_order(list(s["configs"])):
        block = s["configs"][name].get(split)
        if not block:
            continue
        r = block["router"]
        rows.append([f"`{name}`", r["n"], pct(r["accuracy"])])
    return table(["config", "n", "router accuracy"], rows)


def t_router_confusion(s: dict, split: str) -> str:
    # The router is config-independent, so one table from any config will do.
    for name in config_order(list(s["configs"])):
        block = s["configs"][name].get(split)
        if block:
            conf = block["router"]["confusion"]
            rows = [[f"`{k}`", v] for k, v in sorted(conf.items(), key=lambda kv: -kv[1])]
            return table(["labelled route -> predicted", "questions"], rows)
    return "_no data_"


def t_latency(s: dict, split: str) -> str:
    rows = []
    for name in config_order(list(s["configs"])):
        block = s["configs"][name].get(split)
        if not block:
            continue
        lat = block["latency"]
        rows.append([f"`{name}`", s["configs"][name]["k"], lat["n"],
                     f"{lat['p50_ms']:.0f}", f"{lat['p95_ms']:.0f}", f"{lat['mean_ms']:.0f}"])
    return table(["config", "k", "queries", "p50 ms", "p95 ms", "mean ms"], rows)


def t_scores(s: dict) -> str:
    rows = []
    for name in config_order(list(s["configs"])):
        a = s["configs"][name]["abstention"]
        dev_ans = a["dev_top1_answerable"]
        dev_un = a["dev_top1_unanswerable"]
        if not dev_ans or not dev_un:
            continue
        rows.append([
            f"`{name}`",
            f"{num(dev_ans['min'])} / {num(dev_ans['median'])} / {num(dev_ans['max'])}",
            f"{num(dev_un['min'])} / {num(dev_un['median'])} / {num(dev_un['max'])}",
        ])
    return table(["config", "answerable top-1 (min/med/max)",
                  "unanswerable top-1 (min/med/max)"], rows)


def t_abstain(s: dict) -> str:
    rows = []
    for name in config_order(list(s["configs"])):
        a = s["configs"][name]["abstention"]
        chosen = a["chosen_on_dev"]
        applied = a["applied_to_holdout"]
        rows.append([
            f"`{name}`", num(chosen["threshold"]),
            pct(chosen["precision"]), pct(chosen["recall"]), num(chosen["f1"], 2),
            pct(applied["precision"]) if applied else "-",
            pct(applied["recall"]) if applied else "-",
            num(applied["f1"], 2) if applied else "-",
        ])
    return table(["config", "threshold (dev)", "dev precision", "dev recall",
                  "dev F1", "holdout precision", "holdout recall", "holdout F1"],
                 rows)


def t_paired(s: dict, split: str) -> str:
    rows = []
    for label, counts in sorted(s["paired"].items()):
        if not label.endswith(f"[{split}]"):
            continue
        pair = label.rsplit(" [", 1)[0]
        rows.append([pair, counts["wins"], counts["losses"], counts["ties"]])
    return table(["comparison (A vs B)", "A wins", "B wins", "ties"], rows) if rows else "_no data_"


def t_miss_categories(s: dict) -> str:
    """Counts per category per config, from the per-question result files."""
    from eval.failure_analysis import categorise, load_gold

    gold = load_gold()
    order = ["test-crowding", "chunk-boundary", "vocabulary", "ranked-too-low",
             "wrong-route", "other"]
    rows = []
    for name in config_order(list(s["configs"])):
        path = EVAL_ROOT / "results" / f"{name}.jsonl"
        if not path.exists():
            continue
        records = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
        dev = [r for r in records if r["split"] == "dev"]
        answerable = [r for r in dev if r["type"] != "unanswerable"]
        misses = [r for r in answerable if not r["hit_at_10"]]
        counts = {}
        for record in misses:
            category, _why = categorise(record, gold[record["id"]])
            counts[category] = counts.get(category, 0) + 1
        k = s["configs"][name]["k"]
        rows.append([f"`{name}`", k, f"{len(misses)} / {len(answerable)}"]
                    + [counts.get(c, 0) for c in order])
    return table(["config", "k", "misses / answerable"] + order, rows)


def t_miss_list(s: dict) -> str:
    """Up to 10 individual dev misses per config, each tagged."""
    from eval.failure_analysis import categorise, load_gold

    gold = load_gold()
    rows = []
    for name in config_order(list(s["configs"])):
        path = EVAL_ROOT / "results" / f"{name}.jsonl"
        if not path.exists():
            continue
        records = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
        misses = [
            r for r in records
            if r["split"] == "dev" and r["type"] != "unanswerable" and not r["hit_at_10"]
        ]
        for record in misses[:10]:
            row = gold[record["id"]]
            category, _why = categorise(record, row)
            target = (
                ", ".join(f"{sp['file']}:{sp['start']}-{sp['end']}" for sp in row["gold"])
                or ", ".join(h[:8] for h in row["gold_commits"])
            )
            rows.append([f"`{name}`", f"`{record['id']}`", record["repo"],
                         record["type"], f"**{category}**", f"`{target}`"])
    return table(["config", "id", "repo", "type", "category", "gold"], rows)


TABLES = {
    "setup": lambda s: t_setup(s),
    "miss_categories": lambda s: t_miss_categories(s),
    "miss_list": lambda s: t_miss_list(s),
    "questions": lambda s: t_questions(s),
    "dev_overall": lambda s: t_overall(s, "dev"),
    "dev_by_type": lambda s: t_by(s, "dev", "by_type"),
    "dev_by_repo": lambda s: t_by(s, "dev", "by_repo"),
    "dev_router": lambda s: t_router(s, "dev"),
    "router_confusion": lambda s: t_router_confusion(s, "dev"),
    "dev_latency": lambda s: t_latency(s, "dev"),
    "dev_paired": lambda s: t_paired(s, "dev"),
    "scores": lambda s: t_scores(s),
    "abstain": lambda s: t_abstain(s),
    "holdout_overall": lambda s: t_overall(s, "holdout"),
    "holdout_by_type": lambda s: t_by(s, "holdout", "by_type"),
    "holdout_by_repo": lambda s: t_by(s, "holdout", "by_repo"),
    "holdout_router": lambda s: t_router(s, "holdout"),
    "holdout_latency": lambda s: t_latency(s, "holdout"),
    "holdout_paired": lambda s: t_paired(s, "holdout"),
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--inject", action="store_true",
                        help="rewrite REPORT.md between TABLE markers")
    args = parser.parse_args()

    summary = json.loads(SUMMARY.read_text(encoding="utf-8"))

    if not args.inject:
        for name, render in TABLES.items():
            print(f"\n<!-- TABLE:{name} -->")
            print(render(summary))
        return 0

    text = REPORT.read_text(encoding="utf-8")
    injected = 0
    for name, render in TABLES.items():
        pattern = re.compile(
            rf"(<!-- TABLE:{re.escape(name)} -->).*?(<!-- /TABLE:{re.escape(name)} -->)",
            re.DOTALL,
        )
        if not pattern.search(text):
            continue
        text = pattern.sub(
            lambda m: f"{m.group(1)}\n{render(summary)}\n{m.group(2)}", text
        )
        injected += 1
    REPORT.write_text(text, encoding="utf-8")
    print(f"injected {injected} tables into {REPORT.name}")
    return 0


if __name__ == "__main__":
    _sys.exit(main())
