"""How a review comment is judged to have found a seeded bug.

Kept in its own module because two separate things depend on the tolerance and
they must not drift apart:

  * `validate_cases.py` uses it to assert a seeded bug is findable at all - the
    gold range has to be within reach of a line the diff actually touched.
  * `run_reviewer_eval.py` uses it to decide whether a comment caught the bug.

If the validator were stricter than the matcher, sound cases would be thrown
away; if it were looser, cases would be kept that no comment could ever match.
"""

from __future__ import annotations

# A comment counts as pointing at the bug when its line is within this many
# lines of the gold range. From the brief.
MATCH_TOLERANCE_LINES = 3


def points_at(comment_line: int, gold_start: int, gold_end: int,
              tolerance: int = MATCH_TOLERANCE_LINES) -> bool:
    """Is `comment_line` within `tolerance` lines of the gold range?"""
    return (gold_start - tolerance) <= comment_line <= (gold_end + tolerance)


def within_tolerance_of_any(line: int, candidates, tolerance: int = MATCH_TOLERANCE_LINES) -> bool:
    """Is `line` within `tolerance` of any line in `candidates`?"""
    return any(abs(line - other) <= tolerance for other in candidates)
