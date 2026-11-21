"""Render eval/results/fixes/summary.json into markdown tables.

Same contract as render_report.py: every number in the report comes from here
rather than being retyped, and `--inject` rewrites REPORT.md between marker
pairs like

    <!-- FTABLE:holdout2_overall -->
    <!-- /FTABLE:holdout2_overall -->

  python eval/render_fixes.py            # print every table
  python eval/render_fixes.py --inject   # rewrite REPORT.md in place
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

from eval.render_report import num, pct, table

EVAL_ROOT = Path(__file__).resolve().parent
SUMMARY = EVAL_ROOT / "results" / "fixes" / "summary.json"
REPORT = EVAL_ROOT / "REPORT.md"

SPLITS = ("dev", "holdout", "holdout2")
SPLIT_LABEL = {
    "dev": "dev",
    "holdout": "holdout (seen)",
    "holdout2": "holdout2 (fresh)",
}


def order(names: list[str]) -> list[str]:
    head = [n for n in ("baseline", "exclude") if n in names]
    mid = sorted(n for n in names if n.startswith("downrank"))
    tail = [n for n in names if n not in head and n not in mid]
    return head + mid + tail


def t_corpus(s: dict) -> str:
    rows = []
    for repo, variants in sorted(s["corpus"].items()):
        full = variants.get("full", {})
        lib = variants.get("library-only", {})
        if not full or not lib:
            continue
        dropped = full["code_chunks"] - lib["code_chunks"]
        rows.append([
            repo,
            full["code_chunks"],
            lib["code_chunks"],
            f"{100 * dropped / full['code_chunks']:.1f}%",
            f"{full['index_seconds']:.0f}s" if full.get("index_seconds") else "cached",
            f"{lib['index_seconds']:.0f}s" if lib.get("index_seconds") else "cached",
        ])
    return table(
        ["repo", "code chunks (full)", "code chunks (library only)",
         "dropped", "index time (full)", "index time (library only)"],
        rows,
    )


def _overall(s: dict, split: str) -> str:
    rows = []
    for name in order(list(s["configs"])):
        block = s["configs"][name].get(split)
        if not block:
            continue
        m = block["overall"]
        rows.append([f"`{name}`", m["n"], pct(m["hit_at_1"]), pct(m["hit_at_5"]),
                     pct(m["hit_at_10"]), num(m["mrr"])])
    return table(["config", "n", "hit@1", "hit@5", "hit@10", "MRR"], rows)


def _delta(s: dict, split: str) -> str:
    """Every config as a delta against the baseline on the same questions."""
    base = s["configs"].get("baseline", {}).get(split)
    if not base:
        return "_no baseline for this split_"
    b = base["overall"]
    rows = []
    for name in order(list(s["configs"])):
        if name == "baseline":
            continue
        block = s["configs"][name].get(split)
        if not block:
            continue
        m = block["overall"]
        rows.append([
            f"`{name}`",
            f"{100 * (m['hit_at_1'] - b['hit_at_1']):+.1f} pp",
            f"{100 * (m['hit_at_5'] - b['hit_at_5']):+.1f} pp",
            f"{100 * (m['hit_at_10'] - b['hit_at_10']):+.1f} pp",
            f"{m['mrr'] - b['mrr']:+.3f}",
        ])
    return table(["config vs baseline", "hit@1", "hit@5", "hit@10", "MRR"], rows)


def _by_type(s: dict, split: str) -> str:
    groups: list[str] = []
    for name in s["configs"]:
        block = s["configs"][name].get(split)
        if block:
            groups.extend(block["by_type"])
    ordered = [g for g in ("commit", "identifier", "nl") if g in set(groups)]
    rows = []
    for name in order(list(s["configs"])):
        block = s["configs"][name].get(split)
        if not block:
            continue
        row = [f"`{name}`"]
        for group in ordered:
            m = block["by_type"].get(group)
            row.append("-" if not m or not m.get("n")
                       else f"{pct(m['hit_at_5'])} / {num(m['mrr'], 2)}")
        rows.append(row)
    return table(["config"] + [f"{g} (hit@5 / MRR)" for g in ordered], rows)


def _paired(s: dict, split: str) -> str:
    rows = []
    for label, counts in sorted(s["paired"].items()):
        if not label.endswith(f"[{split}]"):
            continue
        rows.append([label.rsplit(" [", 1)[0], counts["wins"], counts["losses"], counts["ties"]])
    return table(["comparison (A vs B)", "A wins", "B wins", "ties"], rows) if rows else "_no data_"


def t_latency(s: dict) -> str:
    rows = []
    for name in order(list(s["configs"])):
        cells = [f"`{name}`"]
        for split in SPLITS:
            block = s["configs"][name].get(split)
            cells.append("-" if not block else f"{block['latency']['p50_ms']:.0f} / "
                                               f"{block['latency']['p95_ms']:.0f}")
        rows.append(cells)
    return table(["config"] + [f"{SPLIT_LABEL[s_]} p50/p95 ms" for s_ in SPLITS], rows)


def t_expansion(s: dict) -> str:
    rows = []
    for name in order(list(s["configs"])):
        for split in SPLITS:
            block = s["configs"][name].get(split)
            if not block:
                continue
            e = block["expansion"]
            rows.append([
                f"`{name}`", SPLIT_LABEL[split], e["n_answerable"],
                e["total_expanded_chunks"], e["expansion_contained_gold"],
                e["expansion_rescued_question"],
            ])
    return table(
        ["config", "split", "answerable", "chunks added by expansion",
         "contained the gold span", "rescued a question nothing else hit"],
        rows,
    )


def _abstain_dist(s: dict, field: str) -> str:
    # The distributions are a property of the retrieval config, so show them
    # for the winning config plus the baseline for contrast.
    rows = []
    for name in order(list(s["configs"])):
        dist = s["configs"][name].get("abstention", {}).get("distributions", {}).get(field)
        if not dist:
            continue
        for split in SPLITS:
            block = dist.get(split)
            if not block or not block.get("answerable") or not block.get("unanswerable"):
                continue
            a, u = block["answerable"], block["unanswerable"]
            rows.append([
                f"`{name}`", SPLIT_LABEL[split],
                f"{num(a['min'])} / {num(a['median'])} / {num(a['max'])}",
                f"{num(u['min'])} / {num(u['median'])} / {num(u['max'])}",
                "overlaps" if u["max"] >= a["min"] else "separated",
            ])
    return table(
        ["config", "split", "answerable min/med/max",
         "unanswerable min/med/max", "separable?"],
        rows,
    )


def t_abstain_scores(s: dict) -> str:
    return _abstain_dist(s, "top1_score")


def t_abstain_margins(s: dict) -> str:
    return _abstain_dist(s, "margin")


def t_abstain_rerank(s: dict) -> str:
    return _abstain_dist(s, "best_rerank_logit")


def t_abstain_rules(s: dict) -> str:
    """Each rule fitted on dev, then applied unchanged to both holdouts."""
    rows = []
    for name in order(list(s["configs"])):
        rules = s["configs"][name].get("abstention", {}).get("rules", {})
        for rule, entry in rules.items():
            fitted = entry.get("fitted_on_dev") or {}
            threshold = fitted.get("threshold")
            for split in SPLITS:
                applied = entry["applied"].get(split)
                if not applied:
                    continue
                rows.append([
                    f"`{name}`", rule,
                    "-" if threshold is None else num(threshold, 3),
                    SPLIT_LABEL[split],
                    pct(applied["precision"]), pct(applied["recall"]),
                    num(applied["f1"], 2),
                    f"{applied['n_abstained']}/{applied['n_questions']}",
                ])
    return table(
        ["config", "rule", "threshold (dev)", "split",
         "precision", "recall", "F1", "abstained"],
        rows,
    )


TABLES: dict[str, object] = {
    "fx_corpus": t_corpus,
    "fx_latency": t_latency,
    "fx_expansion": t_expansion,
    "fx_abstain_scores": t_abstain_scores,
    "fx_abstain_margins": t_abstain_margins,
    "fx_abstain_rerank": t_abstain_rerank,
    "fx_abstain_rules": t_abstain_rules,
}
for _split in SPLITS:
    TABLES[f"fx_{_split}_overall"] = (lambda sp: lambda s: _overall(s, sp))(_split)
    TABLES[f"fx_{_split}_delta"] = (lambda sp: lambda s: _delta(s, sp))(_split)
    TABLES[f"fx_{_split}_by_type"] = (lambda sp: lambda s: _by_type(s, sp))(_split)
    TABLES[f"fx_{_split}_paired"] = (lambda sp: lambda s: _paired(s, sp))(_split)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--inject", action="store_true")
    args = parser.parse_args()

    summary = json.loads(SUMMARY.read_text(encoding="utf-8"))

    if not args.inject:
        for name, render in TABLES.items():
            print(f"\n<!-- FTABLE:{name} -->")
            print(render(summary))
        return 0

    text = REPORT.read_text(encoding="utf-8")
    injected = 0
    for name, render in TABLES.items():
        pattern = re.compile(
            rf"(<!-- FTABLE:{re.escape(name)} -->).*?(<!-- /FTABLE:{re.escape(name)} -->)",
            re.DOTALL,
        )
        if not pattern.search(text):
            continue
        text = pattern.sub(lambda m: f"{m.group(1)}\n{render(summary)}\n{m.group(2)}", text)
        injected += 1
    REPORT.write_text(text, encoding="utf-8")
    print(f"injected {injected} fix tables into {REPORT.name}")
    return 0


if __name__ == "__main__":
    _sys.exit(main())
