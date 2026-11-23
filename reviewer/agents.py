"""The agents. Each is one LLM call with its own system prompt and JSON schema.

Design notes that matter for the eval, several learned the hard way on dev:

* **Lines are numbered in the listing and the prompts insist on using them.**
  Without it the model described defects correctly then attached them to a line
  six or seven off, which no tolerance can bridge: 0 of 5 located became 2 of 6
  from numbering alone.
* **Every changed line, not the biggest change.** A small model stops after the
  largest edit in a diff, and a seeded bug is usually not the largest edit.
* **The critic selects, it does not rewrite.** It returns indices and the final
  comments are reassembled from the originals. When it was allowed to emit
  comments itself it paraphrased them into the specialists' own question
  vocabulary, turning a correct diagnosis of swapped arguments into "deleted a
  guard" and destroying the finding.
* **The single-agent baseline gets the same context, schema and improvements**,
  so the comparison is one call versus several and not two different prompts.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from reviewer.config import MAX_COMMENTS_PER_PR
from reviewer.context import UnitContext, numbered_source, render_context
from reviewer.llm import LLMClient, UsageTally
from reviewer.schema import (
    PlannerDecision,
    ReviewComment,
    extract_json_object,
    parse_comments,
    parse_plan,
)

COMMENT_SCHEMA = (
    '{"comments": [{"file": "<path>", "line": <int>, '
    '"severity": "high"|"medium"|"low", '
    '"problem": "<one sentence naming the defect and what it breaks>", '
    '"evidence": "<the code or context that shows it>"}]}'
)

_LINE_RULE = (
    "Every line of the code is prefixed with its real line number. ALWAYS "
    "report the number shown at the start of the offending line. Never guess or "
    "recompute a line number. If you cannot point at a specific numbered line, "
    "report nothing rather than guessing."
)

_EVERY_LINE_RULE = (
    "The diff may contain SEVERAL separate changes. Examine EVERY line marked "
    "CHANGED and report EVERY defect you find. Do not stop after the first or "
    "largest change."
)

_DEFECT_QUESTIONS = """- did this edit delete a guard, null check or validation that used to run?
- did it move a boundary, index, slice or range by one?
- did it flip a comparison so the condition now means the opposite?
- did it substitute a different variable than the one intended?
- did it reorder or swap the arguments passed to a call?
- did it remove or silence error handling?
- did it drop a parameter that callers still pass?"""

PLANNER_SYSTEM = """You plan a code review. For each changed unit, choose which checks are worth running.

Checks:
- "correctness": the logic may be wrong (deleted check, off-by-one, flipped comparison, wrong variable, swapped arguments, removed error handling).
- "impact": the signature, return type or behaviour changed, so callers may break.
- "tests": behaviour changed and the tests may not cover it.

Skip a unit entirely (empty checks) only if the change is cosmetic: a comment, a
docstring, a rename with no behaviour change, formatting, or an import reorder.
When in doubt, include the check rather than skipping it.

Reply with ONLY JSON:
{"plan": [{"unit": "<unit id exactly as given>", "checks": ["correctness"], "skip_reason": ""}]}"""

CORRECTNESS_SYSTEM = f"""You review one changed function for logic defects.

{_EVERY_LINE_RULE}

For each CHANGED line, ask these questions and answer only about that line:
{_DEFECT_QUESTIONS}

Report a comment only when the answer is yes for a specific changed line, and
name the consequence. Quote the actual expression you object to in the evidence,
so the defect is identifiable from the comment alone.

Do not report style, naming, typing, performance, or missing documentation. Do
not report that something "could" be a problem without naming what breaks.
{_LINE_RULE}

Reply with ONLY JSON:
{COMMENT_SCHEMA}"""

IMPACT_SYSTEM = f"""You decide whether a change breaks the code that calls it.

You are given the changed function and its CALLERS. Report an issue only when a
caller shown to you would actually break or misbehave: the parameter list
changed, a parameter's meaning changed, the return type or shape changed, or an
exception is now raised or no longer raised.

Name the caller you mean and what it passes. If the CALLERS section says none
were found, you cannot show impact: report nothing. Do not speculate about
callers you were not shown.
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

CRITIC_SYSTEM = f"""You are the editor of a code review. You do not find new issues and you do not reword them.

You are given numbered candidate comments. Decide which to KEEP, listed in
order of severity, most serious first.

Drop a comment if:
- its evidence does not point at something concrete in the code shown
- it duplicates another comment about the same defect on the same or an
  adjacent line - keep whichever states the defect more precisely
- it is about style, naming, formatting or documentation only

Keep at most {MAX_COMMENTS_PER_PR}. Refer to comments ONLY by their number.
Do not restate, summarise or reword them.

Reply with ONLY JSON:
{{"keep": [<numbers, best first>], "dropped_reason": "<short note>"}}"""

SINGLE_SYSTEM = f"""You review a pull request diff and report real defects.

{_EVERY_LINE_RULE}

For each CHANGED line, ask:
{_DEFECT_QUESTIONS}

Also consider whether the change breaks a caller shown to you, and whether
changed behaviour has no test covering it.

Report a comment only when the answer is yes for a specific changed line, and
name the consequence. Quote the actual expression you object to in the evidence.
Do not report style, naming, typing, performance, or missing documentation.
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
    # True when the response was unparseable as JSON and the comments were
    # recovered field-by-field. Counted so a config cannot lean on the
    # salvage path without the report saying so.
    salvaged: bool = False


def deterministic_critic(
    candidates: list[ReviewComment],
    cap: int = MAX_COMMENTS_PER_PR,
) -> list[ReviewComment]:
    """Dedupe, rank and cap without a model call.

    Two jobs. It is config D's triage, so D is "multi-agent minus the critic
    *agent*" rather than "minus any deduplication at all" - without it D would
    look worse purely because one defect found by two specialists counts twice.
    It is also the fallback when the critic returns nothing usable, so a
    malformed critic response cannot discard an entire review.
    """
    order = {"high": 0, "medium": 1, "low": 2}
    merged: dict[tuple[str, int], ReviewComment] = {}
    for comment in sorted(candidates, key=lambda c: order.get(c.severity, 3)):
        # Adjacent lines in one file are treated as the same defect.
        key = (comment.file, comment.line // 3)
        if key not in merged:
            merged[key] = comment
        else:
            kept = merged[key]
            if comment.author not in kept.merged_from:
                kept.merged_from.append(comment.author)
    ranked = sorted(merged.values(), key=lambda c: order.get(c.severity, 3))
    return ranked[:cap]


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
        salvaged=outcome.salvaged,
        error=result.error or outcome.error,
        prompt_chars=len(user),
    )


def run_critic(
    client: LLMClient,
    candidates: list[ReviewComment],
    tally: UsageTally,
) -> AgentRun:
    """Deduplicate, drop unevidenced comments, rank and cap - by SELECTION.

    The critic returns indices and the final comments are reassembled here from
    the originals. An earlier version let it emit the comments itself and it
    paraphrased them into the specialists' question vocabulary: a specialist
    that had correctly identified `isinstance(basestring, data)` as swapped
    arguments came back as "deleted a guard". The finding was right and the
    rewording destroyed it. Letting a small model choose is fine; letting it
    rewrite content it was only asked to triage is not.
    """
    if not candidates:
        return AgentRun(agent="critic")

    listing = "\n".join(
        f"{i + 1}. file={c.file} line={c.line} severity={c.severity} "
        f"author={c.author}\n   problem: {c.problem}\n   evidence: {c.evidence[:300]}"
        for i, c in enumerate(candidates)
    )
    user = f"Candidate comments ({len(candidates)}):\n\n{listing}"
    result = client.complete(CRITIC_SYSTEM, user, agent="critic")
    tally.add("critic", result)

    payload = extract_json_object(result.text) or {}
    raw_keep = payload.get("keep", [])
    if not isinstance(raw_keep, list):
        raw_keep = []

    kept: list[ReviewComment] = []
    seen: set[int] = set()
    for item in raw_keep:
        try:
            index = int(str(item).strip()) - 1
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(candidates) and index not in seen:
            seen.add(index)
            kept.append(candidates[index])

    error = result.error
    if not kept:
        kept = deterministic_critic(candidates)
        error = error or "critic returned no usable selection; used deterministic triage"

    return AgentRun(
        agent="critic",
        comments=kept[:MAX_COMMENTS_PER_PR],
        dropped=max(0, len(candidates) - len(kept)),
        json_ok=bool(payload),
        error=error,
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

    `include_context=False` is config A - diff only. It is the honest floor: if
    the repo index adds nothing, config A matches config B and the index is not
    earning its place in this feature.
    """
    blocks = []
    for context in contexts:
        unit = context.unit
        diff_text = diffs.get(unit.unit_id, "")
        if include_context:
            blocks.append(_unit_block(context, include_callers, diff_text))
        else:
            # Diff only, but still numbered. Withholding line numbers from the
            # baseline would handicap it on line attribution, which has nothing
            # to do with repo context and would confound the comparison.
            blocks.append(
                f"File: {unit.file}\n"
                "Every line below is prefixed with its real line number. Lines "
                "the diff changed are marked CHANGED.\n\n"
                f"```\n{numbered_source(unit)}\n```\n\n"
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
        salvaged=outcome.salvaged,
        error=result.error or outcome.error,
        prompt_chars=len(user),
    )
