"""CLI: review a pull request.

  python -m reviewer https://github.com/owner/repo/pull/123
  python -m reviewer <url> --config B-single-context
  python -m reviewer <url> --json
  python -m reviewer <url> --post          # requires GITHUB_TOKEN

Dry-run by default. `--post` is the only way anything reaches GitHub, and it
asks for confirmation unless `--yes` is also given, because posting to someone
else's pull request is not undoable from here.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from reviewer.github import fetch_by_url, post_review
from reviewer.llm import LLMClient, describe_backend
from reviewer.pipeline import CONFIGS, review

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def _render(result, pull) -> str:
    lines = [
        f"Review of {pull.slug}: {pull.title}",
        f"  head {pull.head_sha[:12]}  |  {len(pull.changed_paths)} changed files",
        f"  config {result.config}  |  {result.usage.get('calls', 0)} LLM calls, "
        f"{result.usage.get('total_tokens', 0)} tokens, {result.wall_seconds:.1f}s",
        "",
    ]
    if result.units:
        lines.append(f"Reviewed units ({len(result.units)}):")
        lines.extend(f"  - {u}" for u in result.units)
        lines.append("")
    if result.skipped_units:
        lines.append(f"Skipped as cosmetic: {', '.join(result.skipped_units)}")
        lines.append("")

    if not result.comments:
        lines.append("No defects found.")
    else:
        lines.append(f"{len(result.comments)} comment(s):")
        for comment in sorted(
            result.comments, key=lambda c: SEVERITY_ORDER.get(c.severity, 3)
        ):
            lines.append("")
            lines.append(f"  {comment.file}:{comment.line}  [{comment.severity}]")
            lines.append(f"    {comment.problem}")
            if comment.evidence:
                lines.append(f"    evidence: {comment.evidence[:400]}")
            lines.append(f"    found by: {comment.author}")

    if result.errors:
        lines.append("")
        lines.append("Warnings:")
        lines.extend(f"  - {e}" for e in result.errors)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m reviewer", description=__doc__.splitlines()[0]
    )
    parser.add_argument("pr_url", help="GitHub pull request URL")
    # B, not C. On the held-out split the multi-agent configs caught no bug
    # this single call missed, at ~2.7x the tokens (eval/reviewer/REPORT.md).
    parser.add_argument("--config", default="B-single-context", choices=list(CONFIGS),
                        help="reviewer design; the default is the one the eval "
                             "recommends, which is not the multi-agent one")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--post", action="store_true",
                        help="post the review to GitHub (needs GITHUB_TOKEN)")
    parser.add_argument("--yes", action="store_true",
                        help="skip the confirmation prompt when posting")
    parser.add_argument("--index", default="",
                        help="path to a Qdrant store for repo context; "
                             "without it the reviewer runs on the diff alone")
    args = parser.parse_args(argv)

    try:
        pull = fetch_by_url(args.pr_url)
    except Exception as exc:
        print(f"could not fetch the pull request: {exc}", file=sys.stderr)
        return 1

    if not pull.head_files:
        print("none of the changed files are in a language the chunkers parse "
              "(Python, JS, JSX, TS, TSX), so no units can be reviewed",
              file=sys.stderr)
        return 1

    store = None
    if args.index:
        from backend.vectorstore import RepoVectorStore

        store = RepoVectorStore(Path(args.index))

    client = LLMClient()
    result = review(pull.diff_text, pull.head_files, CONFIGS[args.config],
                    client, store=store)

    if args.json:
        print(json.dumps(
            {"pull_request": pull.slug, "title": pull.title,
             "head_sha": pull.head_sha, "backend": describe_backend(),
             **result.as_dict()},
            indent=2,
        ))
    else:
        print(_render(result, pull))

    if args.post:
        if not result.comments:
            print("\nnothing to post: no comments were produced", file=sys.stderr)
            return 0
        if not args.yes:
            print(f"\nAbout to post {len(result.comments)} comment(s) to "
                  f"{pull.slug} as a review.")
            answer = input("Type 'post' to confirm: ").strip().lower()
            if answer != "post":
                print("not posted")
                return 0
        try:
            posted = post_review(pull, result.comments)
        except Exception as exc:
            print(f"posting failed: {exc}", file=sys.stderr)
            return 1
        print(f"posted: {posted.get('html_url', '(no url returned)')}")

    if store is not None:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
