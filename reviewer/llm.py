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
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from backend.config import (
    LLM_API_KEY,
    LLM_BASE_URL,
    LLM_TIMEOUT_SECONDS,
)
from reviewer.config import (
    REVIEWER_CACHE_DIR,
    REVIEWER_LLM_MODEL,
    REVIEWER_MAX_BACKOFF_S,
    REVIEWER_MAX_RETRIES,
    REVIEWER_MAX_TOKENS,
    REVIEWER_MIN_CALL_INTERVAL_S,
    REVIEWER_RATE_HEADROOM,
    REVIEWER_REASONING_EFFORT,
    REVIEWER_TEMPERATURE,
    REVIEWER_TOKENS_PER_MINUTE,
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


def cache_key(
    model: str,
    temperature: float,
    system: str,
    user: str,
    max_tokens: int = 0,
    reasoning_effort: str = "",
) -> str:
    """Hash everything that changes the answer.

    max_tokens and reasoning_effort are in here for the same reason the model
    name is: they change what comes back. A 800-token cap returned an empty
    response for a long prompt where 2500 returns a full review, so serving one
    budget's answer for another budget's question would hide exactly the defect
    that made the first holdout attempt worthless.
    """
    digest = hashlib.sha256()
    for part in (model, f"{temperature:.3f}", system, user):
        digest.update(part.encode("utf-8"))
        digest.update(b"\x1f")
    # Appended rather than inserted, so a default call still hashes as before
    # for anything that does not set them.
    if max_tokens:
        digest.update(f"max_tokens={max_tokens}".encode("utf-8"))
        digest.update(b"\x1f")
    if reasoning_effort:
        digest.update(f"reasoning_effort={reasoning_effort}".encode("utf-8"))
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
        tokens_per_minute: int = REVIEWER_TOKENS_PER_MINUTE,
        rate_headroom: float = REVIEWER_RATE_HEADROOM,
        max_backoff_s: float = REVIEWER_MAX_BACKOFF_S,
        max_tokens: int = REVIEWER_MAX_TOKENS,
        reasoning_effort: str = REVIEWER_REASONING_EFFORT,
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
        self.tokens_per_minute = tokens_per_minute
        self.rate_headroom = rate_headroom
        self.max_backoff_s = max_backoff_s
        self.max_tokens = max_tokens
        self.reasoning_effort = reasoning_effort

        self._last_call_at = 0.0
        self._lock = threading.Lock()
        # (monotonic timestamp, tokens) for every live call in the last minute.
        # Mutable lists, not tuples: the entry is written with an estimate and
        # corrected to the server's own count once the response arrives.
        self._spent: deque[list[float]] = deque()
        self._waited_s = 0.0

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

    # --- token budget -----------------------------------------------------

    @staticmethod
    def estimate_tokens(system: str, user: str, max_tokens: int) -> int:
        """Conservative guess at what a call will cost, before making it.

        Four characters per token is the usual rule of thumb for English and
        close enough for source code. The completion is counted at its cap
        rather than its likely length: over-estimating costs a little waiting,
        while under-estimating costs a 429, and only one of those loses data.
        """
        return (len(system) + len(user)) // 4 + max_tokens

    def _reserve(self, estimate: int) -> list[float]:
        """Wait until `estimate` tokens fit in the rolling minute, then claim them.

        Returns the ledger entry, so the caller can correct it to the real
        figure once the server reports one.
        """
        if self.tokens_per_minute <= 0:
            return [time.monotonic(), 0]
        budget = self.tokens_per_minute * self.rate_headroom
        while True:
            with self._lock:
                now = time.monotonic()
                while self._spent and now - self._spent[0][0] >= 60.0:
                    self._spent.popleft()
                used = sum(entry[1] for entry in self._spent)
                # `not self._spent` is the escape hatch: a single call larger
                # than the whole budget can never fit, and must be allowed
                # through on an empty window rather than waiting forever.
                if used + estimate <= budget or not self._spent:
                    entry = [now, float(estimate)]
                    self._spent.append(entry)
                    return entry
                wait = 60.0 - (now - self._spent[0][0])
            wait = max(0.5, min(60.0, wait))
            self._waited_s += wait
            time.sleep(wait)

    def _settle(self, entry: list[float], actual: int) -> None:
        """Replace the reservation's estimate with the server's own count."""
        if actual > 0:
            with self._lock:
                entry[1] = float(actual)

    @property
    def waited_s(self) -> float:
        """Seconds spent waiting for token budget. Reported, not guessed at."""
        return round(self._waited_s, 1)

    # --- the call ---------------------------------------------------------

    def complete(
        self,
        system: str,
        user: str,
        agent: str = "unknown",
        max_tokens: int | None = None,
    ) -> LLMResult:
        max_tokens = max_tokens or self.max_tokens
        key = cache_key(
            self.model, self.temperature, system, user,
            max_tokens, self.reasoning_effort,
        )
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
        if self.reasoning_effort:
            # Endpoints that do not know the field ignore it; one that rejects
            # it outright is handled by setting REVIEWER_REASONING_EFFORT="".
            body["reasoning_effort"] = self.reasoning_effort

        last_error = ""
        estimate = self.estimate_tokens(system, user, max_tokens)
        for attempt in range(1, self.max_retries + 1):
            self._throttle()
            reservation = self._reserve(estimate)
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
                # A refused call spent no tokens, so zero the reservation -
                # otherwise a run of 429s would throttle the client against
                # quota it never actually used. Zeroing in place rather than
                # removing the entry avoids matching a different call that
                # happens to hold an equal [timestamp, tokens] pair.
                with self._lock:
                    reservation[1] = 0.0
                # Honour Retry-After when the server sends one; a hosted tier
                # usually knows better than an exponential guess. Groq also
                # sends x-ratelimit-reset-tokens, which is the same thing for
                # a token bucket, so fall back to it.
                self._backoff(
                    attempt,
                    response.headers.get("Retry-After")
                    or response.headers.get("x-ratelimit-reset-tokens"),
                )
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

            finish = (payload.get("choices") or [{}])[0].get("finish_reason")
            completion = int(usage.get("completion_tokens") or 0)

            if not text.strip():
                # A 200 with no content is still a failed call, and caching it
                # would make the failure permanent and free - the worst
                # possible combination. It is usually a reasoning model that
                # spent the whole completion budget thinking, which the
                # finish_reason confirms, so say so rather than logging a bare
                # "empty".
                reason = (
                    f"empty response (finish_reason={finish}, "
                    f"completion_tokens={completion})"
                )
                if finish == "length":
                    reason += " - raise REVIEWER_MAX_TOKENS"
                result = LLMResult(
                    text="", prompt_tokens=int(usage.get("prompt_tokens") or 0),
                    completion_tokens=completion, latency_s=elapsed,
                    attempts=attempt, error=reason,
                )
                self._settle(reservation, result.total_tokens)
                self._log_usage(agent, result, key)
                return result

            result = LLMResult(
                text=text,
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=completion,
                latency_s=elapsed,
                attempts=attempt,
            )
            # The ledger now holds the server's own count rather than the
            # estimate, so the next reservation is measured against reality.
            self._settle(reservation, result.total_tokens)
            self._write_cache(key, result, system, user)
            self._log_usage(agent, result, key)
            return result

        result = LLMResult(text="", attempts=self.max_retries,
                           error=last_error or "exhausted retries")
        self._log_usage(agent, result, key)
        return result

    @staticmethod
    def parse_wait(raw: str | None) -> float | None:
        """Read a server's stated wait, in either shape these headers use.

        Retry-After is plain seconds ("12"). Groq's x-ratelimit-reset-* are
        Go-style durations ("547ms", "1m26.4s", "2.5s"), which float() cannot
        read, so an unparsed value used to fall through to a blind exponential
        guess - the whole point of the header being to replace the guess.
        """
        if not raw:
            return None
        text = raw.strip().lower()
        try:
            return float(text)
        except ValueError:
            pass
        total = 0.0
        number = ""
        matched = False
        index = 0
        while index < len(text):
            char = text[index]
            if char.isdigit() or char == ".":
                number += char
                index += 1
                continue
            unit = text[index:index + 2] if text[index:index + 2] == "ms" else char
            factor = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}.get(unit)
            if factor is None or not number:
                return None
            total += float(number) * factor
            matched = True
            number = ""
            index += len(unit)
        return total if matched and not number else None

    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        stated = self.parse_wait(retry_after)
        if stated is not None:
            # A token bucket can report a sub-second reset while still
            # refusing the call, so never sleep less than the exponential
            # floor - otherwise a "547ms" header becomes a tight retry loop.
            time.sleep(min(self.max_backoff_s, max(stated, 2.0 ** attempt)))
            return
        time.sleep(min(self.max_backoff_s, 2.0 ** attempt))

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
        # Both of these change what comes back, so the report states them
        # rather than leaving a reader to assume a default.
        "max_tokens": REVIEWER_MAX_TOKENS,
        "reasoning_effort": REVIEWER_REASONING_EFFORT or "(not sent)",
        "tokens_per_minute_budget": REVIEWER_TOKENS_PER_MINUTE,
    }
