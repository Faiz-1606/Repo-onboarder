"""Load a pinned local repository into chunks, once, and cache the result.

Every retrieval config in the eval has to score against *identical* chunks,
otherwise a difference in hit@k could come from the chunker rather than from
the vectors. So chunking happens here exactly once per repo and is cached to
disk; `run_eval.py` reads the cache for every config after that.

This deliberately does not use `backend.ingest.ingest_repo`: that function
clones from a URL into a temp directory and deletes it afterwards, which would
re-clone per config and lose the pinned commit. It calls the same two
extraction passes underneath (`chunk_repo` and `get_commit_history`) and the
same embedding-text builders, so what gets indexed is unchanged.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from backend.config import MAX_COMMITS

# The app's own embedding-text builders. Imported rather than reimplemented:
# the eval is only meaningful if a chunk is embedded as the same string the
# production path would embed it as.
from backend.ingest import _code_chunk_text, _commit_chunk_text
from chunkers.git_history import get_commit_history
from chunkers.repo import chunk_repo

EVAL_ROOT = Path(__file__).resolve().parent
REPOS_DIR = EVAL_ROOT / "repos"
CACHE_DIR = EVAL_ROOT / "cache"
REPOS_JSON = EVAL_ROOT / "repos.json"


@dataclass
class RepoCorpus:
    """One repository's chunks, plus the text each one is embedded as."""

    repo: str
    commit: str
    code_payloads: list[dict]
    code_texts: list[str]
    commit_payloads: list[dict]
    commit_texts: list[str]
    files_seen: int

    @property
    def code_chunk_count(self) -> int:
        return len(self.code_payloads)

    @property
    def commit_chunk_count(self) -> int:
        return len(self.commit_payloads)


def pinned_commits() -> dict[str, str]:
    """The pinned commit per repo, from repos.json."""
    data = json.loads(REPOS_JSON.read_text(encoding="utf-8"))
    return {entry["name"]: entry["commit"] for entry in data["repos"]}


def checkout_pinned(repo: str, commit: str) -> None:
    """Detach the working tree at the pinned commit.

    Detached on purpose: the eval must read the same bytes every run, and a
    branch would move under it the next time anyone fetches.
    """
    subprocess.run(
        ["git", "-C", str(REPOS_DIR / repo), "checkout", "--quiet", commit],
        check=True,
    )


def build_corpus(
    repo: str,
    commit: str,
    max_commits: int = MAX_COMMITS,
    exclude_non_library: bool = False,
) -> RepoCorpus:
    """Chunk one pinned repo. Slow; callers should prefer `load_corpus`."""
    repo_path = REPOS_DIR / repo
    checkout_pinned(repo, commit)

    code_chunks, files_seen = chunk_repo(
        repo_path, exclude_non_library=exclude_non_library
    )
    commits = get_commit_history(repo_path, max_commits=max_commits)

    return RepoCorpus(
        repo=repo,
        commit=commit,
        code_payloads=[asdict(chunk) for chunk in code_chunks],
        code_texts=[_code_chunk_text(chunk) for chunk in code_chunks],
        commit_payloads=[asdict(c) for c in commits],
        commit_texts=[_commit_chunk_text(c) for c in commits],
        files_seen=files_seen,
    )


def load_corpus(
    repo: str,
    commit: str,
    rebuild: bool = False,
    exclude_non_library: bool = False,
) -> RepoCorpus:
    """Return the cached chunks for a repo, building them on first use.

    The cache key includes the commit and the exclusion flag, so re-pinning or
    switching index hygiene invalidates it instead of silently serving chunks
    from the wrong tree. The two variants are cached side by side because the
    eval needs both: the excluded corpus for the fix, the full one both for the
    baseline and for the down-ranking config, which keeps these files indexed.
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    suffix = "-libonly" if exclude_non_library else ""
    cache_file = CACHE_DIR / f"{repo}-{commit[:12]}{suffix}.json"

    if cache_file.exists() and not rebuild:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        return RepoCorpus(**raw)

    corpus = build_corpus(repo, commit, exclude_non_library=exclude_non_library)
    cache_file.write_text(json.dumps(asdict(corpus)), encoding="utf-8")
    return corpus
