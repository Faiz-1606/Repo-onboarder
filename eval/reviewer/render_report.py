"""Render eval/reviewer/results/summary-<split>.json into markdown tables.

Same contract as the retrieval eval's renderer: every number in REPORT.md comes
from here rather than being retyped, and `--inject` rewrites the report between
marker pairs like

    <!-- RTABLE:holdout_headline -->
    <!-- /RTABLE:holdout_headline -->

  python eval/reviewer/render_report.py --split holdout
  python eval/reviewer/render_report.py --split holdout --inject
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))

import argparse
import json
import re

EVAL_ROOT = _Path(__file__).resolve().parent
RESULTS_DIR = EVAL_ROOT / "results"
REPORT = EVAL_ROOT / "REPORT.md"
# The README carries the headline table too, and it must come from here rather
# than being copied across by hand - a table retyped once is a table that goes
# stale on the next run.
README = EVAL_ROOT.parents[1] / "README.md"
INJECT_TARGETS = (REPORT, README)

CONFIG_ORDER = (
    "A-single-diff",
    "B-single-context",
    "C-multi-context",
    "D-multi-no-critic",
    "E-multi-no-callers",
)

# Printed in the order the brief lists them, so signature_change is not buried.
BUG_ORDER = (
    "signature_change",
    "removed_null_check",
    "off_by_one",
    "swapped_arguments",
    "wrong_comparison_operator",
    "wrong_variable",
    "deleted_error_handling",
)


def table(headers: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(str(h) for h in headers) + " |",
           "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        out.append("| " + " | ".join(str(c) for c in row) + " |")
    return "\n".join(out)


def pct(value) -> str:
    return "-" if value is None else f"{100 * value:.1f}%"


def ordered(summary: dict) -> list[str]:
    present = list(summary["configs"])
    head = [c for c in CONFIG_ORDER if c in present]
    return head + [c for c in present if c not in head]


def t_headline(s: dict) -> str:
    rows = []
    for name in ordered(s):
        c = s["configs"][name]
        rows.append([
            f"`{name}`",
            f"{c['bugs_caught']}/{c['n_bugged']}",
            pct(c["recall"]),
            f"{c['fp_per_clean_pr']:.2f}",
            f"{c['fp_per_bugged_pr']:.2f}",
            f"{c['llm_calls_per_pr']:.2f}",
            f"{c['tokens_per_pr']:,.0f}",
            f"{c['latency_p50_s']:.1f}",
        ])
    return table(
        ["config", "caught", "recall", "FP / clean PR", "FP / bugged PR",
         "calls / PR", "tokens / PR", "p50 s"],
        rows,
    )


def t_by_bug_type(s: dict) -> str:
    present = []
    for name in ordered(s):
        present.extend(s["configs"][name]["by_bug_type"])
    groups = [b for b in BUG_ORDER if b in set(present)]
    groups += sorted(set(present) - set(groups))

    rows = []
    for name in ordered(s):
        by_type = s["configs"][name]["by_bug_type"]
        row = [f"`{name}`"]
        for group in groups:
            cell = by_type.get(group)
            row.append("-" if not cell else f"{cell['caught']}/{cell['n']}")
        rows.append(row)
    return table(["config"] + [g.replace("_", " ") for g in groups], rows)


def t_by_language(s: dict) -> str:
    present = []
    for name in ordered(s):
        present.extend(s["configs"][name]["by_language"])
    groups = sorted(set(present))
    rows = []
    for name in ordered(s):
        by_lang = s["configs"][name]["by_language"]
        row = [f"`{name}`"]
        for group in groups:
            cell = by_lang.get(group)
            row.append("-" if not cell else f"{pct(cell['recall'])} (n={cell['n']})")
        rows.append(row)
    return table(["config"] + groups, rows)


def t_cost(s: dict) -> str:
    rows = []
    for name in ordered(s):
        c = s["configs"][name]
        rows.append([
            f"`{name}`",
            f"{c['llm_calls_per_pr']:.2f}",
            f"{c['live_calls_per_pr']:.2f}",
            f"{c['tokens_per_pr']:,.0f}",
            f"{c['latency_p50_s']:.1f}",
            f"{c['latency_p95_s']:.1f}",
            f"{c['comments_per_pr']:.2f}",
        ])
    return table(
        ["config", "calls / PR", "live calls / PR", "tokens / PR",
         "p50 s", "p95 s", "comments / PR"],
        rows,
    )


def t_false_positives(s: dict) -> str:
    rows = []
    for name in ordered(s):
        c = s["configs"][name]
        rows.append([
            f"`{name}`",
            c["n_clean"],
            f"{c['fp_per_clean_pr']:.2f}",
            f"{c['clean_prs_with_zero_comments']}/{c['n_clean']}",
            f"{c['fp_per_bugged_pr']:.2f}",
            c["located_but_wrong_bug_total"],
        ])
    return table(
        ["config", "clean PRs", "FP / clean PR", "clean PRs with no comment",
         "FP / bugged PR", "right line, wrong bug"],
        rows,
    )


def t_paired(s: dict) -> str:
    rows = []
    for label, counts in s["paired"].items():
        a, b = label.split(" vs ")
        rows.append([
            f"`{a}` vs `{b}`",
            counts["wins"], counts["losses"], counts["both"], counts["neither"],
        ])
    return table(
        ["comparison (A vs B)", "A only", "B only", "both", "neither"], rows
    )


def t_output_contract(s: dict) -> str:
    """How often the agents produced output the harness could read.

    Reported separately from recall because the two failure modes are
    different things: a model that finds no bug has reviewed the code, and a
    model whose JSON will not parse has not been read.
    """
    rows = []
    for name in ordered(s):
        c = s["configs"][name]
        rows.append([
            f"`{name}`",
            f"{c.get('cases_needing_salvage', 0)}/{c['n_cases']}",
            c.get("agent_runs_needing_salvage", 0),
            f"{c['cases_with_errors']}/{c['n_cases']}",
            c["cases_with_no_units"],
            c.get("n_unmeasured", 0),
        ])
    return table(
        ["config", "PRs needing salvage", "agent calls salvaged",
         "PRs with any error", "PRs with no mapped unit", "unmeasured"],
        rows,
    )


def t_setup(s: dict) -> str:
    counts = s["case_counts"]
    backend = s["backend"]
    rows = [
        ["model", f"`{backend['model']}`"],
        ["endpoint", backend["base_url"]],
        ["temperature", backend["temperature"]],
        ["completion cap", backend.get("max_tokens", "(not recorded)")],
        ["reasoning effort", backend.get("reasoning_effort", "(not recorded)")],
        ["throttle", f"{backend['min_call_interval_s']}s between live calls"],
        ["split", s["split"]],
        ["cases", f"{counts['total']} ({counts['bugged']} bugged, {counts['clean']} clean)"],
        ["match rule", f"+/-{s['match_tolerance_lines']} lines plus an LLM judge"],
        ["by bug type", ", ".join(f"{k}: {v}" for k, v in sorted(counts["by_bug_type"].items()))],
        ["by repo", ", ".join(f"{k}: {v}" for k, v in sorted(counts["by_repo"].items()))],
        ["by language", ", ".join(f"{k}: {v}" for k, v in sorted(counts["by_language"].items()))],
    ]
    return table(["", ""], rows)


TABLES = {
    "setup": t_setup,
    "headline": t_headline,
    "by_bug_type": t_by_bug_type,
    "by_language": t_by_language,
    "cost": t_cost,
    "false_positives": t_false_positives,
    "paired": t_paired,
    "output_contract": t_output_contract,
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", default="holdout")
    parser.add_argument("--inject", action="store_true")
    args = parser.parse_args()

    path = RESULTS_DIR / f"summary-{args.split}.json"
    if not path.exists():
        print(f"no summary at {path}; run the eval first")
        return 2
    summary = json.loads(path.read_text(encoding="utf-8"))

    if not args.inject:
        for name, render in TABLES.items():
            print(f"\n<!-- RTABLE:{args.split}_{name} -->")
            print(render(summary))
        return 0

    total = 0
    for target in INJECT_TARGETS:
        if not target.exists():
            continue
        text = target.read_text(encoding="utf-8")
        injected = 0
        for name, render in TABLES.items():
            key = f"{args.split}_{name}"
            pattern = re.compile(
                rf"(<!-- RTABLE:{re.escape(key)} -->)"
                rf".*?(<!-- /RTABLE:{re.escape(key)} -->)",
                re.DOTALL,
            )
            if not pattern.search(text):
                continue
            text = pattern.sub(
                lambda m: f"{m.group(1)}\n{render(summary)}\n{m.group(2)}", text
            )
            injected += 1
        target.write_text(text, encoding="utf-8")
        print(f"{target.name}: injected {injected} tables for split={args.split}")
        total += injected
    if total == 0:
        print("no markers matched - nothing was written")
        return 1
    return 0


if __name__ == "__main__":
    _sys.exit(main())
