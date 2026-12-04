"""Unified diff -> the functions and classes the diff actually changed.

Two steps, and the second is the one that matters.

Parsing a unified diff is mechanical. The useful part is mapping each hunk onto
the *units* it touches, because a reviewer that is handed raw hunks has to
reason about code it cannot see - the body above the hunk, the signature, the
docstring. Mapping to whole functions gives each agent one coherent thing to
read.

Line numbers in a hunk header refer to the **head** version of the file, so
units are computed by parsing the head content, not by consulting the index.
The index holds the base revision; using it here would be off by exactly
whatever the diff shifted. That is D4 in docs/reviewer/DECISIONS.md.
"""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from chunkers.code_chunk import CodeChunk
from chunkers.repo import LANGUAGE_BY_SUFFIX, chunk_file

HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
DIFF_GIT = re.compile(r"^diff --git a/(.+?) b/(.+)$")


@dataclass
class Hunk:
    """One @@ block, with the head-side lines it adds or keeps."""

    old_start: int
    new_start: int
    # Head-side line numbers that the diff ADDED. These are what a reviewer
    # should look at; context lines are shown but are not the change.
    added_lines: list[int] = field(default_factory=list)
    # Head-side line numbers immediately around a deletion. A pure deletion
    # adds no lines, so without this a removed None-check would map to no unit
    # at all - which is one of the seeded bug types, so it has to work.
    deletion_anchors: list[int] = field(default_factory=list)
    text: str = ""

    @property
    def touched_lines(self) -> list[int]:
        return sorted(set(self.added_lines) | set(self.deletion_anchors))


@dataclass
class FileDiff:
    """One file's hunks, plus how the diff describes it."""

    path: str
    hunks: list[Hunk] = field(default_factory=list)
    is_new: bool = False
    is_deleted: bool = False

    @property
    def touched_lines(self) -> list[int]:
        lines: set[int] = set()
        for hunk in self.hunks:
            lines.update(hunk.touched_lines)
        return sorted(lines)


@dataclass
class ChangedUnit:
    """A function or class the diff changed, with its head source."""

    file: str
    name: str
    kind: str
    parent: str | None
    start_line: int
    end_line: int
    source: str
    docstring: str | None
    calls: list[str]
    touched_lines: list[int]

    @property
    def unit_id(self) -> str:
        qualified = f"{self.parent}.{self.name}" if self.parent else self.name
        return f"{self.file}::{qualified}"

    @property
    def line_count(self) -> int:
        return self.end_line - self.start_line + 1


def parse_diff(diff_text: str) -> list[FileDiff]:
    """Parse a unified diff into per-file hunks.

    Written against stdlib rather than a diff library: the only thing needed is
    head-side line numbers, and a parser small enough to read is easier to
    trust than a dependency whose line-numbering conventions have to be checked.
    """
    files: list[FileDiff] = []
    current: FileDiff | None = None
    hunk: Hunk | None = None
    new_line = 0

    for line in diff_text.splitlines():
        git_header = DIFF_GIT.match(line)
        if git_header:
            current = FileDiff(path=git_header.group(2))
            files.append(current)
            hunk = None
            continue

        if current is None:
            # Some diffs omit the `diff --git` line and start at `---`/`+++`.
            if line.startswith("+++ "):
                path = line[4:].strip()
                path = path[2:] if path.startswith("b/") else path
                if path != "/dev/null":
                    current = FileDiff(path=path)
                    files.append(current)
            continue

        if line.startswith("--- ") and line[4:].strip() in ("/dev/null", "a//dev/null"):
            current.is_new = True
            continue
        if line.startswith("+++ ") and line[4:].strip() == "/dev/null":
            current.is_deleted = True
            continue
        if line.startswith(("--- ", "+++ ", "index ", "similarity ", "rename ",
                            "new file", "deleted file", "old mode", "new mode",
                            "Binary files")):
            if line.startswith("new file"):
                current.is_new = True
            if line.startswith("deleted file"):
                current.is_deleted = True
            continue

        header = HUNK_HEADER.match(line)
        if header:
            hunk = Hunk(
                old_start=int(header.group(1)),
                new_start=int(header.group(3)),
                text=line,
            )
            current.hunks.append(hunk)
            new_line = hunk.new_start
            continue

        if hunk is None:
            continue

        hunk.text += "\n" + line
        if line.startswith("+"):
            hunk.added_lines.append(new_line)
            new_line += 1
        elif line.startswith("-"):
            # A deleted line occupies no head line. Anchor on the head line it
            # was removed from, clamped to at least 1.
            hunk.deletion_anchors.append(max(1, new_line - 1))
            hunk.deletion_anchors.append(new_line)
        else:
            new_line += 1

    return [f for f in files if f.hunks or f.is_new or f.is_deleted]


def chunk_head_source(path: str, content: str) -> list[CodeChunk]:
    """Parse one file's head content with the project's own chunkers.

    The chunkers read from disk, so the content is written to a temp file with
    the right suffix rather than duplicating the AST and tree-sitter logic
    here. Reusing them is the point: the reviewer must agree with the index
    about what a unit is.
    """
    suffix = Path(path).suffix.lower()
    language = LANGUAGE_BY_SUFFIX.get(suffix)
    if language is None:
        return []

    with tempfile.TemporaryDirectory(prefix="reviewer_head_") as tmp:
        scratch = Path(tmp) / Path(path).name
        try:
            scratch.write_text(content, encoding="utf-8")
        except OSError:
            return []
        chunks = chunk_file(scratch, language)

    # chunk_file stamps the temp path; rewrite to the repo-relative one.
    for chunk in chunks:
        chunk.file_path = path
    return chunks


def changed_units(
    file_diff: FileDiff,
    head_content: str,
    max_unit_lines: int = 400,
) -> list[ChangedUnit]:
    """The units in `head_content` that `file_diff` touched.

    A class chunk spans its methods, so a one-line change inside a method
    overlaps both. The method is the better unit to review - it is specific and
    small - so when a touched line falls inside both, the *smallest* enclosing
    unit wins and the enclosing class is dropped. Without that the reviewer
    would be handed a 1500-line class for a two-line change.
    """
    touched = file_diff.touched_lines
    if not touched:
        return []

    chunks = chunk_head_source(file_diff.path, head_content)
    if not chunks:
        return []

    units: list[ChangedUnit] = []
    for line in touched:
        enclosing = [
            c for c in chunks
            if c.start_line <= line <= c.end_line
            and c.kind != "module_docstring"
        ]
        if not enclosing:
            continue
        smallest = min(enclosing, key=lambda c: c.end_line - c.start_line)
        if smallest.end_line - smallest.start_line + 1 > max_unit_lines:
            # A unit this large is usually a whole class or a generated file;
            # sending it would crowd out everything else in the prompt.
            continue
        units.append((smallest, line))

    # Group the touched lines per unit, preserving first-seen order.
    merged: dict[str, ChangedUnit] = {}
    for chunk, line in units:
        key = f"{chunk.file_path}::{chunk.parent or ''}.{chunk.name}::{chunk.start_line}"
        existing = merged.get(key)
        if existing is None:
            merged[key] = ChangedUnit(
                file=chunk.file_path,
                name=chunk.name,
                kind=chunk.kind,
                parent=chunk.parent,
                start_line=chunk.start_line,
                end_line=chunk.end_line,
                source=chunk.source,
                docstring=chunk.docstring,
                calls=list(chunk.calls),
                touched_lines=[line],
            )
        elif line not in existing.touched_lines:
            existing.touched_lines.append(line)

    for unit in merged.values():
        unit.touched_lines.sort()
    return list(merged.values())


def hunks_for_lines(file_diff: FileDiff, lines: list[int]) -> str:
    """The raw hunk text covering any of `lines`, for showing the agent."""
    wanted = set(lines)
    parts = [h.text for h in file_diff.hunks if wanted & set(h.touched_lines)]
    return "\n".join(parts)
