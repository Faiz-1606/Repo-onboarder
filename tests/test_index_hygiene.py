"""Excluding and down-ranking test/example/docs code.

Why this exists: the retrieval eval found that test and example sources were
55.8-88.4% of each indexed repository and 62.8% of everything the semantic
backend retrieved, making them the single largest cause of misses. These tests
pin the classification and both strategies built on it.
"""

import pytest

from backend.config import CODE_COLLECTION
from backend.retrieve import search_code
from backend.vectorstore import SearchHit
from chunkers.repo import chunk_repo, is_non_library_path


# --- what counts as non-library -------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "tests/test_utils.py",
        "test/helpers.py",
        "src/requests/tests/conftest.py",
        "docs/conf.py",
        "docs_src/tutorial/main.py",
        "examples/tutorial/flaskr/auth.py",
        "example/basic.py",
        "samples/demo.py",
        "fixtures/data.py",
        "testdata/sample.py",
        "__tests__/render.ts",
        "spec/support/env.rb.py",
        "benchmarks/bench.py",
        # Tests kept beside the code they test, which is the JS/TS convention.
        "src/context.test.ts",
        "src/jsx/dom/render.spec.tsx",
        "adapters/bun/src/conninfo.test.ts",
        "lib/helper.test.mjs",
        # Python naming conventions.
        "src/pkg/test_thing.py",
        "src/pkg/thing_test.py",
        "conftest.py",
        "src/pkg/conftest.py",
    ],
)
def test_non_library_paths_are_recognised(path):
    assert is_non_library_path(path) is True


@pytest.mark.parametrize(
    "path",
    [
        "src/requests/utils.py",
        "src/flask/helpers.py",
        "fastapi/routing.py",
        "fastapi/dependencies/utils.py",
        "src/context.ts",
        "src/middleware/etag/digest.ts",
        "adapters/aws-lambda/src/handler.ts",
        "backend/retrieve.py",
        # "latest" contains no path segment equal to a non-library directory,
        # and "contest.py" must not be caught by the conftest pattern.
        "src/latest/thing.py",
        "src/contest.py",
        # A file merely mentioning test in the middle of a longer word.
        "src/protester.py",
    ],
)
def test_library_paths_are_left_alone(path):
    assert is_non_library_path(path) is False


def test_directory_match_only_applies_to_directories():
    # "tests.py" is a module, not a tests/ directory, and nothing in the
    # filename patterns should catch it either.
    assert is_non_library_path("src/pkg/tests.py") is False
    assert is_non_library_path("src/pkg/tests/thing.py") is True


# --- chunk_repo honours the flag ------------------------------------------


@pytest.fixture
def mixed_repo(tmp_path):
    """A repo with library code, a tests directory and a colocated test."""
    repo = tmp_path / "mixed"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)

    (repo / "src" / "core.py").write_text(
        'def library_function():\n    """Real code."""\n    return 1\n',
        encoding="utf-8",
    )
    (repo / "tests" / "test_core.py").write_text(
        'def test_library_function():\n    """A test."""\n    assert True\n',
        encoding="utf-8",
    )
    (repo / "src" / "core_test.py").write_text(
        'def test_colocated():\n    """Also a test."""\n    assert True\n',
        encoding="utf-8",
    )
    return repo


def test_exclusion_keeps_only_library_code(mixed_repo):
    chunks, files_seen = chunk_repo(mixed_repo, exclude_non_library=True)

    assert files_seen == 1
    assert [c.name for c in chunks] == ["library_function"]


def test_without_exclusion_everything_is_indexed(mixed_repo):
    chunks, files_seen = chunk_repo(mixed_repo, exclude_non_library=False)

    assert files_seen == 3
    assert sorted(c.name for c in chunks) == [
        "library_function",
        "test_colocated",
        "test_library_function",
    ]


def test_exclusion_is_on_by_default(mixed_repo):
    # The default matters: it is what a deployment gets without configuring
    # anything, and the eval is the reason it is on.
    chunks, files_seen = chunk_repo(mixed_repo)

    assert files_seen == 1
    assert [c.name for c in chunks] == ["library_function"]


# --- down-ranking ---------------------------------------------------------


class FakeStore:
    """Returns a fixed ranking, and records the top_k it was asked for."""

    def __init__(self, hits):
        self._hits = hits
        self.requested_top_k = None

    def search(self, collection, query, top_k=5, filter_field=None, filter_value=None):
        self.requested_top_k = top_k
        return self._hits[:top_k]


def _hit(file_path, score):
    return SearchHit(
        score=score,
        payload={
            "file_path": file_path,
            "chunk_id": f"{file_path}::thing::1",
            "start_line": 1,
            "end_line": 2,
            "name": "thing",
            "kind": "function",
            "source": "def thing(): pass",
        },
    )


def test_penalty_of_one_leaves_the_ranking_untouched():
    hits = [_hit("tests/test_a.py", 0.90), _hit("src/a.py", 0.80)]
    store = FakeStore(hits)

    result = search_code(store, "question", top_k=2, penalty=1.0)

    assert [h.payload["file_path"] for h in result] == ["tests/test_a.py", "src/a.py"]
    # No over-fetch when the penalty is inert.
    assert store.requested_top_k == 2


def test_penalty_promotes_library_code_over_a_test():
    hits = [_hit("tests/test_a.py", 0.90), _hit("src/a.py", 0.80)]
    store = FakeStore(hits)

    result = search_code(store, "question", top_k=2, penalty=0.8)

    # 0.90 * 0.8 = 0.72 now sits below the library chunk's untouched 0.80.
    assert [h.payload["file_path"] for h in result] == ["src/a.py", "tests/test_a.py"]
    assert result[0].score == pytest.approx(0.80)
    assert result[1].score == pytest.approx(0.72)


def test_penalty_over_fetches_so_it_can_reach_past_the_cutoff():
    # Library code sitting at rank 3 cannot be promoted into a top-2 answer
    # unless the search looks deeper than 2 first.
    hits = [
        _hit("tests/test_a.py", 0.90),
        _hit("tests/test_b.py", 0.89),
        _hit("src/real.py", 0.75),
    ]
    store = FakeStore(hits)

    result = search_code(store, "question", top_k=2, penalty=0.6)

    assert store.requested_top_k > 2
    assert result[0].payload["file_path"] == "src/real.py"


def test_penalty_does_not_invent_or_drop_results():
    hits = [_hit("tests/t.py", 0.9), _hit("src/a.py", 0.8), _hit("src/b.py", 0.7)]
    store = FakeStore(hits)

    result = search_code(store, "question", top_k=3, penalty=0.5)

    assert len(result) == 3
    assert {h.payload["file_path"] for h in result} == {
        "tests/t.py",
        "src/a.py",
        "src/b.py",
    }
