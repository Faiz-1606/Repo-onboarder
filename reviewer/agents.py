"""The agents. Each is one LLM call with its own system prompt and JSON schema.

Design notes that matter for the eval:

* Prompts are short and concrete. A 3B model follows three rules and ignores
  ten, so each specialist is told what to look for, what not to look for, and
  what shape to answer in - nothing else.
* Every specialist is told to report the line number from the head listing it
  was shown. Matching against a gold range depends on that, and a model asked
  for "the line" without being told which numbering will cheerfully invent one.
* Each specialist is given a short list of defect kinds. That is not to make
  the eval easy - the seeded bug types come from the brief, and a reviewer told
  to look for "bugs" in the abstract finds style nits instead.
* The single-agent baseline gets the *same* context and the *same* schema, so
  the comparison is between one call and several, not between two different
  amounts of information.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from reviewer.config import MAX_COMMENTS_PER_PR
from reviewer.context import UnitContext, render_context
from reviewer.llm import LLMClient, UsageTally
from reviewer.schema import (
    PlannerDecision,
    ReviewComment,
    parse_comments,
    parse_plan,
)

COMMENT_SCHEMA = (
    '{"comments": [{"file": "<path>", "line": <int>, '
    '"severity": "high"|"medium"|"low", '
    '"problem": "<one sentence>", "evidence": "<the code or context that shows it>"}]}'
)

_LINE_RULE = (
    "Use the head line numbers shown in the listing. If you cannot point at a "
    "specific line, do not report the issue. Report nothing rather than guessing."
)

PLANNER_SYSTEM = f"""You plan a code review. For each changed unit, choose which checks are worth running.

Checks:
- "correctness": the logic may be wrong (bad condition, off-by-one, missing null check, wrong variable or operator, removed error handling).
- "impact": the signature, return type or behaviour changed, so callers may break.
- "tests": behaviour changed and the tests may not cover it.

Skip a unit entirely (empty checks) only if the change is cosmetic: a comment, a
docstring, a rename with no behaviour change, formatting, or an import reorder.

Reply with ONLY JSON:
{{"plan": [{{"unit": "<unit id exactly as given>", "checks": ["correctness"], "skip_reason": ""}}]}}"""

CORRECTNESS_SYSTEM = f"""You review one changed function for logic defects.

Look only for:
- a missing None/null/empty check on something that is then used
- an off-by-one or wrong boundary in an index, slice or range
- a wrong comparison operator (< for <=, == for !=, reversed order)
- a wrong variable used (a similarly named one, or a stale one)
- swapped or reordered arguments at a call site
- removed or swallowed error handling

Do not report style, naming, typing, performance, or missing documentation.
{_LINE_RULE}

Reply with ONLY JSON:
{COMMENT_SCHEMA}"""

IMPACT_SYSTEM = f"""You decide whether a change breaks the code that calls it.

You are given the changed function and its CALLERS. Report an issue only when a
caller shown to you would actually break or misbehave: the parameter list
changed, a parameter's meaning changed, the return type or shape changed, or an
exception is now raised or no longer raised.

If the CALLERS section says none were found, you cannot show impact: report
nothing. Do not speculate about callers you were not shown.
{_LINE_RULE}

Reply with ONLY JSON:
{COMMENT_SCHEMA}"""

TESTS_SYSTEM = f"""You judge test coverage for one changed function.

You are given the change and any RELATED TESTS that were found. Report an issue
only when the behaviour changed and the tests shown do not cover the new
behaviour, or a test that clearly pins the old behaviour was not updated.

If no tests were found, say so as a single comment on the changed line. Do not
claim a test exists that you were not shown, and do not ask for tests for a
cosmetic change.
{_LINE_RULE}

Reply with ONLY JSON:
{COMMENT_SCHEMA}"""

CRITIC_SYSTEM = f"""You are the editor of a code review. You do not find new issues.

Given candidate comments, produce the final list:
1. Drop any comment whose evidence does not point at something concrete in the
   code or context provided. Vague concerns are not review comments.
2. Merge duplicates - comments about the same defect on the same or adjacent
   lines become one, keeping the clearest wording and the highest severity.
3. Drop anything that is style, naming, formatting or documentation only.
4. Rank by severity, most serious first.
5. Keep at most {MAX_COMMENTS_PER_PR} comments.

Keep the file and line of the comment you kept. Do not invent new comments.

Reply with ONLY JSON:
{COMMENT_SCHEMA}"""

SINGLE_SYSTEM = f"""You review a pull request diff and report real defects.

Look for logic defects (missing None/null checks, off-by-one and wrong
boundaries, wrong comparison operators, wrong variable used, swapped arguments,
removed error handling), changes that break callers (signature, return type or
behaviour), and changed behaviour with no test coverage.

Do not report style, naming, typing, performance, or missing documentation.
Drop anything you cannot back with the code or context shown.
{_LINE_RULE}
Keep at most {MAX_COMMENTS_PER_PR} comments, most serious first.

Reply with ONLY JSON:
{COMMENT_SCHEMA}"""


@dataclass
class AgentRun:
    """One agent call: what it produced and what it cost."""

    agent: str
    comments: list[ReviewComment] = field(default_factory=list)
    plans: list[PlannerDecision] = field(default_factory=list)
    dropped: int = 0
    json_ok: bool = True
    error: str = ""
    prompt_chars: int = 0


def _unit_block(context: UnitContext, include_callers: bool, diff_text: str) -> str:
    rendered = render_context(context, include_callers=include_callers)
    return f"{rendered}\n\nDIFF HUNK(S) FOR THIS UNIT:\n```\n{diff_text}\n```"


def run_planner(
    client: LLMClient,
    contexts: list[UnitContext],
    diffs: dict[str, str],
    tally: UsageTally,
) -> AgentRun:
    """Decide which specialists to run per unit."""
    blocks = []
    for context in contexts:
        unit = context.unit
        blocks.append(
            f"UNIT {unit.unit_id}\n"
            f"kind: {unit.kind}, changed lines: {unit.touched_lines}\n"
            f"```\n{unit.source[:800]}\n```\n"
            f"diff:\n```\n{diffs.get(unit.unit_id, '')[:600]}\n```"
        )
    user = "Changed units:\n\n" + "\n\n".join(blocks)
    result = client.complete(PLANNER_SYSTEM, user, agent="planner")
    tally.add("planner", result)

    outcome = parse_plan(result.text)
    return AgentRun(
        agent="planner",
        plans=outcome.plans,
        dropped=outcome.dropped,
        json_ok=outcome.raw_was_json,
        error=result.error or outcome.error,
        prompt_chars=len(user),
    )


_SPECIALISTS = {
    "correctness": CORRECTNESS_SYSTEM,
    "impact": IMPACT_SYSTEM,
    "tests": TESTS_SYSTEM,
}


def run_specialist(
    client: LLMClient,
    check: str,
    context: UnitContext,
    diff_text: str,
    tally: UsageTally,
    include_callers: bool = True,
) -> AgentRun:
    """Run one specialist over one unit."""
    system = _SPECIALISTS[check]
    user = _unit_block(context, include_callers, diff_text)
    result = client.complete(system, user, agent=check)
    tally.add(check, result)

    outcome = parse_comments(result.text, author=check)
    return AgentRun(
        agent=check,
        comments=outcome.comments,
        dropped=outcome.dropped,
        json_ok=outcome.raw_was_json,
        error=result.error or outcome.error,
        prompt_chars=len(user),
    )


def run_critic(
    client: LLMClient,
    candidates: list[ReviewComment],
    tally: UsageTally,
) -> AgentRun:
    """Deduplicate, drop unevidenced comments, rank and cap."""
    if not candidates:
        return AgentRun(agent="critic")

    listing = "\n".join(
        f'{i + 1}. file={c.file} line={c.line} severity={c.severity} '
        f'author={c.author}\n   problem: {c.problem}\n   evidence: {c.evidence[:300]}'
        for i, c in enumerate(candidates)
    )
    user = f"Candidate comments ({len(candidates)}):\n\n{listing}"
    result = client.complete(CRITIC_SYSTEM, user, agent="critic")
    tally.add("critic", result)

    outcome = parse_comments(result.text, author="critic")
    return AgentRun(
        agent="critic",
        comments=outcome.comments,
        dropped=outcome.dropped,
        json_ok=outcome.raw_was_json,
        error=result.error or outcome.error,
        prompt_chars=len(user),
    )


def run_single(
    client: LLMClient,
    contexts: list[UnitContext],
    diffs: dict[str, str],
    tally: UsageTally,
    include_context: bool = True,
    include_callers: bool = True,
) -> AgentRun:
    """The baseline: one call, same schema, same context.

    `include_context=False` is config A - diff only. It is the honest floor:
    if the repo index adds nothing, config A matches config B and the index is
    not earning its place in this feature.
    """
    blocks = []
    for context in contexts:
        unit = context.unit
        diff_text = diffs.get(unit.unit_id, "")
        if include_context:
            blocks.append(_unit_block(context, include_callers, diff_text))
        else:
            blocks.append(
                f"File: {unit.file}\n"
                f"DIFF HUNK(S):\n```\n{diff_text}\n```"
            )
    user = "Review this pull request.\n\n" + "\n\n---\n\n".join(blocks)
    result = client.complete(SINGLE_SYSTEM, user, agent="single")
    tally.add("single", result)

    outcome = parse_comments(result.text, author="single")
    return AgentRun(
        agent="single",
        comments=outcome.comments,
        dropped=outcome.dropped,
        json_ok=outcome.raw_was_json,
        error=result.error or outcome.error,
        prompt_chars=len(user),
    )


def deterministic_critic(
    candidates: list[ReviewComment],
    cap: int = MAX_COMMENTS_PER_PR,
) -> list[ReviewComment]:
    """Dedupe/rank/cap without a model call.

    Used when the critic agent is disabled (config D) so that config D is
    "multi-agent minus the critic *agent*" rather than "multi-agent minus any
    deduplication at all". Without this, D would look worse purely because the
    same defect found by two specialists counts twice, which measures nothing.
    """
    order = {"high": 0, "medium": 1, "low": 2}
    merged: dict[tuple[str, int], ReviewComment] = {}
    for comment in sorted(candidates, key=lambda c: order.get(c.severity, 3)):
        # Adjacent lines about the same file are treated as the same defect.
        key = (comment.file, comment.line // 3)
        if key not in merged:
            merged[key] = comment
        else:
            kept = merged[key]
            if comment.author not in kept.merged_from:
                kept.merged_from.append(comment.author)
    ranked = sorted(merged.values(), key=lambda c: order.get(c.severity, 3))
    return ranked[:cap]
