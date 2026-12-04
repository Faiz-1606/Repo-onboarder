"""Inject exactly one seeded bug into a function's source. Deterministic.

Each mutator takes the head source of one changed unit and returns the mutated
source, the line range it changed, and a human description - or None when it
does not apply, so the dataset builder can try the next candidate rather than
forcing a bad injection.

Two invariants every injection must satisfy, both checked by `apply_mutation`:

1. **Still parses.** A bug that breaks the syntax is not a logic bug; any
   reviewer, and most linters, would catch it for the wrong reason. For Python
   this is `ast.parse`; for TypeScript it is a brace/paren balance check, which
   is the most that is cheap without a full parse.
2. **Changed something, and not too much.** The mutated source must differ, and
   differ on a small number of lines. A mutator that rewrote half the function
   would make the gold range meaningless.

The gold range is the mutated line(s) in the *mutated* file's numbering, which
is what a reviewer looking at the PR would cite.
"""

from __future__ import annotations

import ast
import difflib
import re
from dataclasses import dataclass

BUG_TYPES = (
    "removed_null_check",
    "off_by_one",
    "swapped_arguments",
    "wrong_comparison_operator",
    "wrong_variable",
    "deleted_error_handling",
    "signature_change",
)


@dataclass
class Mutation:
    """One injected bug."""

    bug_type: str
    source: str
    start_line: int   # 1-based, relative to the mutated unit source
    end_line: int
    description: str
    # Only set by signature_change: the parameter that callers still pass.
    detail: str = ""


def _lines(source: str) -> list[str]:
    return source.splitlines()


def _parses(source: str, language: str) -> bool:
    """Is the mutated source still syntactically plausible?"""
    if language == "python":
        try:
            # Dedent so a method body parses on its own.
            ast.parse(_dedent(source))
            return True
        except (SyntaxError, ValueError):
            return False
    # TypeScript/JavaScript: a cheap balance check. Not a parse, but it catches
    # the mutations that would actually break syntax (a deleted block leaving
    # an orphan brace, a swapped-argument edit eating a paren).
    for opener, closer in (("{", "}"), ("(", ")"), ("[", "]")):
        if source.count(opener) != source.count(closer):
            return False
    return True


def _dedent(source: str) -> str:
    lines = _lines(source)
    bodies = [ln for ln in lines if ln.strip()]
    if not bodies:
        return source
    indent = min(len(ln) - len(ln.lstrip()) for ln in bodies)
    return "\n".join(ln[indent:] if len(ln) >= indent else ln for ln in lines)


def _changed_range(before: str, after: str) -> tuple[int, int] | None:
    """The 1-based line range that differs, in `after` numbering."""
    a, b = _lines(before), _lines(after)
    matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    changed: list[int] = []
    for tag, _i1, _i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "delete":
            # A deletion occupies no line in `after`; anchor on the join point.
            changed.append(max(1, j1 + 1))
        else:
            changed.extend(range(j1 + 1, j2 + 1))
    if not changed:
        return None
    return min(changed), max(changed)


# --- mutators ---------------------------------------------------------------
#
# Each returns the mutated source or None. They are intentionally conservative:
# a mutator that fires rarely but correctly is worth more here than one that
# fires often and sometimes produces something that is not the bug it claims.


_NULL_CHECK_PY = re.compile(
    r"^(\s*)if\s+(?:not\s+\w+(?:\.\w+)*|\w+(?:\.\w+)*\s+is\s+None|"
    r"\w+(?:\.\w+)*\s*==\s*None)\s*:\s*$"
)
_NULL_CHECK_TS = re.compile(
    r"^(\s*)if\s*\(\s*!?\s*\w+(?:\.\w+)*\s*(?:===?\s*(?:null|undefined)\s*)?\)\s*\{\s*$"
)


def mutate_removed_null_check(source: str, language: str) -> Mutation | None:
    """Delete a guard clause and its body."""
    lines = _lines(source)
    pattern = _NULL_CHECK_PY if language == "python" else _NULL_CHECK_TS

    for index, line in enumerate(lines):
        match = pattern.match(line)
        if not match:
            continue
        indent = len(match.group(1))

        if language == "python":
            end = index + 1
            while end < len(lines):
                stripped = lines[end].strip()
                if stripped and (len(lines[end]) - len(lines[end].lstrip())) <= indent:
                    break
                end += 1
            # Only a short guard; deleting a 30-line branch is a different bug.
            if end - index > 6 or end == index + 1:
                continue
            # An `else` left behind would be a syntax error.
            if end < len(lines) and lines[end].strip().startswith(("else", "elif")):
                continue
        else:
            depth, end = 0, index
            for scan in range(index, len(lines)):
                depth += lines[scan].count("{") - lines[scan].count("}")
                end = scan + 1
                if depth <= 0 and scan > index:
                    break
            if end - index > 6:
                continue
            if end < len(lines) and lines[end].strip().startswith("else"):
                continue

        mutated = lines[:index] + lines[end:]
        return Mutation(
            bug_type="removed_null_check",
            source="\n".join(mutated),
            start_line=max(1, index),
            end_line=max(1, index + 1),
            description=f"guard clause `{line.strip()}` and its body were deleted",
        )
    return None


_OFF_BY_ONE_RULES = (
    (re.compile(r"\brange\((\s*len\([^()]+\)\s*)\)"), r"range(\1 - 1)", "range shortened by one"),
    (re.compile(r"\[\s*1\s*:\s*\]"), "[2:]", "slice start moved from 1 to 2"),
    (re.compile(r"\[\s*:\s*-\s*1\s*\]"), "[:-2]", "slice end moved from -1 to -2"),
    (re.compile(r"\[\s*0\s*\]"), "[1]", "index 0 changed to 1"),
    (re.compile(r"\blen\((\w+)\)\s*-\s*1\b"), r"len(\1)", "the -1 on a length was dropped"),
    (re.compile(r"(\w+)\s*\+=\s*1\b"), r"\1 += 2", "increment changed from 1 to 2"),
)


def mutate_off_by_one(source: str, language: str) -> Mutation | None:
    for pattern, replacement, description in _OFF_BY_ONE_RULES:
        for index, line in enumerate(_lines(source)):
            if index == 0 or not pattern.search(line):
                continue  # never the signature line
            mutated_line = pattern.sub(replacement, line, count=1)
            if mutated_line == line:
                continue
            lines = _lines(source)
            lines[index] = mutated_line
            return Mutation(
                bug_type="off_by_one",
                source="\n".join(lines),
                start_line=index + 1,
                end_line=index + 1,
                description=description,
            )
    return None


_CALL_WITH_ARGS = re.compile(r"\b(\w+)\(\s*([A-Za-z_][\w.]*)\s*,\s*([A-Za-z_][\w.]*)\s*\)")


def mutate_swapped_arguments(source: str, language: str) -> Mutation | None:
    """Swap the first two positional arguments of a call."""
    for index, line in enumerate(_lines(source)):
        if index == 0:
            continue
        match = _CALL_WITH_ARGS.search(line)
        if not match:
            continue
        func, first, second = match.group(1), match.group(2), match.group(3)
        if first == second or func in ("range", "zip", "min", "max", "print"):
            # Symmetric or variadic callees make the swap a no-op in meaning.
            continue
        lines = _lines(source)
        lines[index] = line[: match.start()] + f"{func}({second}, {first})" + line[match.end():]
        return Mutation(
            bug_type="swapped_arguments",
            source="\n".join(lines),
            start_line=index + 1,
            end_line=index + 1,
            description=f"arguments to `{func}` swapped: ({first}, {second}) -> ({second}, {first})",
        )
    return None


_OPERATOR_RULES = (
    (" is not None", " is None", "`is not None` changed to `is None`"),
    (" is None", " is not None", "`is None` changed to `is not None`"),
    (" >= ", " > ", "`>=` weakened to `>`"),
    (" <= ", " < ", "`<=` weakened to `<`"),
    (" != ", " == ", "`!=` changed to `==`"),
    (" not in ", " in ", "`not in` changed to `in`"),
    ("===", "!==", "`===` changed to `!==`"),
)


def mutate_wrong_comparison_operator(source: str, language: str) -> Mutation | None:
    for needle, replacement, description in _OPERATOR_RULES:
        if language == "python" and needle == "===":
            continue
        for index, line in enumerate(_lines(source)):
            if index == 0 or needle not in line:
                continue
            lines = _lines(source)
            lines[index] = line.replace(needle, replacement, 1)
            return Mutation(
                bug_type="wrong_comparison_operator",
                source="\n".join(lines),
                start_line=index + 1,
                end_line=index + 1,
                description=description,
            )
    return None


def mutate_wrong_variable(source: str, language: str) -> Mutation | None:
    """Swap one use of a local name for a different in-scope name.

    Python only: it needs the parameter list and assignments, which `ast` gives
    reliably and a regex does not.
    """
    if language != "python":
        return None
    try:
        tree = ast.parse(_dedent(source))
    except (SyntaxError, ValueError):
        return None

    func = next(
        (n for n in ast.walk(tree)
         if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))),
        None,
    )
    if func is None:
        return None

    names = [a.arg for a in func.args.args if a.arg not in ("self", "cls")]
    for node in ast.walk(func):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.append(target.id)
    names = [n for n in dict.fromkeys(names) if len(n) > 2]
    if len(names) < 2:
        return None

    victim, replacement = names[0], names[1]

    # Driven by ast.Name positions, not a text search. An earlier text-based
    # version rewrote the word "request" inside a docstring, which is a
    # documentation typo and not the bug it claimed to be. Only a genuine
    # identifier *read* is a candidate.
    loads = [
        n for n in ast.walk(func)
        if isinstance(n, ast.Name) and n.id == victim and isinstance(n.ctx, ast.Load)
    ]
    source_lines = _lines(source)
    dedent_offset = len(source_lines) - len(_lines(_dedent(source)))

    for node in sorted(loads, key=lambda n: (n.lineno, n.col_offset)):
        line_index = node.lineno - 1 + dedent_offset
        if line_index <= 0 or line_index >= len(source_lines):
            continue
        line = source_lines[line_index]
        column = line.find(victim)
        if column == -1:
            continue
        # Whole token only, never a substring of a longer identifier.
        prev = line[column - 1] if column > 0 else " "
        tail_at = column + len(victim)
        tail = line[tail_at] if tail_at < len(line) else " "
        if prev.isalnum() or prev == "_" or tail.isalnum() or tail == "_":
            continue
        new_lines = list(source_lines)
        new_lines[line_index] = line[:column] + replacement + line[tail_at:]
        return Mutation(
            bug_type="wrong_variable",
            source="\n".join(new_lines),
            start_line=line_index + 1,
            end_line=line_index + 1,
            description=f"`{victim}` replaced with `{replacement}`",
        )
    return None


def mutate_deleted_error_handling(source: str, language: str) -> Mutation | None:
    """Remove a raise/throw, or silence it when removal would break the syntax.

    The fallback matters more than it looks. A `raise` is usually the only
    statement in its branch, so deleting the line leaves an empty block and a
    syntax error - which this rejects. Without the silencing fallback this bug
    type would almost never fire, and the eval would have a bug category with
    no cases in it.
    """
    keyword = "raise " if language == "python" else "throw "
    lines = _lines(source)

    for index, line in enumerate(lines):
        stripped = line.strip()
        if index == 0 or not stripped.startswith(keyword):
            continue

        deleted = lines[:index] + lines[index + 1:]
        if _parses("\n".join(deleted), language):
            return Mutation(
                bug_type="deleted_error_handling",
                source="\n".join(deleted),
                start_line=max(1, index),
                end_line=max(1, index + 1),
                description=f"`{stripped}` was removed, so the error is now silent",
            )

        indent = line[: len(line) - len(line.lstrip())]
        filler = "pass  # error intentionally ignored" if language == "python" else "// error ignored"
        swallowed = list(lines)
        swallowed[index] = f"{indent}{filler}"
        if _parses("\n".join(swallowed), language):
            return Mutation(
                bug_type="deleted_error_handling",
                source="\n".join(swallowed),
                start_line=index + 1,
                end_line=index + 1,
                description=f"`{stripped}` was replaced with a silent no-op",
            )
    return None


_DEF_PY = re.compile(r"^(\s*)(?:async\s+)?def\s+(\w+)\s*\(([^)]*)\)")


def mutate_signature_change(source: str, language: str) -> Mutation | None:
    """Drop the last parameter, so existing callers now over-supply arguments.

    This is the bug type the whole caller-context question turns on: the
    changed function is internally consistent, and the defect only exists
    relative to code elsewhere in the repo. A reviewer shown only the diff
    cannot know it is a bug.
    """
    if language != "python":
        return None
    lines = _lines(source)
    for index, line in enumerate(lines):
        match = _DEF_PY.match(line)
        if not match:
            continue
        params = [p.strip() for p in match.group(3).split(",") if p.strip()]
        droppable = [p for p in params if p not in ("self", "cls")
                     and "=" not in p and not p.startswith("*")]
        if len(droppable) < 1 or len(params) < 2:
            continue
        victim = droppable[-1]
        remaining = [p for p in params if p != victim]
        mutated_line = (
            f"{match.group(1)}{'async ' if 'async ' in line else ''}"
            f"def {match.group(2)}({', '.join(remaining)})"
            + line[match.end():]
        )
        new_lines = list(lines)
        new_lines[index] = mutated_line
        # The body still references the dropped parameter, which is what makes
        # this a real defect rather than a tidy-up.
        body = "\n".join(new_lines[index + 1:])
        if not re.search(rf"\b{re.escape(victim.split(':')[0].strip())}\b", body):
            continue
        return Mutation(
            bug_type="signature_change",
            source="\n".join(new_lines),
            start_line=index + 1,
            end_line=index + 1,
            description=f"parameter `{victim}` removed from `{match.group(2)}` "
                        f"without updating callers",
            detail=victim,
        )
    return None


MUTATORS = {
    "removed_null_check": mutate_removed_null_check,
    "off_by_one": mutate_off_by_one,
    "swapped_arguments": mutate_swapped_arguments,
    "wrong_comparison_operator": mutate_wrong_comparison_operator,
    "wrong_variable": mutate_wrong_variable,
    "deleted_error_handling": mutate_deleted_error_handling,
    "signature_change": mutate_signature_change,
}


def apply_mutation(
    bug_type: str,
    source: str,
    language: str,
    max_changed_lines: int = 7,
) -> Mutation | None:
    """Run one mutator and enforce the two invariants."""
    mutator = MUTATORS.get(bug_type)
    if mutator is None:
        return None

    mutation = mutator(source, language)
    if mutation is None or mutation.source == source:
        return None

    # Invariant 1: a syntax error is not a logic bug.
    if not _parses(mutation.source, language):
        return None

    # Invariant 2: small and real.
    changed = _changed_range(source, mutation.source)
    if changed is None:
        return None
    if changed[1] - changed[0] + 1 > max_changed_lines:
        return None

    mutation.start_line, mutation.end_line = changed
    return mutation
