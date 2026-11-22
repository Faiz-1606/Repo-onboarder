"""The seeded-bug dataset: its record shape, and how a case becomes a PR.

A case is stored compactly - repo, commit, file, the unit's position, and the
mutated unit source - rather than as whole file contents. Materialising it
reconstructs the full head file from the pinned clone and rebuilds the diff.
That keeps `dataset.jsonl` small enough to read in a review, and it means a
case is reproducible from the clone script plus this file, with no megabytes of
vendored upstream source.

The "PR" for a case is:

    base = the real commit's parent version of the file
    head = the real commit's version, with one bug injected

so the diff a reviewer sees contains the real change *and* the seeded bug, and
has to pick the bug out. A clean case is the same real commit with nothing
injected, which is what measures false positives.
"""

from __future__ import annotations

import difflib
import json
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

EVAL_ROOT = Path(__file__).resolve().parent
REPOS_DIR = EVAL_ROOT.parent / "repos"


@dataclass
class Case:
    """One evaluation PR."""

    id: str
    repo: str
    commit: str
    file: str
    language: str
    unit_name: str
    # Position of the changed unit inside the *real* head file.
    unit_start: int
    unit_end: int
    # None for a clean case.
    bug_type: str | None = None
    bug_description: str = ""
    # The unit's source after injection. Empty for a clean case.
    mutated_unit_source: str = ""
    # Gold location, absolute lines in the materialised (mutated) head file.
    gold_start: int | None = None
    gold_end: int | None = None
    split: str = "dev"

    @property
    def is_clean(self) -> bool:
        return self.bug_type is None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class MaterialisedCase:
    """A case turned back into something the reviewer can be run on."""

    case: Case
    diff_text: str
    head_files: dict[str, str]
    base_content: str
    head_content: str


def git_show(repo: str, revision: str, path: str | None = None) -> str | None:
    """`git show rev:path`, or the commit's own output when path is None."""
    target = f"{revision}:{path}" if path else revision
    try:
        result = subprocess.run(
            ["git", "-C", str(REPOS_DIR / repo), "show", target],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def make_diff(path: str, base: str, head: str, context_lines: int = 3) -> str:
    """A git-style unified diff between two versions of one file."""
    body = "".join(
        difflib.unified_diff(
            base.splitlines(keepends=True),
            head.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=context_lines,
        )
    )
    if not body:
        return ""
    return f"diff --git a/{path} b/{path}\n{body}"


def materialise(case: Case) -> MaterialisedCase | None:
    """Rebuild the PR for a case from the pinned clone.

    Returns None when the clone is missing or the commit is unreachable, so the
    harness can report "N cases could not be materialised" rather than
    silently scoring fewer.
    """
    base_content = git_show(case.repo, f"{case.commit}^", case.file)
    head_content = git_show(case.repo, case.commit, case.file)
    if base_content is None or head_content is None:
        return None

    if case.is_clean:
        mutated_head = head_content
    else:
        lines = head_content.splitlines()
        if case.unit_end > len(lines):
            return None
        mutated_head = "\n".join(
            lines[: case.unit_start - 1]
            + case.mutated_unit_source.splitlines()
            + lines[case.unit_end :]
        )
        if head_content.endswith("\n"):
            mutated_head += "\n"

    diff_text = make_diff(case.file, base_content, mutated_head)
    if not diff_text:
        return None

    return MaterialisedCase(
        case=case,
        diff_text=diff_text,
        head_files={case.file: mutated_head},
        base_content=base_content,
        head_content=mutated_head,
    )


def load_cases(path: Path) -> list[Case]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(Case(**json.loads(line)))
    return rows


def save_cases(cases: list[Case], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(c.as_dict()) for c in cases) + "\n",
        encoding="utf-8",
    )
