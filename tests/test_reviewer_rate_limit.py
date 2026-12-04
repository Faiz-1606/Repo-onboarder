"""Tests for the token-aware throttle and for not scoring refused calls.

These two things are tested together because they are two halves of the same
lesson. The first holdout attempt ran configs A and B cleanly, then lost 55 of
98 calls in config C to a free-tier token ceiling of 8,000 tokens per minute.
The throttle is what stops that happening; the unmeasured-case rule is what
stops it being reported as a quality result if it happens anyway.
"""

from __future__ import annotations

import json
import time

import pytest

from eval.reviewer.run_reviewer_eval import infra_failed, paired, summarise
from reviewer.llm import LLMClient


# --- the duration parser ----------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("12", 12.0),            # Retry-After: plain seconds
        ("0.5", 0.5),
        ("547ms", 0.547),        # Groq: x-ratelimit-reset-tokens
        ("2.5s", 2.5),
        ("1m26.4s", 86.4),
        ("1h2m3s", 3723.0),
    ],
)
def test_parse_wait_reads_both_header_shapes(raw, expected):
    assert LLMClient.parse_wait(raw) == pytest.approx(expected)


@pytest.mark.parametrize("raw", [None, "", "garbage", "5x", "ms", "1m2"])
def test_parse_wait_returns_none_rather_than_guessing(raw):
    # None means "fall back to exponential backoff". Returning a wrong number
    # would be worse than admitting the header was not understood.
    assert LLMClient.parse_wait(raw) is None


# --- the token budget -------------------------------------------------------


def client(**kwargs) -> LLMClient:
    """A client that never touches the network or the real cache directory."""
    kwargs.setdefault("usage_log", None)
    return LLMClient(api_key="", **kwargs)


def test_estimate_is_conservative(tmp_path):
    c = client(cache_dir=tmp_path)
    # 400 + 800 characters is ~300 tokens of prompt; the completion is counted
    # at its cap, not its likely length.
    assert c.estimate_tokens("a" * 400, "b" * 800, 800) == 300 + 800


def test_reserve_does_not_wait_while_there_is_room(tmp_path):
    c = client(cache_dir=tmp_path, tokens_per_minute=8000, rate_headroom=0.8)
    started = time.monotonic()
    for _ in range(6):  # 6 x 1000 = 6000, inside the 6400 budget
        c._reserve(1000)
    assert time.monotonic() - started < 0.5
    assert c.waited_s == 0.0


def test_reserve_waits_once_the_window_is_full(tmp_path, monkeypatch):
    c = client(cache_dir=tmp_path, tokens_per_minute=8000, rate_headroom=0.8)
    slept: list[float] = []
    monkeypatch.setattr("reviewer.llm.time.sleep", slept.append)

    c._reserve(6000)   # fits
    c._reserve(6000)   # does not: 12000 > 6400

    assert slept, "a full window must produce a wait"
    assert 0 < slept[0] <= 60.0
    assert c.waited_s > 0


def test_a_call_larger_than_the_whole_budget_still_goes_through(tmp_path, monkeypatch):
    """Otherwise one oversized prompt deadlocks the run forever."""
    c = client(cache_dir=tmp_path, tokens_per_minute=1000, rate_headroom=0.8)
    monkeypatch.setattr("reviewer.llm.time.sleep", lambda _: None)
    c._reserve(50_000)
    assert len(c._spent) == 1


def test_zero_tokens_per_minute_disables_the_budget(tmp_path):
    c = client(cache_dir=tmp_path, tokens_per_minute=0)
    started = time.monotonic()
    for _ in range(50):
        c._reserve(100_000)
    assert time.monotonic() - started < 0.5


def test_settle_replaces_the_estimate_with_the_real_count(tmp_path):
    c = client(cache_dir=tmp_path, tokens_per_minute=8000)
    entry = c._reserve(5000)
    c._settle(entry, 1200)
    assert entry[1] == 1200.0
    # Room freed by the correction is immediately usable.
    assert sum(e[1] for e in c._spent) == 1200.0


def test_old_spending_leaves_the_window(tmp_path, monkeypatch):
    c = client(cache_dir=tmp_path, tokens_per_minute=8000, rate_headroom=0.8)
    c._reserve(6000)
    # Age the only entry past 60 seconds.
    c._spent[0][0] -= 61.0
    monkeypatch.setattr(
        "reviewer.llm.time.sleep",
        lambda _: pytest.fail("an expired window must not cause a wait"),
    )
    c._reserve(6000)


# --- refused calls are not misses -------------------------------------------


def test_infra_failed_spots_a_refused_call():
    assert infra_failed(["planner: HTTP 429"])
    assert infra_failed(["correctness@u1: ConnectError: getaddrinfo failed"])
    assert infra_failed(["single: exhausted retries"])
    assert infra_failed(["judge error: HTTP 429"])


def test_infra_failed_does_not_swallow_a_real_miss():
    # The reviewer failing to map the diff is the reviewer's own failure and
    # must stay in the denominator.
    assert not infra_failed(["no changed units could be mapped from the diff"])
    assert not infra_failed(["planner returned no usable plan; running all checks"])
    assert not infra_failed([])


def record(case_id: str, *, caught: bool, infra: bool = False, bug: str = "off_by_one") -> dict:
    return {
        "id": case_id, "bug_type": bug, "language": "python",
        "caught": caught, "infra_failed": infra,
        "false_positives": 0, "n_comments": 1 if caught else 0,
        "located_but_wrong_bug": 0, "judged": [], "errors": [],
        "usage": {"calls": 3, "live_calls": 3, "total_tokens": 0 if infra else 3000},
        "wall_seconds": 10.0,
    }


def test_recall_excludes_unmeasured_cases():
    records = [
        record("a", caught=True),
        record("b", caught=False),
        record("c", caught=False, infra=True),   # refused, not missed
        record("d", caught=False, infra=True),
    ]
    s = summarise(records)
    # 1 of 2 measured, not 1 of 4.
    assert s["n_bugged"] == 2
    assert s["bugs_caught"] == 1
    assert s["recall"] == 0.5
    assert s["n_unmeasured"] == 2
    assert s["n_cases"] == 4


def test_cost_excludes_unmeasured_cases():
    """A refused case records no tokens and would flatter a throttled config."""
    s = summarise([record("a", caught=True), record("b", caught=False, infra=True)])
    assert s["tokens_per_pr"] == 3000.0


def test_by_bug_type_excludes_unmeasured_cases():
    s = summarise([
        record("a", caught=True, bug="signature_change"),
        record("b", caught=False, infra=True, bug="signature_change"),
    ])
    assert s["by_bug_type"]["signature_change"] == {"n": 1, "caught": 1, "recall": 1.0}


def test_paired_drops_a_pair_unless_both_sides_ran():
    a = [record("x", caught=True), record("y", caught=True)]
    b = [record("x", caught=False), record("y", caught=False, infra=True)]
    counts = paired(a, b)
    # x is a real win for A; y is not a win, it is an untested pair.
    assert counts == {"wins": 1, "losses": 0, "both": 0, "neither": 0, "unmeasured": 1}


def test_paired_drops_the_pair_whichever_side_failed():
    a = [record("x", caught=False, infra=True)]
    b = [record("x", caught=True)]
    assert paired(a, b)["losses"] == 0
    assert paired(a, b)["unmeasured"] == 1


def test_records_without_the_flag_count_as_measured():
    """Results written before the flag existed must still summarise."""
    old = record("a", caught=True)
    del old["infra_failed"]
    assert summarise([old])["recall"] == 1.0


# --- a cut-off response is a failure, not an answer -------------------------
#
# The holdout's real wrecker. A reasoning model spends completion budget on
# reasoning before it writes anything, and those tokens count against
# max_tokens, so a long prompt returns HTTP 200 with content="" and
# finish_reason="length". 41 of 116 cached gpt-oss-120b responses came back
# like that, every one reporting completion_tokens of exactly the 800-token
# cap, and each was cached - making the failure permanent and free.


class FakeResponse:
    def __init__(self, payload: dict, status: int = 200):
        self.status_code = status
        self._payload = payload
        self.headers: dict[str, str] = {}
        self.text = json.dumps(payload)

    def json(self) -> dict:
        return self._payload


def payload(content: str, finish: str = "stop", completion: int = 100) -> dict:
    return {
        "choices": [{"message": {"content": content}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 2000, "completion_tokens": completion},
    }


def test_an_empty_response_is_an_error_and_is_not_cached(tmp_path, monkeypatch):
    c = client(cache_dir=tmp_path, tokens_per_minute=0)
    monkeypatch.setattr(
        "reviewer.llm.httpx.post",
        lambda *a, **k: FakeResponse(payload("", finish="length", completion=800)),
    )
    result = c.complete("sys", "user", agent="correctness")

    assert result.error, "a 200 with no content must be reported as an error"
    assert "finish_reason=length" in result.error
    assert "completion_tokens=800" in result.error
    assert "REVIEWER_MAX_TOKENS" in result.error, "the error must name the fix"
    assert not list(tmp_path.rglob("*.json")), "an empty response must not be cached"


def test_a_whitespace_only_response_counts_as_empty(tmp_path, monkeypatch):
    c = client(cache_dir=tmp_path, tokens_per_minute=0)
    monkeypatch.setattr(
        "reviewer.llm.httpx.post", lambda *a, **k: FakeResponse(payload("  \n\t "))
    )
    assert c.complete("sys", "user").error


def test_a_real_response_is_still_cached(tmp_path, monkeypatch):
    c = client(cache_dir=tmp_path, tokens_per_minute=0)
    monkeypatch.setattr(
        "reviewer.llm.httpx.post",
        lambda *a, **k: FakeResponse(payload('{"comments": []}')),
    )
    result = c.complete("sys", "user")
    assert not result.error
    assert result.text == '{"comments": []}'
    assert len(list(tmp_path.rglob("*.json"))) == 1

    # And the second call is served from disk without another request.
    monkeypatch.setattr(
        "reviewer.llm.httpx.post",
        lambda *a, **k: pytest.fail("a cached prompt must not be re-sent"),
    )
    assert c.complete("sys", "user").cached


# --- the token budget is part of the question -------------------------------


def test_cache_key_separates_token_budgets():
    """Serving an 800-cap answer to a 2500-cap question hides the defect."""
    from reviewer.llm import cache_key

    small = cache_key("m", 0.0, "sys", "user", 800, "low")
    large = cache_key("m", 0.0, "sys", "user", 2500, "low")
    assert small != large


def test_cache_key_separates_reasoning_effort():
    from reviewer.llm import cache_key

    assert cache_key("m", 0.0, "s", "u", 2500, "low") != \
           cache_key("m", 0.0, "s", "u", 2500, "high")


def test_reasoning_effort_is_sent_when_set(tmp_path, monkeypatch):
    sent: dict = {}

    def capture(*args, **kwargs):
        sent.update(kwargs["json"])
        return FakeResponse(payload('{"comments": []}'))

    monkeypatch.setattr("reviewer.llm.httpx.post", capture)
    client(cache_dir=tmp_path, tokens_per_minute=0,
           max_tokens=2500, reasoning_effort="low").complete("sys", "user")
    assert sent["max_tokens"] == 2500
    assert sent["reasoning_effort"] == "low"


def test_reasoning_effort_is_omitted_when_blank(tmp_path, monkeypatch):
    """Some endpoints reject an unknown field outright."""
    sent: dict = {}

    def capture(*args, **kwargs):
        sent.update(kwargs["json"])
        return FakeResponse(payload('{"comments": []}'))

    monkeypatch.setattr("reviewer.llm.httpx.post", capture)
    client(cache_dir=tmp_path, tokens_per_minute=0,
           reasoning_effort="").complete("sys", "user")
    assert "reasoning_effort" not in sent
