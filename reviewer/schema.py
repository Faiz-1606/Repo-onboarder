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
    # True when strict JSON parsing failed and the comments below were
    # recovered field-by-field instead. Reported, so a config that only looks
    # good because of the salvage path cannot hide behind it.
    salvaged: bool = False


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
        for attempt in (candidate, repair_unescaped_quotes(candidate)):
            if attempt is None:
                continue
            try:
                parsed = json.loads(attempt.strip())
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(parsed, dict):
                return parsed
            # A bare list is a common near-miss; wrap it.
            if isinstance(parsed, list):
                return {"comments": parsed}
    return None


def repair_unescaped_quotes(text: str) -> str | None:
    """Escape quote characters that appear *inside* a JSON string value.

    A reviewer quotes code, and code contains quotes. Models write

        "evidence": "return endpoint.rpartition(".")[1]"

    which is complete, well-intentioned, and not valid JSON. Measured on the
    local holdout run: 43 of 59 unparseable responses were whole, correctly
    closed JSON objects rejected for exactly this. Every one of them was a
    review the harness threw away, so the loss landed on recall and looked
    like the model failing to find bugs.

    The rule: a `"` inside a string ends that string only if the next
    non-whitespace character is one of `,:}]` - the only things that can
    legally follow a string in JSON. Anything else means the model was
    quoting, and the character is escaped instead.

    Returns None when nothing needed changing, so the caller does not parse
    the same text twice.
    """
    out: list[str] = []
    in_string = False
    escaped = False
    changed = False

    for index, char in enumerate(text):
        if not in_string:
            out.append(char)
            if char == '"':
                in_string = True
            continue

        if escaped:
            out.append(char)
            escaped = False
            continue

        if char == "\\":
            out.append(char)
            escaped = True
            continue

        if char == '"':
            following = text[index + 1:]
            nxt = following.lstrip()[:1]
            if nxt in (",", ":", "}", "]", ""):
                out.append(char)
                in_string = False
            else:
                # A quote the model meant literally.
                out.append('\\"')
                changed = True
            continue

        out.append(char)

    return "".join(out) if changed else None


_FIELD_KEY = re.compile(
    r'"(file|line|severity|problem|evidence)"\s*:\s*', re.IGNORECASE
)


def salvage_comments(text: str) -> list[dict]:
    """Recover comment fields positionally when the JSON will not parse.

    The last resort, and it exists because the quote-escaping repair above
    cannot win in general. A reviewer quoting code writes things like

        "evidence": "return filename.lower().endswith((".html", ".htm"))"

    where an embedded `".html",` is character-for-character what a legitimate
    string end followed by a comma looks like. No local rule can tell those
    apart, so this stops trying to fix the syntax and reads the fields by
    position instead: everything between one known key and the next belongs to
    the first key, whatever quotes it contains.

    That is only safe because this schema is fixed and flat. It is not a
    general JSON parser and is not used as one.
    """
    hits = list(_FIELD_KEY.finditer(text))
    if not hits:
        return []

    records: list[dict] = []
    current: dict = {}
    for index, match in enumerate(hits):
        key = match.group(1).lower()
        start = match.end()
        end = hits[index + 1].start() if index + 1 < len(hits) else len(text)
        value = text[start:end]

        value = value.strip()
        if value.startswith('"') and value.count('"') >= 2:
            # Take everything between the first quote and the LAST one. The
            # value's own closing quote is the last one before the structural
            # tail, so this keeps embedded quotes and drops the `",\n    {` of
            # the next object without having to recognise it.
            value = value[1:value.rfind('"')]
        else:
            # An unquoted value - a number, usually. Only container
            # punctuation can follow it.
            while value and value[-1] in ",{}[]\n\r\t ":
                value = value[:-1].rstrip()

        if key in current:
            # Keys repeat, so a repeat means the next comment has started.
            records.append(current)
            current = {}
        current[key] = value

    if current:
        records.append(current)
    return records


def parse_comments(text: str, author: str) -> ParseOutcome:
    """Parse an agent response into review comments."""
    payload = extract_json_object(text)
    salvaged = False
    if payload is None:
        rescued = salvage_comments(text)
        if not rescued:
            return ParseOutcome(
                raw_was_json=False, error="no JSON object in response"
            )
        payload = {"comments": rescued}
        salvaged = True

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
    return ParseOutcome(comments=comments, dropped=dropped, salvaged=salvaged)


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
