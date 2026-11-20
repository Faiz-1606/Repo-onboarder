"""Browse the chunk cache. Used to build the gold set, kept so it is auditable.

Every gold span in eval/gold.jsonl was taken from this tool's output rather
than typed by hand, so the line ranges are exactly the chunker's own at the
pinned commit.

  python eval/inspect_chunks.py list   <repo> [path-substring]
  python eval/inspect_chunks.py show   <repo> <file> <name>
  python eval/inspect_chunks.py commits <repo> [message-substring] [limit]
  python eval/inspect_chunks.py files  <repo> [limit]
"""

from __future__ import annotations

# Running this as a script puts eval/ on sys.path, not the project root, so the
# backend package would not import. Same bootstrap as tests/conftest.py.
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))


import sys

from eval.corpus import load_corpus, pinned_commits


def _corpus(repo: str):
    return load_corpus(repo, pinned_commits()[repo])


def cmd_list(repo: str, needle: str = "") -> None:
    corpus = _corpus(repo)
    for payload in corpus.code_payloads:
        if needle and needle not in payload["file_path"]:
            continue
        parent = f"{payload['parent']}." if payload["parent"] else ""
        print(
            f"{payload['file_path']}:{payload['start_line']}-{payload['end_line']}"
            f"  {payload['kind']:16} {parent}{payload['name']}"
        )


def cmd_show(repo: str, file_path: str, name: str) -> None:
    corpus = _corpus(repo)
    for payload in corpus.code_payloads:
        if payload["file_path"] != file_path or payload["name"] != name:
            continue
        print(f"--- {payload['file_path']}:{payload['start_line']}-{payload['end_line']}"
              f" ({payload['kind']}, parent={payload['parent']}) ---")
        print(f"docstring: {(payload['docstring'] or '')[:400]!r}")
        print(f"calls: {payload['calls'][:12]}")
        print(payload["source"][:2500])
        print()


def cmd_commits(repo: str, needle: str = "", limit: int = 25) -> None:
    corpus = _corpus(repo)
    shown = 0
    for payload in corpus.commit_payloads:
        message = payload["message"]
        if needle and needle.lower() not in message.lower():
            continue
        first_line = message.splitlines()[0] if message.splitlines() else ""
        print(f"{payload['commit_hash'][:12]}  {payload['date'][:10]}  {first_line[:95]}")
        print(f"              files: {', '.join(payload['files_changed'][:5])}")
        shown += 1
        if shown >= limit:
            break


def cmd_files(repo: str, limit: int = 60) -> None:
    corpus = _corpus(repo)
    counts: dict[str, int] = {}
    for payload in corpus.code_payloads:
        counts[payload["file_path"]] = counts.get(payload["file_path"], 0) + 1
    for path, count in sorted(counts.items(), key=lambda kv: -kv[1])[:limit]:
        print(f"{count:4}  {path}")


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    command, repo, *rest = sys.argv[1:]
    if command == "list":
        cmd_list(repo, *rest)
    elif command == "show":
        cmd_show(repo, *rest)
    elif command == "commits":
        cmd_commits(repo, rest[0] if rest else "", int(rest[1]) if len(rest) > 1 else 25)
    elif command == "files":
        cmd_files(repo, int(rest[0]) if rest else 60)
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
