"""Repository context for one changed unit: callers, callees, tests, history.

This is the half of the system the eval is really testing. Config A sees the
diff alone; configs B-E see what this module assembles. If repo context does
not change the numbers, the whole premise of building on a code index is wrong,
and the eval should say so.

Callers come from the payload filter the vector store already has: each chunk
stores its callees in a `calls` array, and Qdrant matches a keyword against an
array field if any element matches, so "who calls foo" is one filtered search
for `calls = foo`. That is D3 in DECISIONS.md, verified before being relied on.

Everything here is capped, because a 3B model has a few thousand usable tokens
and an uncapped context silently truncates - which would make a config look bad
for a reason that has nothing to do with its design.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from backend.config import CODE_COLLECTION, GIT_COMMAND_TIMEOUT_SECONDS
from backend.vectorstore import RepoVectorStore
from reviewer.config import (
    MAX_CALLEES_PER_UNIT,
    MAX_CALLERS_PER_UNIT,
    MAX_COMMITS_PER_FILE,
    MAX_SNIPPET_CHARS,
    MAX_TESTS_PER_UNIT,
    TEST_COLLECTION,
)
from reviewer.diff import ChangedUnit


@dataclass
class Snippet:
    """One piece of supporting code, trimmed to the context budget."""

    file: str
    name: str
    start_line: int
    end_line: int
    source: str
    kind: str = "function"

    @property
    def location(self) -> str:
        return f"{self.file}:{self.start_line}-{self.end_line}"

    def rendered(self, limit: int = MAX_SNIPPET_CHARS) -> str:
        body = self.source
        if len(body) > limit:
            body = body[:limit] + "\n# ... truncated"
        return f"{self.location} - {self.kind} {self.name}\n{body}"


@dataclass
class CommitNote:
    short_hash: str
    date: str
    subject: str


@dataclass
class UnitContext:
    """Everything gathered for one changed unit."""

    unit: ChangedUnit
    callers: list[Snippet] = field(default_factory=list)
    callees: list[Snippet] = field(default_factory=list)
    tests: list[Snippet] = field(default_factory=list)
    commits: list[CommitNote] = field(default_factory=list)

    @property
    def has_any(self) -> bool:
        return bool(self.callers or self.callees or self.tests or self.commits)


def _snippet_from_payload(payload: dict) -> Snippet:
    return Snippet(
        file=payload.get("file_path", "?"),
        name=payload.get("name", "?"),
        start_line=payload.get("start_line", 0),
        end_line=payload.get("end_line", 0),
        source=payload.get("source", ""),
        kind=payload.get("kind", "function"),
    )


def find_callers(
    store: RepoVectorStore,
    unit: ChangedUnit,
    limit: int = MAX_CALLERS_PER_UNIT,
) -> list[Snippet]:
    """Chunks whose `calls` array contains this unit's name.

    This is the context the `impact` agent needs: a signature change is only a
    defect if something calls it with the old signature. Without callers, that
    class of bug is invisible no matter how good the model is - which is
    exactly what config E is designed to measure.
    """
    hits = store.search(
        CODE_COLLECTION,
        unit.name,
        top_k=limit * 3,
        filter_field="calls",
        filter_value=unit.name,
    )
    snippets = []
    for hit in hits:
        payload = hit.payload
        # A unit that calls itself, or the unit itself, is not a caller.
        if payload.get("file_path") == unit.file and payload.get("name") == unit.name:
            continue
        snippets.append(_snippet_from_payload(payload))
        if len(snippets) >= limit:
            break
    return snippets


def find_callees(
    store: RepoVectorStore,
    unit: ChangedUnit,
    limit: int = MAX_CALLEES_PER_UNIT,
) -> list[Snippet]:
    """Definitions of the functions this unit calls, by exact name."""
    snippets: list[Snippet] = []
    seen: set[str] = set()
    for name in unit.calls:
        if len(snippets) >= limit:
            break
        if name in seen:
            continue
        seen.add(name)
        hits = store.search(
            CODE_COLLECTION, name, top_k=1,
            filter_field="name", filter_value=name,
        )
        for hit in hits:
            snippets.append(_snippet_from_payload(hit.payload))
    return snippets


def find_tests(
    store: RepoVectorStore,
    unit: ChangedUnit,
    limit: int = MAX_TESTS_PER_UNIT,
) -> list[Snippet]:
    """Tests that exercise this unit, from the dedicated test collection.

    Tried in order of how much it would mean:
      1. a test whose `calls` array names this unit - it really does call it
      2. a semantic search for the unit's name - a test that mentions it

    The first is evidence; the second is a hint. Both are labelled as tests in
    the prompt and the `tests` agent is told not to claim coverage exists
    without seeing it.
    """
    snippets: list[Snippet] = []
    seen: set[str] = set()

    for hit in store.search(
        TEST_COLLECTION, unit.name, top_k=limit * 3,
        filter_field="calls", filter_value=unit.name,
    ):
        key = hit.payload.get("chunk_id", "")
        if key in seen:
            continue
        seen.add(key)
        snippets.append(_snippet_from_payload(hit.payload))
        if len(snippets) >= limit:
            return snippets

    for hit in store.search(TEST_COLLECTION, unit.name, top_k=limit * 2):
        key = hit.payload.get("chunk_id", "")
        if key in seen:
            continue
        seen.add(key)
        snippets.append(_snippet_from_payload(hit.payload))
        if len(snippets) >= limit:
            break
    return snippets


def recent_commits(
    repo_path: Path,
    file_path: str,
    limit: int = MAX_COMMITS_PER_FILE,
) -> list[CommitNote]:
    """The last few commits touching this file, newest first.

    Read from git directly rather than from the commit index: the index holds
    whole-repo history ranked by similarity, and what the reviewer wants is
    "what happened to this file lately", which is a path query, not a search.
    """
    try:
        result = subprocess.run(
            ["git", "log", f"-n{limit}", "--format=%h%x1f%as%x1f%s", "--", file_path],
            cwd=repo_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_COMMAND_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []

    notes = []
    for line in result.stdout.splitlines():
        parts = line.split("\x1f")
        if len(parts) == 3:
            notes.append(CommitNote(short_hash=parts[0], date=parts[1], subject=parts[2]))
    return notes


def build_context(
    unit: ChangedUnit,
    store: RepoVectorStore | None,
    repo_path: Path | None = None,
    include_callers: bool = True,
) -> UnitContext:
    """Assemble the context for one unit.

    `include_callers=False` is config E: everything else the same, callers
    withheld, so the contribution of caller context is isolated rather than
    inferred.
    """
    context = UnitContext(unit=unit)
    if store is None:
        return context

    if include_callers:
        context.callers = find_callers(store, unit)
    context.callees = find_callees(store, unit)
    try:
        context.tests = find_tests(store, unit)
    except Exception:
        # The test collection is optional - a repo indexed before the reviewer
        # existed will not have one, and that must degrade rather than crash.
        context.tests = []
    if repo_path is not None:
        context.commits = recent_commits(repo_path, unit.file)
    return context


def numbered_source(unit, limit: int = MAX_SNIPPET_CHARS * 2) -> str:
    """The unit's source with real line numbers, marking the changed lines.

    This is not cosmetic. Measured on dev: with an unnumbered block and the
    line range stated in prose, the model located 0 of 5 seeded bugs - it
    described the defect correctly and then guessed a line number six or seven
    lines off, which no tolerance could bridge. Prefixing each line with its
    real number took that to 2 of 6. A model cannot cite a line it was never
    shown.
    """
    rendered = []
    for offset, line in enumerate(unit.source.splitlines()):
        number = unit.start_line + offset
        marker = "  <== CHANGED" if number in unit.touched_lines else ""
        rendered.append(f"{number:5}|{line}{marker}")
    text = "\n".join(rendered)
    return text[:limit] if len(text) > limit else text


def render_context(context: UnitContext, include_callers: bool = True) -> str:
    """The context block shown to an agent. Stable ordering, labelled sections."""
    unit = context.unit
    parts = [
        f"File: {unit.file}",
        f"Changed {unit.kind}: {unit.name}"
        + (f" (in {unit.parent})" if unit.parent else ""),
        "Every line below is prefixed with its real line number. Lines the diff "
        "changed are marked CHANGED.",
        "",
        "```",
        numbered_source(unit),
        "```",
    ]

    if include_callers:
        parts.append("")
        if context.callers:
            parts.append(f"CALLERS of {unit.name} ({len(context.callers)}):")
            parts.extend(s.rendered() for s in context.callers)
        else:
            # Said explicitly. "No callers found" is information - it tells the
            # impact agent not to invent one - whereas silence invites a guess.
            parts.append(f"CALLERS of {unit.name}: none found in the index.")

    if context.callees:
        parts.append("")
        parts.append(f"CALLS OUT TO ({len(context.callees)}):")
        parts.extend(s.rendered() for s in context.callees)

    parts.append("")
    if context.tests:
        parts.append(f"RELATED TESTS ({len(context.tests)}):")
        parts.extend(s.rendered() for s in context.tests)
    else:
        parts.append("RELATED TESTS: none found for this unit.")

    if context.commits:
        parts.append("")
        parts.append("RECENT COMMITS TOUCHING THIS FILE:")
        parts.extend(
            f"- {c.short_hash} ({c.date}) {c.subject}" for c in context.commits
        )

    return "\n".join(parts)
