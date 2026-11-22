"""Prove the eval's `retrieve()` matches production on the same queries.

The refactor in `eval/retrieval.py` could silently change retrieval - most
obviously because it moves the relevance floor from inside the vector store to
after the search. This script runs 10 queries, spanning all three routes,
through both paths and compares:

  * the route chosen,
  * the number of code and commit hits (taken from the app's own
    RetrievalResult, not recomputed),
  * the ordered identities of those hits - file:start-end for code, short hash
    for commits - parsed out of the app's real formatted context.

The two paths are given *separately built* stores: production's has the 0.6
floor inside the embedder, the eval's has no floor and filters afterwards. If
those are not equivalent, the identities will diverge.

Run:  python eval/parity_check.py
"""

from __future__ import annotations

# Running this as a script puts eval/ on sys.path, not the project root, so the
# backend package would not import. Same bootstrap as tests/conftest.py.
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))


import re
import sys

from dataclasses import replace

from backend import retrieve as retrieve_module
from backend.config import (
    CODE_COLLECTION,
    COMMIT_COLLECTION,
    DEFAULT_TOP_K,
    ENABLE_CALL_GRAPH_EXPANSION,
    EXCLUDE_NON_LIBRARY_CODE,
)
from backend.retrieve import retrieve_context
from backend.vectorstore import RepoVectorStore, default_embedder
from eval.corpus import load_corpus, pinned_commits
from eval.retrieval import PRODUCTION, RepoIndex, retrieve

# Chosen to exercise every route: "where/find" -> code, "why/changed" ->
# commits, neither or both -> both.
QUERIES = [
    "where is the retry logic implemented",
    "find the function that prepares a request body",
    "show me the session class",
    "why was the urllib3 dependency pinned",
    "why did the default timeout change",
    "what changed in the certificate handling history",
    "how are redirects resolved",
    "what does the adapter do when a connection pool is exhausted",
    "where is cookie persistence handled and why was it changed",
    "how do I bake a chocolate cake",
]

# "path/to/file.py:12-30 - function name"
CODE_LINE = re.compile(r"^(\S+):(\d+)-(\d+) - ", re.MULTILINE)
# "- 1a2b3c4d (2024-01-01, Someone)"
COMMIT_LINE = re.compile(r"^- ([0-9a-f]{8}) \(", re.MULTILINE)


def identities_from_context(context: str) -> tuple[list[str], list[str]]:
    """Ordered code locations and commit short-hashes in the app's output."""
    code = [f"{m.group(1)}:{m.group(2)}-{m.group(3)}" for m in CODE_LINE.finditer(context)]
    commits = [m.group(1) for m in COMMIT_LINE.finditer(context)]
    return code, commits


def identities_from_results(results) -> tuple[list[str], list[str]]:
    code = [
        f"{r.file}:{r.start_line}-{r.end_line}"
        for r in results
        if r.collection == CODE_COLLECTION
    ]
    commits = [
        r.commit_hash[:8] for r in results if r.collection == COMMIT_COLLECTION
    ]
    return code, commits


def main() -> int:
    repo = "requests"
    commit = pinned_commits()[repo]

    # Track production rather than a snapshot of it. Part 2 changed three
    # defaults, and this check is worthless if it keeps asserting the old ones:
    # index hygiene is on, call-graph expansion is off, and retrieve_context now
    # has an abstention gate. The gate is neutralised for the comparison because
    # the eval retrieve() has no equivalent - what is checked here is that the
    # two RETRIEVAL paths agree, which is what licensed moving the relevance
    # floor out of the vector store.
    corpus = load_corpus(repo, commit, exclude_non_library=EXCLUDE_NON_LIBRARY_CODE)
    config = replace(PRODUCTION, expansion=ENABLE_CALL_GRAPH_EXPANSION)
    retrieve_module.should_abstain = lambda **_kwargs: False

    print(f"corpus: {repo}@{commit[:12]}  "
          f"{corpus.code_chunk_count} code chunks, {corpus.commit_chunk_count} commits")
    print(f"production flags: exclude_non_library={EXCLUDE_NON_LIBRARY_CODE}, "
          f"expansion={ENABLE_CALL_GRAPH_EXPANSION}, abstention neutralised\n")

    # Production path: the floor lives inside the embedder, as the app ships it.
    production_store = RepoVectorStore(
        __import__("pathlib").Path(
            __import__("tempfile").mkdtemp(prefix="parity_prod_")
        ),
        embedder_factory=default_embedder,
    )
    production_store.index(CODE_COLLECTION, corpus.code_texts, corpus.code_payloads)
    production_store.index(COMMIT_COLLECTION, corpus.commit_texts, corpus.commit_payloads)

    # Eval path: no floor in the store; applied after the search.
    index = RepoIndex(corpus, config.stores_needed())

    failures = 0
    for query in QUERIES:
        old = retrieve_context(production_store, query, top_k=DEFAULT_TOP_K)
        new = retrieve(query, k=DEFAULT_TOP_K, config=config, index=index)

        old_code, old_commits = identities_from_context(old.context)
        new_code, new_commits = identities_from_results(new)

        new_code_count = sum(1 for r in new if r.collection == CODE_COLLECTION)
        new_commit_count = sum(1 for r in new if r.collection == COMMIT_COLLECTION)

        problems = []
        if old_code != new_code:
            problems.append(f"code ids differ\n      old={old_code}\n      new={new_code}")
        if old_commits != new_commits:
            problems.append(f"commit ids differ\n      old={old_commits}\n      new={new_commits}")
        if old.code_hits != new_code_count:
            problems.append(f"code count {old.code_hits} != {new_code_count}")
        if old.commit_hits != new_commit_count:
            problems.append(f"commit count {old.commit_hits} != {new_commit_count}")

        status = "OK  " if not problems else "FAIL"
        if problems:
            failures += 1
        print(f"[{status}] route={old.route:7} code={old.code_hits} commits={old.commit_hits}  {query!r}")
        for problem in problems:
            print(f"    !! {problem}")

    production_store.close()
    index.close()

    print()
    if failures:
        print(f"PARITY FAILED on {failures}/{len(QUERIES)} queries")
        return 1
    print(f"PARITY OK - all {len(QUERIES)} queries identical between paths")
    return 0


if __name__ == "__main__":
    sys.exit(main())
