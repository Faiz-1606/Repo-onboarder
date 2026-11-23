"""Validate the seeded-bug dataset. Run before anything is scored against it.

Six checks, each of which would otherwise produce a quietly meaningless number:

1. **Materialises.** The pinned clone must still contain the commit and file.
   A case that cannot be rebuilt is not a case.
2. **The bug is actually there.** The materialised head must differ from the
   real head, and the difference must fall inside the recorded gold range. If
   the gold range points somewhere the injection did not touch, every config
   is scored against a location with no bug in it.
3. **The bug is visible in the diff.** The gold lines must appear among the
   diff's touched lines. A bug outside the diff is one no reviewer could be
   expected to find, so scoring it would measure nothing but luck.
4. **Still parses.** Python heads are re-parsed. A syntax error makes the bug
   trivially findable for the wrong reason.
5. **Clean cases are clean.** A clean case's materialised head must be byte
   identical to the real head, or the false-positive measurement is corrupt.
6. **The unit is reviewable.** The changed unit must still map from the diff,
   because that is what the pipeline feeds the agents.

  python eval/reviewer/validate_cases.py [cases.jsonl]
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))

import ast
from collections import Counter

from eval.reviewer.dataset import EVAL_ROOT, Case, git_show, load_cases, materialise
from eval.reviewer.matching import MATCH_TOLERANCE_LINES, within_tolerance_of_any
from reviewer.diff import changed_units, parse_diff


def validate(case: Case) -> list[str]:
    """Problems with one case. Empty list means it is sound."""
    problems: list[str] = []

    material = materialise(case)
    if material is None:
        return [f"{case.id}: does not materialise (clone, commit or file missing)"]

    real_head = git_show(case.repo, case.commit, case.file)
    if real_head is None:
        return [f"{case.id}: real head unavailable"]

    head_lines = material.head_content.splitlines()

    if case.is_clean:
        if material.head_content != real_head:
            problems.append(f"{case.id}: CLEAN case differs from the real head")
    else:
        # 2. The injection landed, and inside the gold range.
        if material.head_content == real_head:
            problems.append(f"{case.id}: bugged case is identical to the real head")
        if case.gold_start is None or case.gold_end is None:
            problems.append(f"{case.id}: bugged case has no gold range")
        elif case.gold_start > len(head_lines):
            # A gold line past the end of the file. This slipped through for
            # two holdout cases: a `raise` on the last line of
            # src/flask/__init__.py was deleted, the file became 58 lines, and
            # the gold stayed at 59. The window check below could not see it
            # because `hi` is clamped to the file length, so the window came
            # out EMPTY and an empty window matched nothing and reported
            # nothing. Checked explicitly now, before any window arithmetic.
            problems.append(
                f"{case.id}: gold line {case.gold_start} is past the end of "
                f"{case.file} ({len(head_lines)} lines)"
            )
        else:
            real_lines = real_head.splitlines()
            lo = max(0, case.gold_start - 1)
            hi = min(len(head_lines), case.gold_end)
            window = head_lines[lo:hi]
            if not window:
                problems.append(
                    f"{case.id}: gold range {case.gold_start}-{case.gold_end} "
                    f"selects no lines of {case.file}"
                )
            # The same window in the real head, allowing for the line shift a
            # deletion-style injection introduces.
            shift = len(head_lines) - len(real_lines)
            real_window = real_lines[max(0, lo - max(0, -shift)):hi - min(0, shift)]
            if window == real_window:
                problems.append(
                    f"{case.id}: gold range {case.gold_start}-{case.gold_end} "
                    f"is unchanged from the real head"
                )

            # 3. Visible in the diff, judged by the SAME tolerance the
            # matcher uses. A stricter check here would discard cases that a
            # comment could legitimately match; a looser one would keep cases
            # no comment could ever match.
            file_diffs = parse_diff(material.diff_text)
            touched = set(file_diffs[0].touched_lines) if file_diffs else set()
            gold_lines = range(case.gold_start, case.gold_end + 1)
            if not any(within_tolerance_of_any(g, touched) for g in gold_lines):
                nearest = min(
                    (abs(t - case.gold_start) for t in touched), default=-1
                )
                problems.append(
                    f"{case.id}: gold {case.gold_start}-{case.gold_end} is more than "
                    f"{MATCH_TOLERANCE_LINES} lines from any touched line "
                    f"(nearest is {nearest} away)"
                )

    # 4. Still parses.
    if case.language == "python":
        try:
            ast.parse(material.head_content)
        except (SyntaxError, ValueError) as exc:
            problems.append(f"{case.id}: materialised head does not parse ({exc.__class__.__name__})")

    # 6. A reviewable unit still maps.
    file_diffs = parse_diff(material.diff_text)
    if not file_diffs:
        problems.append(f"{case.id}: diff does not parse")
    else:
        units = changed_units(file_diffs[0], material.head_content)
        if not units:
            problems.append(f"{case.id}: no changed unit maps from the diff")

    return problems


def main() -> int:
    path = _Path(_sys.argv[1]) if len(_sys.argv) > 1 else EVAL_ROOT / "cases.jsonl"
    cases = load_cases(path)

    all_problems: list[str] = []
    sound: list[Case] = []
    for case in cases:
        problems = validate(case)
        if problems:
            all_problems.extend(problems)
        else:
            sound.append(case)

    print(f"cases file: {path.name}")
    print(f"  {len(cases)} cases, {len(sound)} sound, {len(cases) - len(sound)} with problems")
    print(f"  by bug type : {dict(Counter(c.bug_type or 'clean' for c in cases))}")
    print(f"  by split    : {dict(Counter(c.split for c in cases))}")
    print(f"  by language : {dict(Counter(c.language for c in cases))}")
    print()

    if all_problems:
        print(f"PROBLEMS ({len(all_problems)}):")
        for problem in all_problems[:40]:
            print(f"  - {problem}")
        if len(all_problems) > 40:
            print(f"  ... and {len(all_problems) - 40} more")
        return 1

    print("all cases materialise, every gold range contains its injected bug,")
    print("every bug is visible in its diff, and every head still parses")
    return 0


if __name__ == "__main__":
    _sys.exit(main())
