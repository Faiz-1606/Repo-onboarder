"""The shapes the agents must produce, and tolerant parsing of what they do produce.

Every agent is a separate LLM call constrained to a strict JSON schema. Small
models get the schema right far more often than they get the content right, but
"far more often" is not "always", so parsing here is deliberately forgiving
about packaging and strict about meaning:

  * a fenced ```json block, or prose either side of the object, is unwrapped
  * a missing optional field is defaulted
  * a comment missing `file`, `line` or `problem` is DROPPED, not repaired -
    a review comment with no location is not a review comment
  * a severity outside the allowed set is coerced to "low" rather than
    discarding an otherwise-usable finding

Rejects are counted rather than silently swallowed, so the eval can report how
often a config produced unusable output instead of hiding it in a lower score.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

Severity = Literal["high", "medium", "low"]
SEVERITIES = ("high", "medium", "low")

# Which specialist produced a comment. "single" is the baseline config.
Author = Literal["correctness", "impact", "tests", "single", "critic"]


class ReviewComment(BaseModel):
    """One finding, tied to a line and backed by evidence."""

    file: str = Field(min_length=1)
    line: int = Field(ge=1)
    severity: Severity = "low"
    problem: str = Field(min_length=1)
    # The brief requires evidence from the code supporting the comment. The
    # critic drops comments whose evidence is empty, but parsing keeps them so
    # that "the agent gave no evidence" is measurable rather than invisible.
    evidence: str = ""
    author: str = "single"
    # Set by the critic when it merges duplicates, for auditing.
    merged_from: list[str] = Field(default_factory=list)

    @field_validator("severity", mode="before")
    @classmethod
    def _coerce_severity(cls, value):
        """An unknown severity is downgraded, not fatal."""
        if isinstance(value, str) and value.strip().lower() in SEVERITIES:
            return value.strip().lower()
        return "low"

    @field_validator("line", mode="before")
    @classmethod
    def _coerce_line(cls, value):
        """Models sometimes emit "42", "L42" or "42-45"."""
        if isinstance(value, str):
            match = re.search(r"\d+", value)
            if match:
                return int(match.group(0))
        return value


class PlannerDecision(BaseModel):
    """Which specialists should look at one changed unit."""

    unit: str = Field(min_length=1)
    checks: list[str] = Field(default_factory=list)
    skip_reason: str = ""

    @field_validator("checks", mode="before")
    @classmethod
    def _clean_checks(cls, value):
        if not isinstance(value, list):
            return []
        allowed = {"correctness", "impact", "tests"}
        return [c for c in (str(v).strip().lower() for v in value) if c in allowed]


@dataclass
class ParseOutcome:
    """What came back, and what had to be thrown away to get it."""

    comments: list[ReviewComment] = field(default_factory=list)
    plans: list[PlannerDecision] = field(default_factory=list)
    dropped: int = 0
    raw_was_json: bool = True
    error: str = ""


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json_object(text: str) -> dict | None:
    """Pull the first JSON object out of a model response.

    Tries, in order: a fenced block, the whole string, then the widest
    brace-balanced span. The last of those is what rescues a response with
    prose wrapped around the object, which small models do constantly.
    """
    if not text or not text.strip():
        return None

    candidates: list[str] = []
    fenced = _FENCE.search(text)
    if fenced:
        candidates.append(fenced.group(1))
    candidates.append(text)

    first, last = text.find("{"), text.rfind("}")
    if first != -1 and last > first:
        candidates.append(text[first : last + 1])

    for candidate in candidates:
        try:
            parsed = json.loads(candidate.strip())
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(parsed, dict):
            return parsed
        # A bare list is a common near-miss; wrap it.
        if isinstance(parsed, list):
            return {"comments": parsed}
    return None


def parse_comments(text: str, author: str) -> ParseOutcome:
    """Parse an agent response into review comments."""
    payload = extract_json_object(text)
    if payload is None:
        return ParseOutcome(raw_was_json=False, error="no JSON object in response")

    raw = payload.get("comments", payload.get("findings", []))
    if not isinstance(raw, list):
        return ParseOutcome(raw_was_json=True, error="`comments` was not a list")

    comments: list[ReviewComment] = []
    dropped = 0
    for item in raw:
        if not isinstance(item, dict):
            dropped += 1
            continue
        item.setdefault("author", author)
        try:
            comments.append(ReviewComment.model_validate(item))
        except ValidationError:
            # Missing file/line/problem. Not repairable: a finding with no
            # location cannot be matched against a gold range or shown to a
            # reviewer, so it is not a finding.
            dropped += 1
    return ParseOutcome(comments=comments, dropped=dropped)


def parse_plan(text: str) -> ParseOutcome:
    """Parse the planner response into per-unit check lists."""
    payload = extract_json_object(text)
    if payload is None:
        return ParseOutcome(raw_was_json=False, error="no JSON object in response")

    raw = payload.get("plan", payload.get("units", []))
    if not isinstance(raw, list):
        return ParseOutcome(raw_was_json=True, error="`plan` was not a list")

    plans: list[PlannerDecision] = []
    dropped = 0
    for item in raw:
        if not isinstance(item, dict):
            dropped += 1
            continue
        try:
            plans.append(PlannerDecision.model_validate(item))
        except ValidationError:
            dropped += 1
    return ParseOutcome(plans=plans, dropped=dropped)
