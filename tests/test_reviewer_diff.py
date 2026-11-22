"""Diff parsing and hunk-to-unit mapping.

This is the deterministic half of the reviewer, so it is the half that can be
pinned properly. Diffs are generated from base/head content with difflib rather
than hand-written, because a hand-written diff's line numbers drift out of
agreement with its own content - which happened while building this and cost a
confusing half hour.
"""

import difflib

import pytest

from reviewer.diff import (
    changed_units,
    chunk_head_source,
    hunks_for_lines,
    parse_diff,
)


def make_diff(path: str, base: str, head: str, context: int = 3) -> str:
    body = "".join(
        difflib.unified_diff(
            base.splitlines(keepends=True), head.splitlines(keepends=True),
            fromfile=f"a/{path}", tofile=f"b/{path}", n=context,
        )
    )
    return f"diff --git a/{path} b/{path}\n{body}"


BASE = '''import os


def helper():
    return 1


def get_user_name(user):
    """Return a display name."""
    if user is None:
        return "anonymous"
    return user.name


class Session:
    def close(self):
        self.open = False
'''

HEAD = '''import os


def helper():
    return 1


def get_user_name(user):
    """Return a display name."""
    return user.name


class Session:
    def close(self):
        self.open = False
        self.flushed = True
'''


# --- parsing --------------------------------------------------------------


def test_parses_the_file_path_from_the_git_header():
    files = parse_diff(make_diff("src/auth.py", BASE, HEAD))

    assert [f.path for f in files] == ["src/auth.py"]


def test_added_lines_are_recorded_in_head_numbering():
    files = parse_diff(make_diff("src/auth.py", BASE, HEAD))

    # `self.flushed = True` is the last line of the head file.
    assert 16 in files[0].touched_lines


def test_a_pure_deletion_still_produces_an_anchor():
    """A removed guard adds no head line, so without an anchor it would map to
    no unit at all - and removed-null-check is one of the seeded bug types."""
    files = parse_diff(make_diff("src/auth.py", BASE, HEAD))
    hunk = files[0].hunks[0]

    assert hunk.deletion_anchors, "a deletion produced no anchor"
    # The anchor lands at the join, inside get_user_name.
    assert any(8 <= line <= 10 for line in hunk.touched_lines)


def test_a_diff_without_a_git_header_is_still_parsed():
    body = "".join(difflib.unified_diff(
        BASE.splitlines(True), HEAD.splitlines(True),
        fromfile="a/src/auth.py", tofile="b/src/auth.py",
    ))

    files = parse_diff(body)

    assert [f.path for f in files] == ["src/auth.py"]


def test_an_empty_diff_yields_no_files():
    assert parse_diff("") == []


def test_metadata_lines_do_not_become_hunks():
    diff = (
        "diff --git a/a.py b/a.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/a.py\n+++ b/a.py\n"
        "@@ -1,1 +1,1 @@\n-x = 1\n+x = 2\n"
    )

    files = parse_diff(diff)

    assert len(files) == 1
    assert len(files[0].hunks) == 1


def test_a_new_file_is_flagged():
    diff = (
        "diff --git a/new.py b/new.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n+++ b/new.py\n"
        "@@ -0,0 +1,2 @@\n+def f():\n+    return 1\n"
    )

    files = parse_diff(diff)

    assert files[0].is_new is True


# --- mapping to units -----------------------------------------------------


def test_a_deleted_guard_maps_to_the_function_that_lost_it():
    file_diff = parse_diff(make_diff("src/auth.py", BASE, HEAD))[0]

    units = changed_units(file_diff, HEAD)

    assert "get_user_name" in {u.name for u in units}


def test_the_smallest_enclosing_unit_wins_over_its_class():
    """A two-line change inside a method must not hand the reviewer the whole
    class, or the prompt is crowded out by code nobody asked about."""
    file_diff = parse_diff(make_diff("src/auth.py", BASE, HEAD))[0]

    units = changed_units(file_diff, HEAD)
    names = {u.name for u in units}

    assert "close" in names
    assert "Session" not in names


def test_units_carry_their_touched_lines():
    file_diff = parse_diff(make_diff("src/auth.py", BASE, HEAD))[0]

    units = {u.name: u for u in changed_units(file_diff, HEAD)}

    assert units["close"].touched_lines == [16]


def test_a_unit_larger_than_the_cap_is_dropped():
    big_base = "def big():\n" + "".join(f"    x = {i}\n" for i in range(500))
    big_head = big_base.replace("x = 0", "x = 99")
    file_diff = parse_diff(make_diff("big.py", big_base, big_head))[0]

    units = changed_units(file_diff, big_head, max_unit_lines=50)

    assert units == []


def test_an_unparseable_language_maps_to_nothing():
    file_diff = parse_diff(make_diff("notes.txt", "a\n", "b\n"))[0]

    assert changed_units(file_diff, "b\n") == []


def test_head_is_parsed_not_the_index():
    """The unit's line numbers must come from the head content handed in.

    If they came from a stale copy they would be off by whatever the diff
    shifted, and every comment would be attached to the wrong line.
    """
    chunks = chunk_head_source("src/auth.py", HEAD)
    by_name = {c.name: c for c in chunks}

    # get_user_name sits at 8-10 in HEAD; in BASE it ran to 12.
    assert (by_name["get_user_name"].start_line,
            by_name["get_user_name"].end_line) == (8, 10)


def test_typescript_is_chunked_through_tree_sitter():
    ts_base = "export function add(a: number, b: number): number {\n  return a + b\n}\n"
    ts_head = "export function add(a: number, b: number): number {\n  return a - b\n}\n"
    file_diff = parse_diff(make_diff("src/math.ts", ts_base, ts_head))[0]

    units = changed_units(file_diff, ts_head)

    assert [u.name for u in units] == ["add"]


# --- hunk text ------------------------------------------------------------


def test_hunks_for_lines_returns_only_the_covering_hunks():
    file_diff = parse_diff(make_diff("src/auth.py", BASE, HEAD, context=1))[0]

    text = hunks_for_lines(file_diff, [16])

    assert "flushed" in text
    assert "anonymous" not in text


def test_hunks_for_lines_with_no_match_is_empty():
    file_diff = parse_diff(make_diff("src/auth.py", BASE, HEAD))[0]

    assert hunks_for_lines(file_diff, [9999]) == ""
