"""Orchestration: a diff plus a repo index in, review comments out.

The five configs the eval compares are all one function with different flags,
deliberately. If each config were its own code path they could diverge for
reasons unrelated to their design, and the comparison would be measuring my
plumbing instead of the architecture.

  A  single,  no context      one call, diff only
  B  single,  context          one call, callers/callees/tests/history
  C  multi,   context          planner -> specialists -> critic
  D  multi,   context, no critic   (a deterministic dedupe still runs; see below)
  E  multi,   context, no callers
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from backend.vectorstore import RepoVectorStore
from reviewer.agents import (
    AgentRun,
    deterministic_critic,
    run_critic,
    run_planner,
    run_single,
    run_specialist,
)
from reviewer.config import MAX_COMMENTS_PER_PR, MAX_UNITS_PER_PR
from reviewer.context import build_context
from reviewer.diff import ChangedUnit, changed_units, hunks_for_lines, parse_diff
from reviewer.llm import LLMClient, UsageTally
from reviewer.schema import ReviewComment

ALL_CHECKS = ("correctness", "impact", "tests")


@dataclass(frozen=True)
class ReviewConfig:
    """One point in the design space being evaluated."""

    name: str
    multi_agent: bool
    include_context: bool = True
    include_callers: bool = True
    use_critic: bool = True
    use_planner: bool = True

    @property
    def label(self) -> str:
        return self.name


CONFIGS: dict[str, ReviewConfig] = {
    "A-single-diff": ReviewConfig(
        "A-single-diff", multi_agent=False, include_context=False),
    "B-single-context": ReviewConfig(
        "B-single-context", multi_agent=False, include_context=True),
    "C-multi-context": ReviewConfig(
        "C-multi-context", multi_agent=True),
    "D-multi-no-critic": ReviewConfig(
        "D-multi-no-critic", multi_agent=True, use_critic=False),
    "E-multi-no-callers": ReviewConfig(
        "E-multi-no-callers", multi_agent=True, include_callers=False),
}


@dataclass
class ReviewResult:
    """A finished review, with everything the eval and the CLI both need."""

    config: str
    comments: list[ReviewComment] = field(default_factory=list)
    units: list[str] = field(default_factory=list)
    skipped_units: list[str] = field(default_factory=list)
    runs: list[AgentRun] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    wall_seconds: float = 0.0
    errors: list[str] = field(default_factory=list)
    candidates_before_critic: int = 0

    def as_dict(self) -> dict:
        return {
            "config": self.config,
            "comments": [c.model_dump() for c in self.comments],
            "units": self.units,
            "skipped_units": self.skipped_units,
            "usage": self.usage,
            "wall_seconds": round(self.wall_seconds, 2),
            "errors": self.errors,
            "candidates_before_critic": self.candidates_before_critic,
            "agent_runs": [
                {
                    "agent": r.agent, "comments": len(r.comments),
                    "dropped": r.dropped, "json_ok": r.json_ok,
                    "salvaged": r.salvaged,
                    "error": r.error, "prompt_chars": r.prompt_chars,
                }
                for r in self.runs
            ],
        }


def collect_units(
    diff_text: str,
    head_files: dict[str, str],
    max_units: int = MAX_UNITS_PER_PR,
) -> tuple[list[ChangedUnit], dict[str, str]]:
    """Changed units across the whole diff, plus each one's hunk text.

    Capped at `max_units`, largest change first: a 40-file PR cannot be sent to
    a 3B model whole, and reviewing the most-changed units is a better use of
    the budget than reviewing the alphabetically first ones.
    """
    units: list[ChangedUnit] = []
    diffs: dict[str, str] = {}

    for file_diff in parse_diff(diff_text):
        content = head_files.get(file_diff.path)
        if content is None:
            continue  # deleted file, or head not supplied
        for unit in changed_units(file_diff, content):
            units.append(unit)
            diffs[unit.unit_id] = hunks_for_lines(file_diff, unit.touched_lines)

    units.sort(key=lambda u: len(u.touched_lines), reverse=True)
    return units[:max_units], diffs


def review(
    diff_text: str,
    head_files: dict[str, str],
    config: ReviewConfig,
    client: LLMClient,
    store: RepoVectorStore | None = None,
    repo_path: Path | None = None,
) -> ReviewResult:
    """Run one config over one diff."""
    started = time.perf_counter()
    tally = UsageTally()
    result = ReviewResult(config=config.name)

    units, diffs = collect_units(diff_text, head_files)
    if not units:
        result.wall_seconds = time.perf_counter() - started
        result.usage = tally.as_dict()
        result.errors.append("no changed units could be mapped from the diff")
        return result

    contexts = [
        build_context(
            unit,
            store if config.include_context else None,
            repo_path=repo_path if config.include_context else None,
            include_callers=config.include_callers,
        )
        for unit in units
    ]
    result.units = [u.unit_id for u in units]

    if not config.multi_agent:
        run = run_single(
            client, contexts, diffs, tally,
            include_context=config.include_context,
            include_callers=config.include_callers,
        )
        result.runs.append(run)
        result.comments = run.comments[:MAX_COMMENTS_PER_PR]
        result.candidates_before_critic = len(run.comments)
        if run.error:
            result.errors.append(f"single: {run.error}")
        result.wall_seconds = time.perf_counter() - started
        result.usage = tally.as_dict()
        return result

    # --- multi-agent ------------------------------------------------------
    plan: dict[str, list[str]] = {}
    if config.use_planner:
        planner = run_planner(client, contexts, diffs, tally)
        result.runs.append(planner)
        if planner.error:
            result.errors.append(f"planner: {planner.error}")
        for decision in planner.plans:
            plan[decision.unit] = decision.checks
        # A planner that returned nothing usable must not silently disable the
        # whole review, so fall back to running everything.
        if not planner.plans:
            result.errors.append("planner returned no usable plan; running all checks")

    candidates: list[ReviewComment] = []
    for context in contexts:
        unit_id = context.unit.unit_id
        checks = plan.get(unit_id, list(ALL_CHECKS)) if plan else list(ALL_CHECKS)

        # Withholding callers makes the impact check unanswerable by design -
        # its prompt tells it to report nothing without callers - so config E
        # does not waste a call on it.
        if not config.include_callers:
            checks = [c for c in checks if c != "impact"]

        if not checks:
            result.skipped_units.append(unit_id)
            continue

        for check in checks:
            run = run_specialist(
                client, check, context, diffs.get(unit_id, ""), tally,
                include_callers=config.include_callers,
            )
            result.runs.append(run)
            if run.error:
                result.errors.append(f"{check}@{unit_id}: {run.error}")
            candidates.extend(run.comments)

    result.candidates_before_critic = len(candidates)

    if config.use_critic:
        critic = run_critic(client, candidates, tally)
        result.runs.append(critic)
        if critic.error:
            result.errors.append(f"critic: {critic.error}")
        # A critic that failed to return JSON must not throw the review away.
        result.comments = (
            critic.comments[:MAX_COMMENTS_PER_PR]
            if critic.comments or not candidates
            else deterministic_critic(candidates)
        )
    else:
        result.comments = deterministic_critic(candidates)

    result.wall_seconds = time.perf_counter() - started
    result.usage = tally.as_dict()
    return result
