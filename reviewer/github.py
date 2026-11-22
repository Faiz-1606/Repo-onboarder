"""Fetch a pull request, and optionally post the review back to it.

Posting is **opt-in** and never the default. A reviewer that writes to someone's
pull request without being asked is a worse tool than one that prints to stdout,
so `post_review` is only reached from an explicit `--post` flag.

Auth comes from `GITHUB_TOKEN` or `GH_TOKEN` in the environment. Nothing is read
from a file and nothing is written to one: a token that only ever lives in the
process environment cannot be committed by accident.
"""

from __future__ import annotations

import base64
import os
import re
from dataclasses import dataclass, field

import httpx

API = "https://api.github.com"
PR_URL = re.compile(
    r"https?://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)", re.IGNORECASE
)


@dataclass
class PullRequest:
    """Everything the reviewer needs about a PR."""

    owner: str
    repo: str
    number: int
    title: str
    head_sha: str
    base_sha: str
    diff_text: str
    head_files: dict[str, str] = field(default_factory=dict)
    changed_paths: list[str] = field(default_factory=list)

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"


def parse_pr_url(url: str) -> tuple[str, str, int]:
    """Pull owner, repo and number out of a GitHub PR URL."""
    match = PR_URL.search(url.strip())
    if not match:
        raise ValueError(
            f"Expected a GitHub pull request URL like "
            f"https://github.com/owner/repo/pull/123, got: {url!r}"
        )
    return match.group(1), match.group(2).removesuffix(".git"), int(match.group(3))


def _token() -> str:
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""


def _headers(accept: str = "application/vnd.github+json") -> dict[str, str]:
    headers = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
    token = _token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


# Source files the chunkers can parse. Anything else is in the diff but has no
# head content fetched, because no unit could be mapped from it anyway.
from chunkers.repo import LANGUAGE_BY_SUFFIX  # noqa: E402


def fetch_pull_request(
    owner: str,
    repo: str,
    number: int,
    max_files: int = 20,
    timeout: float = 60.0,
) -> PullRequest:
    """Fetch the PR metadata, its diff, and the head version of changed files."""
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        meta = client.get(f"{API}/repos/{owner}/{repo}/pulls/{number}",
                          headers=_headers())
        meta.raise_for_status()
        info = meta.json()

        diff = client.get(
            f"{API}/repos/{owner}/{repo}/pulls/{number}",
            headers=_headers("application/vnd.github.v3.diff"),
        )
        diff.raise_for_status()
        diff_text = diff.text

        head_sha = info["head"]["sha"]
        files = client.get(
            f"{API}/repos/{owner}/{repo}/pulls/{number}/files",
            headers=_headers(), params={"per_page": 100},
        )
        files.raise_for_status()

        head_files: dict[str, str] = {}
        changed_paths: list[str] = []
        for entry in files.json():
            path = entry.get("filename", "")
            changed_paths.append(path)
            if entry.get("status") == "removed":
                continue
            suffix = "." + path.rsplit(".", 1)[-1] if "." in path else ""
            if suffix.lower() not in LANGUAGE_BY_SUFFIX:
                continue
            if len(head_files) >= max_files:
                break
            content = client.get(
                f"{API}/repos/{owner}/{repo}/contents/{path}",
                headers=_headers(), params={"ref": head_sha},
            )
            if content.status_code != 200:
                continue
            payload = content.json()
            if payload.get("encoding") != "base64":
                continue
            try:
                head_files[path] = base64.b64decode(payload["content"]).decode(
                    "utf-8", errors="replace"
                )
            except (KeyError, ValueError):
                continue

    return PullRequest(
        owner=owner, repo=repo, number=number,
        title=info.get("title", ""),
        head_sha=head_sha,
        base_sha=info["base"]["sha"],
        diff_text=diff_text,
        head_files=head_files,
        changed_paths=changed_paths,
    )


def fetch_by_url(url: str, **kwargs) -> PullRequest:
    owner, repo, number = parse_pr_url(url)
    return fetch_pull_request(owner, repo, number, **kwargs)


def post_review(
    pull: PullRequest,
    comments: list,
    body: str = "Automated review from Repo Onboarder.",
    timeout: float = 60.0,
) -> dict:
    """Post the comments as a single PR review. Requires a token.

    Posted as one review with inline comments rather than as separate issue
    comments, so it arrives as one notification and each comment sits on its
    line.

    A comment whose line is not part of the diff cannot be posted inline -
    GitHub rejects the whole review if any position is invalid - so those are
    appended to the review body instead of being silently dropped.
    """
    if not _token():
        raise RuntimeError(
            "Posting needs a token. Set GITHUB_TOKEN or GH_TOKEN in the "
            "environment. Nothing is read from a file."
        )

    inline: list[dict] = []
    unpostable: list[str] = []
    for comment in comments:
        data = comment if isinstance(comment, dict) else comment.model_dump()
        inline.append({
            "path": data["file"],
            "line": data["line"],
            "side": "RIGHT",
            "body": _format_comment(data),
        })

    payload = {
        "commit_id": pull.head_sha,
        "body": body if not unpostable else body + "\n\n" + "\n".join(unpostable),
        "event": "COMMENT",  # never REQUEST_CHANGES: a bot should not block a PR
        "comments": inline,
    }

    with httpx.Client(timeout=timeout) as client:
        response = client.post(
            f"{API}/repos/{pull.owner}/{pull.repo}/pulls/{pull.number}/reviews",
            headers=_headers(), json=payload,
        )
        if response.status_code == 422 and inline:
            # Some line was not in the diff. Retry as a body-only review so the
            # findings still reach the author.
            summary = body + "\n\n" + "\n".join(
                f"- `{c['path']}:{c['line']}` {c['body']}" for c in inline
            )
            response = client.post(
                f"{API}/repos/{pull.owner}/{pull.repo}/pulls/{pull.number}/reviews",
                headers=_headers(),
                json={"commit_id": pull.head_sha, "body": summary, "event": "COMMENT"},
            )
        response.raise_for_status()
        return response.json()


def _format_comment(data: dict) -> str:
    severity = data.get("severity", "low").upper()
    author = data.get("author", "")
    lines = [f"**{severity}** - {data['problem']}"]
    if data.get("evidence"):
        lines.append("")
        lines.append(f"> {data['evidence'][:600]}")
    if author:
        lines.append("")
        lines.append(f"<sub>found by the `{author}` check</sub>")
    return "\n".join(lines)
