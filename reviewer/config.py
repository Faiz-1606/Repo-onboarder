"""Reviewer settings. Separate from backend/config.py so the Q&A app is untouched.

The reviewer reuses the backend's LLM endpoint settings (`LLM_BASE_URL`,
`LLM_API_KEY`) because there is no reason to configure the same endpoint twice,
but it pins its own model and temperature: a review has to be reproducible in a
way a chat answer does not.
"""

from __future__ import annotations

import os
from pathlib import Path

# Also here, not only in backend/config.py: this module is importable on its
# own, and whichever is imported first must be the one that loads the file.
# load_env_file() is idempotent, so both calling it is harmless.
from backend.envfile import load_env_file

load_env_file()

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Pinned, not "whatever the server defaults to". The cache key includes this,
# so changing it invalidates cached responses rather than mixing two models'
# answers into one comparison.
REVIEWER_LLM_MODEL = os.environ.get("REVIEWER_LLM_MODEL", "qwen2.5-coder:3b")

# Zero, always. A review that changes between runs cannot be evaluated.
REVIEWER_TEMPERATURE = float(os.environ.get("REVIEWER_TEMPERATURE", "0"))

REVIEWER_CACHE_DIR = Path(
    os.environ.get("REVIEWER_CACHE_DIR", str(PROJECT_ROOT / ".reviewer_cache"))
)

REVIEWER_USAGE_LOG = Path(
    os.environ.get("REVIEWER_USAGE_LOG", str(PROJECT_ROOT / ".reviewer_cache" / "usage.jsonl"))
)

# Seconds between live calls. 0 for a local model, which has no quota; raise it
# for a hosted free tier, where a steady trickle gets through and a burst 429s.
REVIEWER_MIN_CALL_INTERVAL_S = float(os.environ.get("REVIEWER_MIN_CALL_INTERVAL_S", "0"))

REVIEWER_MAX_RETRIES = int(os.environ.get("REVIEWER_MAX_RETRIES", "4"))

# --- context budget ---------------------------------------------------------
#
# A 3B model with a few thousand usable tokens cannot be handed a whole class
# plus every caller. These caps are what keep the prompt inside the window, and
# they are reported in the eval because they bound what any config can see.
MAX_UNITS_PER_PR = int(os.environ.get("MAX_UNITS_PER_PR", "3"))
MAX_CALLERS_PER_UNIT = int(os.environ.get("MAX_CALLERS_PER_UNIT", "3"))
MAX_CALLEES_PER_UNIT = int(os.environ.get("MAX_CALLEES_PER_UNIT", "3"))
MAX_TESTS_PER_UNIT = int(os.environ.get("MAX_TESTS_PER_UNIT", "2"))
MAX_COMMITS_PER_FILE = int(os.environ.get("MAX_COMMITS_PER_FILE", "3"))
# Context snippets are truncated to this many characters each.
MAX_SNIPPET_CHARS = int(os.environ.get("MAX_SNIPPET_CHARS", "900"))

# --- critic -----------------------------------------------------------------
MAX_COMMENTS_PER_PR = int(os.environ.get("MAX_COMMENTS_PER_PR", "8"))

# --- test index -------------------------------------------------------------
# The Q&A path excludes test code from `code_chunks` because it crowded out the
# library (see eval/REPORT.md). The reviewer needs tests, so they go in their
# own collection instead of being mixed back in. D2 in DECISIONS.md.
TEST_COLLECTION = "test_chunks"
