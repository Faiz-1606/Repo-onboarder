"""Build the seeded-bug dataset from real commits in the pinned repos.

  python eval/reviewer/build_dataset.py

Walks recent commits in each pinned repo, finds a commit that changed exactly
one source file in a reviewable way, picks one changed unit, and injects one
bug into it. Bug types are assigned round-robin so no type is starved, and the
search moves on when a mutator does not apply rather than forcing a bad
injection.

Determinism: commits are walked in `git log` order from the pinned commit, and
bug types are assigned by position, so a rerun produces the same dataset. There
is no RNG anywhere in here on purpose - a reseeded dataset would silently
invalidate a committed holdout.

The dev/holdout split is by position within each repo, stratified so both
splits carry every bug type they can and both carry clean cases.
"""

from __future__ import annotations

# Running this as a script puts eval/reviewer/ on sys.path, not the project root.
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))

import argparse
import json
import subprocess
from collections import Counter

from chunkers.repo import LANGUAGE_BY_SUFFIX
from eval.reviewer.dataset import (
    EVAL_ROOT,
    REPOS_DIR,
    Case,
    git_show,
    make_diff,
    save_cases,
)
from eval.reviewer.inject import BUG_TYPES, apply_mutation
from reviewer.diff import changed_units, parse_diff

# Commits are scanned from each repo's pinned HEAD backwards.
REPOS = ("requests", "flask", "fastapi", "hono")
SCAN_COMMITS = 400

TARGET_BUGGED = 40
TARGET_CLEAN = 12

# Floor per bug type, enforced by the top-up pass. Chosen so that after a
# 50/50 dev/holdout split every type has at least three cases on each side.
MIN_PER_BUG_TYPE = 8
TOPUP_SCAN_COMMITS = 900


def pinned_commit(repo: str) -> str | None:
    data = json.loads((EVAL_ROOT.parent / "repos.json").read_text(encoding="utf-8"))
    for entry in data["repos"]:
        if entry["name"] == repo:
            return entry["commit"]
    return None


def commit_list(repo: str, start: str, limit: int) -> list[str]:
    try:
        result = subprocess.run(
            ["git", "-C", str(REPOS_DIR / repo), "log", f"-n{limit}",
             "--format=%H", "--no-merges", start],
            capture_output=True, text=True, timeout=120, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return result.stdout.split() if result.returncode == 0 else []


def changed_source_files(repo: str, commit: str) -> list[str]:
    """Source files this commit changed, excluding tests and huge files."""
    try:
        result = subprocess.run(
            ["git", "-C", str(REPOS_DIR / repo), "show", "--name-only",
             "--format=", commit],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []

    files = []
    for path in result.stdout.splitlines():
        path = path.strip()
        if not path:
            continue
        suffix = "." + path.rsplit(".", 1)[-1] if "." in path else ""
        if suffix.lower() not in LANGUAGE_BY_SUFFIX:
            continue
        low = path.lower()
        # The unit under review should be library code. A seeded bug inside a
        # test file is a different and much less interesting question.
        if "test" in low or "/docs" in low or low.startswith("docs"):
            continue
        files.append(path)
    return files


def candidate_units(repo: str, commit: str, path: str):
    """The units this commit changed in `path`, with the head content."""
    base = git_show(repo, f"{commit}^", path)
    head = git_show(repo, commit, path)
    if base is None or head is None:
        return None, None, []

    diff_text = make_diff(path, base, head)
    if not diff_text:
        return base, head, []

    file_diffs = parse_diff(diff_text)
    if not file_diffs:
        return base, head, []

    units = changed_units(file_diffs[0], head)
    # A unit needs enough body for a mutator to have something to work on, and
    # little enough that the model can read it.
    units = [u for u in units if 4 <= u.line_count <= 120]
    return base, head, units


def build() -> tuple[list[Case], dict]:
    cases: list[Case] = []
    stats = {
        "commits_scanned": 0,
        "commits_usable": 0,
        "injection_attempts": 0,
        "injection_failures": 0,
        "per_repo": {},
    }

    # Round-robin the bug types so none is starved, and interleave repos so a
    # split is not dominated by whichever repo happened to scan first.
    bug_cursor = 0
    bugged_target_per_repo = TARGET_BUGGED // len(REPOS) + 1
    clean_target_per_repo = TARGET_CLEAN // len(REPOS) + 1

    for repo in REPOS:
        pinned = pinned_commit(repo)
        if pinned is None or not (REPOS_DIR / repo / ".git").exists():
            stats["per_repo"][repo] = {"error": "clone or pin missing"}
            continue

        bugged_here = clean_here = 0
        commits = commit_list(repo, pinned, SCAN_COMMITS)

        for commit in commits:
            if bugged_here >= bugged_target_per_repo and clean_here >= clean_target_per_repo:
                break
            stats["commits_scanned"] += 1

            files = changed_source_files(repo, commit)
            if len(files) != 1:
                # One changed file keeps the PR small enough for a 3B model and
                # keeps the gold location unambiguous.
                continue
            path = files[0]
            suffix = "." + path.rsplit(".", 1)[-1]
            language = LANGUAGE_BY_SUFFIX.get(suffix.lower())
            if language is None:
                continue

            base, head, units = candidate_units(repo, commit, path)
            if not units:
                continue
            stats["commits_usable"] += 1

            if bugged_here < bugged_target_per_repo:
                injected = False
                # Try each bug type starting from the cursor, and each changed
                # unit, until one applies. Cursor advances regardless so the
                # type distribution does not collapse onto whichever type is
                # easiest to inject.
                for offset in range(len(BUG_TYPES)):
                    bug_type = BUG_TYPES[(bug_cursor + offset) % len(BUG_TYPES)]
                    for unit in units:
                        stats["injection_attempts"] += 1
                        mutation = apply_mutation(bug_type, unit.source, language)
                        if mutation is None:
                            stats["injection_failures"] += 1
                            continue
                        gold_start = unit.start_line + mutation.start_line - 1
                        gold_end = unit.start_line + mutation.end_line - 1
                        cases.append(Case(
                            id=f"{repo[:2]}-{len(cases):03d}-{bug_type}",
                            repo=repo, commit=commit, file=path, language=language,
                            unit_name=unit.name,
                            unit_start=unit.start_line, unit_end=unit.end_line,
                            bug_type=bug_type,
                            bug_description=mutation.description,
                            mutated_unit_source=mutation.source,
                            gold_start=gold_start, gold_end=gold_end,
                        ))
                        bugged_here += 1
                        bug_cursor = (bug_cursor + offset + 1) % len(BUG_TYPES)
                        injected = True
                        break
                    if injected:
                        break
                if injected:
                    continue

            if clean_here < clean_target_per_repo:
                unit = units[0]
                cases.append(Case(
                    id=f"{repo[:2]}-{len(cases):03d}-clean",
                    repo=repo, commit=commit, file=path, language=language,
                    unit_name=unit.name,
                    unit_start=unit.start_line, unit_end=unit.end_line,
                ))
                clean_here += 1

        stats["per_repo"][repo] = {"bugged": bugged_here, "clean": clean_here,
                                   "commits_available": len(commits)}

    # --- top-up pass ------------------------------------------------------
    #
    # The round-robin balances *attempts*, not outcomes, so a type whose
    # mutator rarely applies ends up thin. signature_change is the one that
    # matters most here: it is the only bug type whose defect exists purely in
    # relation to callers, so it is what the caller-context question turns on.
    # A split with two of them could not answer that, so under-filled types get
    # a dedicated scan.
    used = {(c.repo, c.commit) for c in cases}
    counts = Counter(c.bug_type for c in cases if c.bug_type)

    for type_index, bug_type in enumerate(BUG_TYPES):
        # Rotate which repo is drawn from first, so the top-up does not drain
        # whichever repo happens to be listed first and skew the corpus.
        rotated = REPOS[type_index % len(REPOS):] + REPOS[: type_index % len(REPOS)]
        for repo in rotated:
            if counts[bug_type] >= MIN_PER_BUG_TYPE:
                break
            pinned = pinned_commit(repo)
            if pinned is None or not (REPOS_DIR / repo / ".git").exists():
                continue
            for commit in commit_list(repo, pinned, TOPUP_SCAN_COMMITS):
                if counts[bug_type] >= MIN_PER_BUG_TYPE:
                    break
                if (repo, commit) in used:
                    continue
                files = changed_source_files(repo, commit)
                if len(files) != 1:
                    continue
                path = files[0]
                suffix = "." + path.rsplit(".", 1)[-1]
                language = LANGUAGE_BY_SUFFIX.get(suffix.lower())
                if language is None:
                    continue
                _base, _head, units = candidate_units(repo, commit, path)
                for unit in units:
                    stats["injection_attempts"] += 1
                    mutation = apply_mutation(bug_type, unit.source, language)
                    if mutation is None:
                        stats["injection_failures"] += 1
                        continue
                    cases.append(Case(
                        id=f"{repo[:2]}-{len(cases):03d}-{bug_type}",
                        repo=repo, commit=commit, file=path, language=language,
                        unit_name=unit.name,
                        unit_start=unit.start_line, unit_end=unit.end_line,
                        bug_type=bug_type,
                        bug_description=mutation.description,
                        mutated_unit_source=mutation.source,
                        gold_start=unit.start_line + mutation.start_line - 1,
                        gold_end=unit.start_line + mutation.end_line - 1,
                    ))
                    counts[bug_type] += 1
                    used.add((repo, commit))
                    stats["topped_up"] = stats.get("topped_up", 0) + 1
                    break

    return cases, stats


def assign_splits(cases: list[Case]) -> None:
    """Stratify dev/holdout by (bug_type, repo), alternating within each group.

    Alternating inside a stratum rather than slicing the list keeps both splits
    carrying every bug type that has at least two cases, which matters because
    the brief asks specifically about signature-change performance and a split
    with no signature cases could not answer that.
    """
    groups: dict[tuple[str, str], list[Case]] = {}
    for case in cases:
        groups.setdefault((case.bug_type or "clean", case.repo), []).append(case)

    for key in sorted(groups):
        for index, case in enumerate(groups[key]):
            case.split = "dev" if index % 2 == 0 else "holdout"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(EVAL_ROOT / "cases.jsonl"))
    args = parser.parse_args()

    cases, stats = build()
    assign_splits(cases)

    out = _Path(args.out)
    save_cases(cases, out)

    bugged = [c for c in cases if not c.is_clean]
    clean = [c for c in cases if c.is_clean]
    print(f"wrote {out.relative_to(EVAL_ROOT.parent.parent)} with {len(cases)} cases")
    print(f"  bugged {len(bugged)}, clean {len(clean)}")
    print(f"  by bug type : {dict(Counter(c.bug_type or 'clean' for c in cases))}")
    print(f"  by repo     : {dict(Counter(c.repo for c in cases))}")
    print(f"  by split    : {dict(Counter(c.split for c in cases))}")
    print(f"  by language : {dict(Counter(c.language for c in cases))}")
    print()
    print(f"  commits scanned {stats['commits_scanned']}, usable {stats['commits_usable']}")
    print(f"  injection attempts {stats['injection_attempts']}, "
          f"failures {stats['injection_failures']}")
    for repo, info in stats["per_repo"].items():
        print(f"    {repo:9} {info}")
    return 0


if __name__ == "__main__":
    _sys.exit(main())
