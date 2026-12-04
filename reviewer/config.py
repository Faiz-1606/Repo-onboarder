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

# The reviewer's own completion cap, separate from the Q&A app's 800.
#
# 800 was silently destroying the holdout. A reasoning model spends completion
# budget on reasoning *before* it writes anything, and those tokens count
# against max_tokens, so a long prompt can exhaust the cap and return
# content="" with finish_reason="length". Measured on the first Groq holdout:
# 41 of 116 cached openai/gpt-oss-120b responses came back empty, and every
# single one reported completion_tokens of exactly 800. The reviewer was not
# failing to find bugs - it was being cut off before it could name one.
#
# 2500 leaves room for the reasoning plus a JSON object of several comments.
REVIEWER_MAX_TOKENS = int(os.environ.get("REVIEWER_MAX_TOKENS", "2500"))

# Reasoning models on OpenAI-compatible endpoints accept this; those that do
# not ignore an unknown field. "low" keeps the reasoning short, which both
# fits the budget above and cuts the token cost per review. Empty disables it,
# which is right for a model that would reject the field outright.
REVIEWER_REASONING_EFFORT = os.environ.get("REVIEWER_REASONING_EFFORT", "low")

REVIEWER_CACHE_DIR = Path(
    os.environ.get("REVIEWER_CACHE_DIR", str(PROJECT_ROOT / ".reviewer_cache"))
)

REVIEWER_USAGE_LOG = Path(
    os.environ.get("REVIEWER_USAGE_LOG", str(PROJECT_ROOT / ".reviewer_cache" / "usage.jsonl"))
)

# Seconds between live calls. 0 for a local model, which has no quota; raise it
# for a hosted free tier, where a steady trickle gets through and a burst 429s.
REVIEWER_MIN_CALL_INTERVAL_S = float(os.environ.get("REVIEWER_MIN_CALL_INTERVAL_S", "0"))

# A fixed interval between calls is the wrong shape of limit for a hosted tier.
# Groq's free tier for openai/gpt-oss-120b reports, in its own response headers:
#
#   x-ratelimit-limit-requests: 1000      (per day - never the binding one here)
#   x-ratelimit-limit-tokens:   8000      (per minute - this is what bites)
#
# A single-agent review costs ~2.3-3.4k tokens, so one call per PR stays under
# 8k/min on its own. A five-call multi-agent review costs 15-30k, which blows a
# one-minute bucket three times over however the calls are spaced. The first
# holdout attempt learnt this the expensive way: configs A and B completed with
# 86/86 calls succeeding, then config C hit 55 hard 429 failures out of 98.
#
# So the throttle is token-aware: the client tracks what it has spent in a
# rolling 60-second window and waits for room before spending more. 0 disables
# it, which is right for a local model.
REVIEWER_TOKENS_PER_MINUTE = int(os.environ.get("REVIEWER_TOKENS_PER_MINUTE", "8000"))

# Spend only this fraction of the stated ceiling. The pre-call estimate cannot
# be exact - the server counts tokens its own way, and gpt-oss models bill
# reasoning tokens that never appear in the response - so the budget needs slack
# or the estimate's error lands on the limit itself.
REVIEWER_RATE_HEADROOM = float(os.environ.get("REVIEWER_RATE_HEADROOM", "0.8"))

# Six, not four. With a per-minute token bucket the right response to a 429 is
# to wait out the window, and four attempts capped at 30s could only ever wait
# ~30s in total - less than half a window, so the call was abandoned while the
# quota it needed was still refilling.
REVIEWER_MAX_RETRIES = int(os.environ.get("REVIEWER_MAX_RETRIES", "6"))

# Longest single backoff sleep. One full token window plus slack.
REVIEWER_MAX_BACKOFF_S = float(os.environ.get("REVIEWER_MAX_BACKOFF_S", "90"))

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
