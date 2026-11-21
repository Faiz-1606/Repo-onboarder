

import os
import tempfile
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent

FRONTEND_DIR = PROJECT_ROOT / "frontend" / "dist"

STORAGE_ROOT = Path(tempfile.gettempdir()) / "repo_onboarder"

CODE_COLLECTION = "code_chunks"
COMMIT_COLLECTION = "commit_chunks"

# "fastembed" runs a real sentence-embedding model locally through ONNX
# Runtime - no API key, no per-question cost, and no PyTorch. "tfidf" is the
# original lexical fallback, kept because it needs no model download and very
# little memory.
EMBEDDING_BACKEND = os.environ.get("EMBEDDING_BACKEND", "fastembed")

# 384 dimensions, ~67 MB on disk - the smallest model available, and strong
# for its size.
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")

# Peak memory while embedding is dominated by the ONNX inference arena, and it
# scales with batch size: measured ~195 MB at 8 against ~430 MB at the library
# default. Small batches are not slower here - with one thread there is less
# contention on a shared vCPU, which made it faster as well as lighter.
EMBEDDING_BATCH_SIZE = int(os.environ.get("EMBEDDING_BATCH_SIZE", "8"))
EMBEDDING_THREADS = int(os.environ.get("EMBEDDING_THREADS", "1"))

# Where model weights are cached. The Dockerfile sets this and warms it at
# build time, so a deployed instance never downloads on the first question.
EMBEDDING_CACHE_DIR = os.environ.get("EMBEDDING_CACHE_DIR") or None

# A relevance floor for semantic search. Below it a result is treated as "not
# really a match" rather than being handed to the model as context.
#
# Measured on pypa/sampleproject: questions the repo can answer score around
# 0.72, questions it cannot ("how do I bake a chocolate cake") score 0.48-0.55,
# so 0.60 sits in the gap.
#
# This applies to embedding models only. TF-IDF sets its own floor to zero -
# see vectorstore.py, where each embedder carries the threshold for its own
# score scale.
SEMANTIC_SCORE_THRESHOLD = float(os.environ.get("SCORE_THRESHOLD", "0.6"))

TFIDF_MAX_FEATURES = 4096


DEFAULT_TOP_K = 5

MAX_CALL_EXPANSIONS = 3


CLONE_TIMEOUT_SECONDS = 300
GIT_COMMAND_TIMEOUT_SECONDS = 60

MAX_COMMITS = 500

SKIP_DIRECTORIES = {
    ".git",
    "__pycache__",
    "venv",
    ".venv",
    "node_modules",
    "dist",
    "build",
    "out",
    ".next",
    "coverage",
}

MAX_SOURCE_FILE_BYTES = 512_000


def _env_flag(name: str, default: bool) -> bool:
    """Read a boolean from the environment, accepting the usual spellings."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


# --- index hygiene --------------------------------------------------------
#
# Test, example and documentation sources are usually the *majority* of a
# repository's indexable code, and they compete with the library for every
# query. Measured on the eval corpus: 55.8% of requests, 57.4% of flask and
# 88.4% of fastapi's chunks came from these paths, and 62.8% of everything the
# semantic backend retrieved was test or example code rather than the library
# being asked about.
#
# The reason it hurts is not a bug in the embedder. A test named
# test_super_len_correctly_calculates_len_of_partially_read_file is a sentence
# describing the behaviour, so it sits closer to a plain-English question than
# the implementation does. Tests describe; code does. Semantic search rewards
# description, so the tests win.
EXCLUDE_NON_LIBRARY_CODE = _env_flag("EXCLUDE_NON_LIBRARY_CODE", default=True)

# Directory names that mark a path as test, example or documentation source.
# Matched against any path segment, so "src/foo/tests/bar.py" matches.
NON_LIBRARY_DIRECTORIES = {
    "test",
    "tests",
    "__tests__",
    "spec",
    "specs",
    "doc",
    "docs",
    "docs_src",
    "example",
    "examples",
    "sample",
    "samples",
    "fixtures",
    "testdata",
    "benchmarks",
}

# Filename shapes that mark a file the same way, for projects that keep tests
# beside the code they test rather than in a directory of their own.
NON_LIBRARY_FILENAME_PATTERNS = (
    "test_*.py",
    "*_test.py",
    "conftest.py",
    "*.test.js",
    "*.test.jsx",
    "*.test.ts",
    "*.test.tsx",
    "*.test.mjs",
    "*.spec.js",
    "*.spec.jsx",
    "*.spec.ts",
    "*.spec.tsx",
    "*.spec.mjs",
    "*_test.go",
)

# The alternative to excluding them: keep them indexed and multiply their
# similarity score by this factor, so they can still answer a question nothing
# else covers but lose every close contest to real library code. 1.0 disables
# it. Exclusion and down-ranking are independent, so both can be measured.
NON_LIBRARY_SCORE_PENALTY = float(os.environ.get("NON_LIBRARY_SCORE_PENALTY", "1.0"))

# A penalty can only reorder results it can see, so down-ranking over-fetches
# by this factor before penalising and re-sorting. Without it a penalty could
# never promote library code that started below the cutoff.
DOWNRANK_FETCH_MULTIPLIER = int(os.environ.get("DOWNRANK_FETCH_MULTIPLIER", "4"))


# --- abstention -----------------------------------------------------------
#
# Deciding whether the repository can answer at all. The original mechanism was
# a floor on the cosine score, which the eval showed fires on nothing: every
# unanswerable question still had a neighbour above 0.6, one of them at 0.910.
# A bi-encoder score says how close the nearest chunk is, not whether it is an
# answer, and in a large index something is always close.
#
# Three replacements were measured. See eval/REPORT.md for which won.
#
#   "none"       answer whatever comes back
#   "margin"     abstain when the top result is not meaningfully better than
#                the k-th - cheap, no extra model, uses scores already in hand
#   "reranker"   abstain when a cross-encoder logit for the best chunk is low -
#                most accurate, but ~820 ms and +190 MB
#   "identifier" abstain when the question names a symbol absent from the index
ABSTAIN_STRATEGY = os.environ.get("ABSTAIN_STRATEGY", "margin")

# Thresholds, all fitted on the eval's dev split only.
ABSTAIN_MARGIN_THRESHOLD = float(os.environ.get("ABSTAIN_MARGIN_THRESHOLD", "0.035"))
ABSTAIN_RERANK_THRESHOLD = float(os.environ.get("ABSTAIN_RERANK_THRESHOLD", "-7.0"))

RERANK_MODEL = os.environ.get("RERANK_MODEL", "Xenova/ms-marco-MiniLM-L-6-v2")
# How deep a shortlist the cross-encoder reads. Latency is linear in this.
RERANK_TOP_N = int(os.environ.get("RERANK_TOP_N", "20"))

LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "http://localhost:11434/v1")
LLM_MODEL = os.environ.get("LLM_MODEL", "llama3.2:3b")

LLM_API_KEY = os.environ.get("LLM_API_KEY", "")

LLM_MAX_TOKENS = 800

LLM_TEMPERATURE = 0.2

LLM_TIMEOUT_SECONDS = 120


PORT = int(os.environ.get("PORT", "8000"))


def _split_origins(raw: str) -> list[str]:
    """Parse a comma-separated origin list, ignoring blanks and stray spaces."""
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


ALLOWED_ORIGINS = _split_origins(os.environ.get("ALLOWED_ORIGINS", ""))
