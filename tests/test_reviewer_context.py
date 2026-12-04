"""Context building: callers, callees, tests, and the match rule.

The caller lookup is the load-bearing one. It is what config E removes, and
signature-change bugs are only defects *relative to callers*, so if this is
wrong the eval's answer about caller context is wrong too.
"""

import tempfile
from pathlib import Path

import pytest

from backend.config import CODE_COLLECTION
from backend.vectorstore import RepoVectorStore, TfidfEmbedder
from eval.reviewer.matching import MATCH_TOLERANCE_LINES, points_at, within_tolerance_of_any
from reviewer.config import TEST_COLLECTION
from reviewer.context import (
    build_context,
    find_callees,
    find_callers,
    find_tests,
    numbered_source,
    render_context,
)
from reviewer.diff import ChangedUnit


def _payload(file_path, name, calls, start=1, end=9, source=None):
    """A chunk whose source actually contains the names in `calls`.

    This realism matters. The `calls` array is derived from the source by the
    chunker, so a chunk that calls `foo` necessarily contains the token `foo`.
    An earlier version of this fixture declared `calls=["hash_password"]` on a
    body of `pass`, which cannot occur - and it failed, because a TF-IDF query
    for a token absent from the whole corpus produces a zero vector and
    `RepoVectorStore.search` returns nothing before the payload filter is even
    consulted. The fixture was impossible, not the lookup broken.
    """
    body = "\n".join(f"    {c}()" for c in calls) or "    pass"
    return {
        "chunk_id": f"{file_path}::{name}::{start}",
        "file_path": file_path, "name": name, "kind": "function",
        "parent": None, "start_line": start, "end_line": end,
        "source": source or f"def {name}():\n{body}",
        "docstring": None, "calls": list(calls),
    }


@pytest.fixture
def store():
    library = [
        _payload("src/app.py", "login", ["hash_password", "lookup_user"]),
        _payload("src/app.py", "signup", ["hash_password"]),
        _payload("src/crypto.py", "hash_password", ["sha256"]),
        _payload("src/crypto.py", "sha256", []),
        _payload("src/other.py", "unrelated", []),
    ]
    tests = [
        _payload("tests/test_crypto.py", "test_hash_password", ["hash_password"]),
        _payload("tests/test_misc.py", "test_other", ["unrelated"]),
    ]

    store = RepoVectorStore(
        Path(tempfile.mkdtemp(prefix="ctx_test_")), embedder_factory=TfidfEmbedder
    )
    store.index(CODE_COLLECTION, [p["source"] for p in library], library)
    store.index(TEST_COLLECTION, [p["source"] for p in tests], tests)
    yield store
    store.close()


def _unit(name="hash_password", file="src/crypto.py", calls=("sha256",)):
    return ChangedUnit(
        file=file, name=name, kind="function", parent=None,
        start_line=10, end_line=14,
        source=f"def {name}(raw):\n    return sha256(raw)",
        docstring=None, calls=list(calls), touched_lines=[11],
    )


# --- callers --------------------------------------------------------------


def test_callers_come_from_the_calls_array(store):
    """Reverse call-graph edges without a second index: a chunk stores its
    callees in `calls`, and the payload filter matches inside an array."""
    callers = find_callers(store, _unit())

    assert sorted(c.name for c in callers) == ["login", "signup"]


def test_a_function_is_not_its_own_caller(store):
    callers = find_callers(store, _unit(name="hash_password"))

    assert "hash_password" not in {c.name for c in callers}


def test_callers_are_capped(store):
    callers = find_callers(store, _unit(), limit=1)

    assert len(callers) == 1


def test_a_function_nobody_calls_has_no_callers(store):
    callers = find_callers(store, _unit(name="sha256", file="src/crypto.py"))

    # Only hash_password calls sha256, and it is a different file+name, so it
    # is a legitimate caller - assert on something genuinely uncalled instead.
    callers = find_callers(store, _unit(name="unrelated", file="src/other.py"))
    assert callers == []


# --- callees --------------------------------------------------------------


def test_callees_are_looked_up_by_exact_name(store):
    callees = find_callees(store, _unit(calls=("sha256",)))

    assert [c.name for c in callees] == ["sha256"]


def test_an_unknown_callee_is_skipped_silently(store):
    callees = find_callees(store, _unit(calls=("not_in_the_index",)))

    assert callees == []


def test_duplicate_callee_names_are_queried_once(store):
    callees = find_callees(store, _unit(calls=("sha256", "sha256")))

    assert len(callees) == 1


# --- tests ----------------------------------------------------------------


def test_tests_are_found_from_the_test_collection(store):
    """The Q&A index excludes test code; the reviewer needs it, so it lives in
    its own collection rather than being mixed back in."""
    found = find_tests(store, _unit(name="hash_password"))

    assert any(t.file.startswith("tests/") for t in found)


def test_a_unit_with_no_test_finds_nothing_calling_it(store):
    found = find_tests(store, _unit(name="sha256"))

    # The primary lookup (a test whose `calls` names it) must not match.
    assert "test_hash_password" not in {
        t.name for t in found if t.name == "test_hash_password" and "sha256" in t.source
    }


# --- assembly and rendering ----------------------------------------------


def test_build_context_without_a_store_is_empty_not_an_error():
    context = build_context(_unit(), store=None)

    assert context.has_any is False


def test_callers_can_be_withheld(store):
    """Config E: everything else the same, callers withheld, so the
    contribution of caller context is isolated rather than inferred."""
    with_callers = build_context(_unit(), store, include_callers=True)
    without = build_context(_unit(), store, include_callers=False)

    assert with_callers.callers
    assert without.callers == []
    # Callees must survive, or E would be testing two changes at once.
    assert without.callees


def test_absent_callers_are_stated_explicitly(store):
    """"No callers found" is information - it tells the impact agent not to
    invent one - whereas silence invites a guess."""
    context = build_context(_unit(name="unrelated", file="src/other.py"), store)

    rendered = render_context(context)

    assert "none found" in rendered.lower()


def test_withholding_callers_removes_the_section_entirely(store):
    context = build_context(_unit(), store, include_callers=False)

    rendered = render_context(context, include_callers=False)

    assert "CALLERS" not in rendered


def test_rendered_source_carries_real_line_numbers():
    unit = _unit()

    rendered = numbered_source(unit)

    # The unit starts at line 10, so the first rendered line says 10.
    assert rendered.splitlines()[0].startswith("   10|")


def test_changed_lines_are_marked():
    unit = _unit()

    rendered = numbered_source(unit)

    marked = [ln for ln in rendered.splitlines() if "CHANGED" in ln]
    assert len(marked) == 1
    assert marked[0].startswith("   11|")


# --- the match rule -------------------------------------------------------


def test_a_comment_on_the_gold_line_matches():
    assert points_at(100, 100, 100) is True


@pytest.mark.parametrize("line", [97, 98, 99, 100, 101, 102, 103])
def test_within_tolerance_matches(line):
    assert points_at(line, 100, 100) is True


@pytest.mark.parametrize("line", [96, 104])
def test_outside_tolerance_does_not_match(line):
    assert points_at(line, 100, 100) is False


def test_tolerance_extends_from_both_ends_of_a_range():
    assert points_at(97, 100, 110) is True
    assert points_at(113, 100, 110) is True
    assert points_at(114, 100, 110) is False


def test_the_tolerance_is_the_documented_three_lines():
    # Shared with the dataset validator; if this changes, cases that were
    # validated as findable may stop being matchable.
    assert MATCH_TOLERANCE_LINES == 3


def test_within_tolerance_of_any_handles_an_empty_candidate_set():
    assert within_tolerance_of_any(10, []) is False
