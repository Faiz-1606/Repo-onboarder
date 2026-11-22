"""One cached, throttled, retrying LLM call. Everything else builds on this.

Four requirements from the brief, all of which land here:

  temperature 0 and a pinned model name    - so a rerun is the same experiment
  an on-disk cache keyed by prompt hash    - so a rerun is free
  throttling plus retry with backoff       - so a hosted rate limit is survivable
  token usage logged per call              - so cost per PR is measurable

The cache is **write-through**: every response is flushed to its own file the
moment it arrives. A 6-hour eval that dies at hour 5 must not lose hour 1, and
a single JSON blob rewritten at exit would do exactly that.

The cache key covers the model name, the temperature, the system prompt and the
user prompt. The model name is in there deliberately - serving one model's
answer for another model's question would quietly corrupt a comparison, which
is worse than paying for the call again.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from backend.config import (
    LLM_API_KEY,
    LLM_BASE_URL,
    LLM_MAX_TOKENS,
    LLM_TIMEOUT_SECONDS,
)
from reviewer.config import (
    REVIEWER_CACHE_DIR,
    REVIEWER_LLM_MODEL,
    REVIEWER_MAX_RETRIES,
    REVIEWER_MIN_CALL_INTERVAL_S,
    REVIEWER_TEMPERATURE,
    REVIEWER_USAGE_LOG,
)


@dataclass
class LLMResult:
    """One response, plus what it cost and where it came from."""

    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_s: float = 0.0
    cached: bool = False
    attempts: int = 1
    error: str = ""

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class UsageTally:
    """Running totals for one review, so cost per PR is reportable."""

    calls: int = 0
    cached_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_seconds: float = 0.0
    errors: int = 0
    per_agent: dict[str, int] = field(default_factory=dict)

    def add(self, agent: str, result: LLMResult) -> None:
        self.calls += 1
        self.cached_calls += int(result.cached)
        self.prompt_tokens += result.prompt_tokens
        self.completion_tokens += result.completion_tokens
        self.llm_seconds += result.latency_s
        self.errors += int(bool(result.error))
        self.per_agent[agent] = self.per_agent.get(agent, 0) + 1

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def as_dict(self) -> dict:
        return {
            "calls": self.calls,
            "cached_calls": self.cached_calls,
            "live_calls": self.calls - self.cached_calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "llm_seconds": round(self.llm_seconds, 2),
            "errors": self.errors,
            "per_agent": dict(self.per_agent),
        }


def cache_key(model: str, temperature: float, system: str, user: str) -> str:
    digest = hashlib.sha256()
    for part in (model, f"{temperature:.3f}", system, user):
        digest.update(part.encode("utf-8"))
        digest.update(b"\x1f")
    return digest.hexdigest()


class LLMClient:
    """A single-process client with a shared on-disk cache.

    Not thread-safe by design beyond the throttle lock: the pipeline runs
    agents sequentially, because the local model serialises anyway and a
    hosted free tier is rate-limited rather than concurrency-limited.
    """

    def __init__(
        self,
        model: str = REVIEWER_LLM_MODEL,
        temperature: float = REVIEWER_TEMPERATURE,
        cache_dir: Path = REVIEWER_CACHE_DIR,
        min_interval_s: float = REVIEWER_MIN_CALL_INTERVAL_S,
        max_retries: int = REVIEWER_MAX_RETRIES,
        usage_log: Path | None = REVIEWER_USAGE_LOG,
        base_url: str = LLM_BASE_URL,
        api_key: str = LLM_API_KEY,
    ) -> None:
        self.model = model
        self.temperature = temperature
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.min_interval_s = min_interval_s
        self.max_retries = max_retries
        self.usage_log = Path(usage_log) if usage_log else None
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

        self._last_call_at = 0.0
        self._lock = threading.Lock()

    # --- cache ------------------------------------------------------------

    def _cache_path(self, key: str) -> Path:
        # Two-level fan-out: a flat directory with tens of thousands of files
        # is slow to list on Windows.
        return self.cache_dir / key[:2] / f"{key}.json"

    def _read_cache(self, key: str) -> LLMResult | None:
        path = self._cache_path(key)
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None  # A truncated file from a killed run: re-call.
        return LLMResult(
            text=raw.get("text", ""),
            prompt_tokens=raw.get("prompt_tokens", 0),
            completion_tokens=raw.get("completion_tokens", 0),
            latency_s=0.0,  # a cache hit cost no time, and must not inflate totals
            cached=True,
        )

    def _write_cache(self, key: str, result: LLMResult, system: str, user: str) -> None:
        path = self._cache_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "text": result.text,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "latency_s": round(result.latency_s, 3),
            # Kept for auditing which prompt produced which answer.
            "system_sha": hashlib.sha256(system.encode()).hexdigest()[:16],
            "user_sha": hashlib.sha256(user.encode()).hexdigest()[:16],
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(path)  # atomic, so a crash cannot leave a half-written entry

    # --- throttle ---------------------------------------------------------

    def _throttle(self) -> None:
        """Keep at least `min_interval_s` between live calls.

        A free hosted tier is usually limited per minute, so a steady trickle
        gets through where a burst gets a 429. Cache hits skip this entirely.
        """
        if self.min_interval_s <= 0:
            return
        with self._lock:
            wait = self.min_interval_s - (time.monotonic() - self._last_call_at)
            if wait > 0:
                time.sleep(wait)
            self._last_call_at = time.monotonic()

    # --- the call ---------------------------------------------------------

    def complete(
        self,
        system: str,
        user: str,
        agent: str = "unknown",
        max_tokens: int = LLM_MAX_TOKENS,
    ) -> LLMResult:
        key = cache_key(self.model, self.temperature, system, user)
        cached = self._read_cache(key)
        if cached is not None:
            self._log_usage(agent, cached, key)
            return cached

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }

        last_error = ""
        for attempt in range(1, self.max_retries + 1):
            self._throttle()
            started = time.perf_counter()
            try:
                response = httpx.post(
                    f"{self.base_url}/chat/completions",
                    json=body,
                    headers=headers,
                    timeout=LLM_TIMEOUT_SECONDS,
                )
            except httpx.RequestError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                self._backoff(attempt, None)
                continue

            elapsed = time.perf_counter() - started

            if response.status_code == 429 or response.status_code >= 500:
                last_error = f"HTTP {response.status_code}"
                # Honour Retry-After when the server sends one; a hosted tier
                # usually knows better than an exponential guess.
                self._backoff(attempt, response.headers.get("Retry-After"))
                continue

            if response.status_code >= 400:
                # A 4xx that is not 429 will not fix itself on retry.
                result = LLMResult(
                    text="", latency_s=elapsed, attempts=attempt,
                    error=f"HTTP {response.status_code}: {response.text[:200]}",
                )
                self._log_usage(agent, result, key)
                return result

            try:
                payload = response.json()
                text = payload["choices"][0]["message"]["content"] or ""
                usage = payload.get("usage") or {}
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                result = LLMResult(
                    text="", latency_s=elapsed, attempts=attempt,
                    error=f"malformed response: {type(exc).__name__}",
                )
                self._log_usage(agent, result, key)
                return result

            result = LLMResult(
                text=text,
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
                latency_s=elapsed,
                attempts=attempt,
            )
            self._write_cache(key, result, system, user)
            self._log_usage(agent, result, key)
            return result

        result = LLMResult(text="", attempts=self.max_retries,
                           error=last_error or "exhausted retries")
        self._log_usage(agent, result, key)
        return result

    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        if retry_after:
            try:
                time.sleep(min(60.0, float(retry_after)))
                return
            except ValueError:
                pass
        time.sleep(min(30.0, 2.0 ** attempt))

    # --- usage log --------------------------------------------------------

    def _log_usage(self, agent: str, result: LLMResult, key: str) -> None:
        if self.usage_log is None:
            return
        self.usage_log.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": round(time.time(), 3),
            "agent": agent,
            "model": self.model,
            "cached": result.cached,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "latency_s": round(result.latency_s, 3),
            "attempts": result.attempts,
            "error": result.error,
            "cache_key": key[:16],
        }
        with self.usage_log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")


def describe_backend() -> dict:
    """What the reviewer is pointed at, for the report header."""
    return {
        "base_url": LLM_BASE_URL,
        "model": REVIEWER_LLM_MODEL,
        "temperature": REVIEWER_TEMPERATURE,
        "api_key_present": bool(LLM_API_KEY),
        "min_call_interval_s": REVIEWER_MIN_CALL_INTERVAL_S,
    }
