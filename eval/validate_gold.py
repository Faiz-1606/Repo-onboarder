"""Validate eval/gold.jsonl against the pinned corpus. Run before any config.

Three independent checks:

1. Spans resolve. Every gold file must exist in the chunked corpus at the
   pinned commit, and every line range must match a real chunk the chunker
   produced. A span that does not line up with a chunk boundary can never be
   retrieved, so it would be an unscoreable question rather than a hard one.

2. Commits are reachable. A gold commit hash has to be inside the 500-commit
   window the system actually indexes. requests reaches back to 2020 in that
   window but fastapi only to 2026-08, so this is a real trap.

3. Natural-language questions do not leak. For every type="nl" question,
   tokenize the question and the gold span (splitting camelCase and
   snake_case) and flag any shared token longer than four characters that is
   not a common English word. A flagged question is quoting the code it is
   supposed to be searching for by meaning, and must be rewritten.

  python eval/validate_gold.py
"""

from __future__ import annotations

# Running this as a script puts eval/ on sys.path, not the project root.
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import json
import re
from pathlib import Path

from eval.corpus import load_corpus, pinned_commits

EVAL_ROOT = Path(__file__).resolve().parent

# Words that may legitimately appear in both a plain-English question and in
# code without the question having leaked an identifier. Deliberately
# conservative: anything not here gets flagged for review rather than passed.
COMMON_ENGLISH = {
    "about", "above", "accept", "accepted", "accepts", "across", "action", "after",
    "again", "against", "all", "allow", "allowed", "allows", "almost", "along",
    "already", "also", "although", "always", "among", "another", "answer", "any",
    "anything", "apply", "applied", "are", "around", "back", "based", "because",
    "become", "been", "before", "begin", "behind", "being", "below", "best",
    "better", "between", "both", "bring", "build", "built", "but", "call",
    "called", "calls", "can", "cannot", "case", "change", "changed", "changes",
    "check", "checks", "choice", "choose", "class", "code", "come", "common",
    "complain", "complains", "configured", "consumed", "contain", "contains",
    "content", "control", "controls", "convert", "could", "count", "create",
    "created", "data", "decide", "decided", "decides", "default", "describe",
    "detail", "different", "disk", "does", "doing", "done", "down", "during",
    "each", "early", "either", "else", "empty", "enough", "even", "ever",
    "every", "except", "executed", "exist", "exists", "expected", "explain",
    "false", "file", "files", "find", "first", "folder", "follow", "following",
    "for", "found", "from", "full", "general", "generate", "generated", "get",
    "give", "given", "gives", "going", "great", "group", "handed", "happen",
    "happens", "have", "help", "here", "high", "hold", "holds", "how",
    "however", "import", "imported", "include", "included", "includes", "inner",
    "inside", "instead", "into", "just", "keep", "keeps", "kept", "kind",
    "know", "large", "last", "later", "least", "leave", "less", "letter",
    "level", "like", "line", "list", "little", "long", "look", "loop",
    "machine", "made", "main", "make", "makes", "many", "match", "matching",
    "mean", "means", "might", "more", "most", "move", "much", "must", "name",
    "named", "names", "need", "needs", "never", "next", "not", "nothing",
    "number", "often", "once", "one", "only", "open", "order", "other",
    "others", "out", "outer", "over", "own", "part", "particular", "partly",
    "pass", "passed", "past", "pattern", "people", "per", "pick", "picked",
    "place", "point", "points", "possible", "produce", "produced", "provide",
    "provided", "provides", "pulled", "purpose", "put", "quite", "raise",
    "raised", "raises", "rather", "read", "ready", "real", "really", "reason",
    "receive", "received", "reply", "report", "result", "return", "returned",
    "returns", "right", "round", "run", "running", "runs", "said", "same",
    "say", "says", "second", "see", "seem", "send", "sends", "sent", "set",
    "several", "shall", "ship", "ships", "should", "show", "shows", "side",
    "simple", "since", "single", "skip", "small", "some", "something",
    "sometimes", "source", "start", "started", "state", "states", "still",
    "stop", "stops", "store", "stored", "such", "sure", "take", "taken",
    "than", "that", "the", "their", "them", "then", "there", "these", "they",
    "thing", "things", "think", "this", "those", "though", "three", "through",
    "time", "times", "together", "told", "too", "took", "total", "toward",
    "true", "turn", "turned", "turns", "two", "under", "until", "upon", "use",
    "used", "uses", "using", "usually", "value", "values", "very", "want",
    "was", "way", "well", "went", "were", "what", "when", "where", "whether",
    "which", "while", "who", "whole", "why", "will", "with", "within",
    "without", "work", "worked", "works", "would", "write", "writes",
    "written", "wrote", "year", "yes", "yet", "you", "your",
}

CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def tokenize(text: str) -> set[str]:
    """Lowercased word tokens, with camelCase and snake_case split apart."""
    spaced = CAMEL_BOUNDARY.sub(" ", text)
    return {t for t in re.split(r"[^A-Za-z]+", spaced.lower()) if t}


def load_gold(filename: str = "gold.jsonl") -> list[dict]:
    path = EVAL_ROOT / filename
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main() -> int:
    # Any gold file, so the second holdout gets the same three checks.
    filename = _sys.argv[1] if len(_sys.argv) > 1 else "gold.jsonl"
    gold = load_gold(filename)
    print(f"gold file: {filename}")
    repos = sorted({row["repo"] for row in gold})
    commits = pinned_commits()

    corpora = {}
    for repo in repos:
        corpus = load_corpus(repo, commits[repo])
        chunk_spans = {
            (p["file_path"], p["start_line"], p["end_line"]) for p in corpus.code_payloads
        }
        files = {p["file_path"] for p in corpus.code_payloads}
        by_span = {
            (p["file_path"], p["start_line"], p["end_line"]): p
            for p in corpus.code_payloads
        }
        corpora[repo] = {
            "spans": chunk_spans,
            "files": files,
            "by_span": by_span,
            "commits": {p["commit_hash"] for p in corpus.commit_payloads},
        }

    problems: list[str] = []
    leak_flags: list[str] = []

    for row in gold:
        info = corpora[row["repo"]]

        for sp in row["gold"]:
            triple = (sp["file"], sp["start"], sp["end"])
            if sp["file"] not in info["files"]:
                problems.append(
                    f"{row['id']}: file not in chunked corpus: {sp['file']}"
                )
            elif triple not in info["spans"]:
                problems.append(
                    f"{row['id']}: span {sp['file']}:{sp['start']}-{sp['end']} "
                    f"matches no chunk boundary"
                )

        for sha in row["gold_commits"]:
            if sha not in info["commits"]:
                problems.append(
                    f"{row['id']}: commit {sha[:12]} is outside the indexed window"
                )

        if row["type"] == "nl":
            question_tokens = tokenize(row["question"])
            span_tokens: set[str] = set()
            for sp in row["gold"]:
                payload = info["by_span"].get((sp["file"], sp["start"], sp["end"]))
                if payload is None:
                    continue
                span_tokens |= tokenize(payload["source"])
                span_tokens |= tokenize(payload["name"])
                span_tokens |= tokenize(sp["file"])

            shared = {
                t for t in question_tokens & span_tokens
                if len(t) > 4 and t not in COMMON_ENGLISH
            }
            if shared:
                leak_flags.append(f"{row['id']}: shared tokens {sorted(shared)}")

    print(f"checked {len(gold)} questions across {len(repos)} repos")
    print(f"  gold spans    : {sum(len(r['gold']) for r in gold)}")
    print(f"  gold commits  : {sum(len(r['gold_commits']) for r in gold)}")
    print()

    if problems:
        print(f"SPAN/COMMIT PROBLEMS ({len(problems)}):")
        for problem in problems:
            print(f"  - {problem}")
    else:
        print("all gold spans match a real chunk boundary; all gold commits are indexed")

    print()
    if leak_flags:
        print(f"NL LEAKAGE FLAGS ({len(leak_flags)}) - rewrite these questions:")
        for flag in leak_flags:
            print(f"  - {flag}")
    else:
        print("no nl question shares a distinctive token with its gold span")

    return 1 if (problems or leak_flags) else 0


if __name__ == "__main__":
    _sys.exit(main())
