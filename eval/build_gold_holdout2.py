"""Builds eval/gold_holdout2.jsonl - a SECOND holdout, unseen by any config.

Why a second one: the original holdout in `gold.jsonl` has been looked at. It
judged the baseline and cannot also judge fixes aimed at the problems that
baseline exposed, because the fixes were chosen with its results in view. This
file is written before any fix exists and is scored once, at the end.

Same rules as the original gold set:
  * 20 answerable + 8 unanswerable, spread over four repos and four types
  * spans taken from `eval/inspect_chunks.py` output at the pinned commit
  * `nl` questions must share no distinctive token with their own gold span,
    enforced by `eval/validate_gold.py`
  * gold commits must lie inside the indexed 500-commit window

New in this split: **hono**, a TypeScript repository. The first corpus was
Python-only, so the tree-sitter chunker was never exercised. hono contributes
399 .ts and 32 .tsx files and the chunker emits TS-specific kinds for it
(type, interface, enum), so this split covers the JS/TS path for the first time.

  python eval/build_gold_holdout2.py
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

EVAL_ROOT = Path(__file__).resolve().parent

SPLIT = "holdout2"


def span(file: str, start: int, end: int) -> dict:
    return {"file": file, "start": start, "end": end}


RQ = "src/requests/"
FL = "src/flask/"

# (id, type, route, question, gold spans, gold commits, evidence)
HONO = [
    ("h2-id-01", "identifier", "code",
     "What does getRuntimeKey return?",
     [span("src/helper/adapter/index.ts", 50, 84)], [],
     "getRuntimeKey walks the known user agents and then probes globals to name the JavaScript runtime it is running on."),
    ("h2-id-02", "identifier", "code",
     "What does parseCidrPrefix validate?",
     [span("src/middleware/ip-restriction/index.ts", 41, 50)], [],
     "parseCidrPrefix rejects a prefix that is not one to three digits, or that exceeds the maximum for the address family, raising a TypeError naming the rule."),
    ("h2-nl-01", "nl", "code",
     "How is a catch-all pattern ranked against a precise one when picking a reply format?",
     [span("src/helper/accepts/accepts.ts", 42, 50)], [],
     "This helper returns 1 for a full wildcard, 2 for a trailing wildcard and 3 for a fully specified value, which is the ordering used to choose between them."),
    ("h2-nl-02", "nl", "code",
     "How does the server choose a compression scheme from the preferences the client sent?",
     [span("src/middleware/compress/index.ts", 24, 44)], [],
     "This function parses the client preference list, honours an explicit quality value over a wildcard, returns immediately on a quality of 1, and otherwise keeps the best candidate."),
    ("h2-nl-03", "nl", "code",
     "How is a fingerprint computed for a reply whose body arrives in pieces?",
     [span("src/middleware/etag/digest.ts", 18, 95)], [],
     "This function reads the stream a chunk at a time, merging each buffer into the running result, so the digest is built without holding the whole body."),
    ("h2-cm-01", "commit", "commits",
     "Why was a lone double quote rejected as a cookie value?",
     [], ["fd7a3305afcc26cc180c4e0417e1bcf4df3125b0"],
     "This commit is titled for not accepting a lone double quote as a cookie value."),
    ("h2-cm-02", "commit", "commits",
     "Why was an exact media type made to outrank a subtype wildcard?",
     [], ["98b35afc0e8d70dc07bf59c3b796c9cbfdd4c7a7"],
     "This commit preserves exact media type quality over subtype wildcards, which is the change asked about."),
    ("h2-un-01", "unanswerable", "code",
     "Where is the built-in database query builder implemented?", [], [],
     "hono ships no query builder; data access is left to the application."),
    ("h2-un-02", "unanswerable", "code",
     "How do I enable the bundled GraphQL endpoint?", [], [],
     "hono has no bundled GraphQL support at this commit."),
]

REQUESTS = [
    ("r2-id-01", "identifier", "code",
     "What does get_netrc_auth do?",
     [span(RQ + "utils.py", 231, 280)], [],
     "get_netrc_auth looks the host up in the netrc file and returns the login and password as the tuple the library uses for authentication."),
    ("r2-nl-01", "nl", "code",
     "What happens when a target address is given without the leading protocol part?",
     [span(RQ + "utils.py", 1040, 1067)], [],
     "This function prepends the supplied default when none is present, and leaves an address that already carries one untouched."),
    ("r2-nl-02", "nl", "code",
     "How is the login information and the part after the hash stripped from an address?",
     [span(RQ + "utils.py", 1122, 1136)], [],
     "This function drops everything after the hash and removes the credentials ahead of the host, then rebuilds the address from the remaining pieces."),
    ("r2-cm-01", "commit", "commits",
     "Why was the body stream detection changed for file wrappers that proxy attribute access?",
     [], ["6404f345e562d962abe6700a1c357ec1e7e18232"],
     "This commit fixes prepare_body stream detection for wrappers that resolve attributes dynamically."),
    ("r2-un-01", "unanswerable", "code",
     "Where is the multipart streaming upload encoder implemented?", [], [],
     "requests builds multipart bodies in memory and has no streaming encoder; that lives in a separate toolbelt package."),
    ("r2-un-02", "unanswerable", "code",
     "Does this library ship a built-in request rate limiter?", [], [],
     "requests has no rate limiting at this commit."),
]

FLASK = [
    ("f2-id-01", "identifier", "code",
     "What does stream_with_context do?",
     [span(FL + "helpers.py", 63, 148)], [],
     "stream_with_context wraps a generator so it keeps running inside the active request context, which would otherwise be torn down before the generator is consumed."),
    ("f2-id-02", "identifier", "code",
     "What does get_flashed_messages return?",
     [span(FL + "helpers.py", 360, 399)], [],
     "get_flashed_messages pulls the queued messages out of the session, optionally with their categories, and returns the same list on later calls in the same request."),
    ("f2-nl-01", "nl", "code",
     "How is a stored asset handed back while rejecting a name that tries to reach above the allowed root?",
     [span(FL + "helpers.py", 543, 584)], [],
     "This helper joins the requested name onto the base directory through a safe join that raises NotFound rather than escaping the directory."),
    ("f2-nl-02", "nl", "code",
     "What builds the automatic reply that lists which verbs a route will accept?",
     [span(FL + "app.py", 1092, 1106)], [],
     "This method asks the URL adapter for the allowed methods and sets them on an empty response, which is what answers an OPTIONS request by default."),
    ("f2-cm-01", "commit", "commits",
     "Why did the test suite stop using a private fixture API?",
     [], ["548994ea0c61465574cbfdd636a894a692f54b94",
          "5ce121dd841e2dc2594d0ed3954278f4101d3521"],
     "Both the merge and the implementing commit are titled for replacing the use of a private monkeypatch fixture API."),
    ("f2-un-01", "unanswerable", "code",
     "Where is the built-in rate limiting middleware?", [], [],
     "Flask ships no rate limiter; that is an extension."),
    ("f2-un-02", "unanswerable", "code",
     "Where is the built-in CSRF protection implemented?", [], [],
     "Flask itself has no CSRF protection; it lives in a separate extension."),
]

FASTAPI = [
    ("a2-id-01", "identifier", "code",
     "What does get_value_or_default return?",
     [span("fastapi/utils.py", 121, 136)], [],
     "get_value_or_default returns the first argument that is not a DefaultPlaceholder, falling back to the first argument when all of them are placeholders."),
    ("a2-nl-01", "nl", "code",
     "What refuses a configured upload ceiling that is not a whole number at or above zero?",
     [span("fastapi/_body_limit.py", 21, 29)], [],
     "This function raises a ValueError for a boolean, a non-integer, or anything below zero, while allowing None to mean unset."),
    ("a2-cm-01", "commit", "commits",
     "Why were the limits on form parsing made configurable?",
     [], ["b0a616d9fa301a50bf5809c64f97e5f2d6ae941d"],
     "This commit adds configurable form parsing limits."),
    ("a2-cm-02", "commit", "commits",
     "Why was a cap on how many dependencies run at once introduced?",
     [], ["fc07dde8803e36431be12224c12940ee9fb489b3"],
     "This commit adds dependency concurrency limits via a max_concurrency argument."),
    ("a2-un-01", "unanswerable", "code",
     "Where is the built-in ORM session management implemented?", [], [],
     "FastAPI ships no ORM integration; sessions are the application's concern."),
    ("a2-un-02", "unanswerable", "code",
     "How do I enable the bundled rate limiting dependency?", [], [],
     "FastAPI has no bundled rate limiter."),
]


def main() -> None:
    rows = []
    for repo, items in (("hono", HONO), ("requests", REQUESTS),
                        ("flask", FLASK), ("fastapi", FASTAPI)):
        for qid, qtype, route, question, gold, commits, evidence in items:
            rows.append({
                "id": qid,
                "repo": repo,
                "type": qtype,
                "route": route,
                "split": SPLIT,
                "question": question,
                "gold": gold,
                "gold_commits": commits,
                "evidence": evidence,
            })

    assert len({r["id"] for r in rows}) == len(rows), "duplicate question ids"
    for row in rows:
        answerable = row["type"] != "unanswerable"
        assert answerable == bool(row["gold"] or row["gold_commits"]), \
            f"{row['id']}: gold does not match its type"

    answerable = [r for r in rows if r["type"] != "unanswerable"]
    unanswerable = [r for r in rows if r["type"] == "unanswerable"]
    assert len(answerable) == 20, f"expected 20 answerable, got {len(answerable)}"
    assert len(unanswerable) == 8, f"expected 8 unanswerable, got {len(unanswerable)}"

    # Nothing may be reused from the first gold set - same question text or the
    # same gold span would make this split seen.
    original = EVAL_ROOT / "gold.jsonl"
    if original.exists():
        seen_q, seen_spans, seen_commits = set(), set(), set()
        for line in original.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            old = json.loads(line)
            seen_q.add(old["question"].lower())
            for sp in old["gold"]:
                seen_spans.add((sp["file"], sp["start"], sp["end"]))
            seen_commits.update(old["gold_commits"])
        for row in rows:
            assert row["question"].lower() not in seen_q, f"{row['id']}: question reused"
            for sp in row["gold"]:
                assert (sp["file"], sp["start"], sp["end"]) not in seen_spans, \
                    f"{row['id']}: gold span reused from the first split"
            for sha in row["gold_commits"]:
                assert sha not in seen_commits, f"{row['id']}: gold commit reused"

    out = EVAL_ROOT / "gold_holdout2.jsonl"
    out.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    print(f"wrote {out.name} with {len(rows)} questions "
          f"({len(answerable)} answerable + {len(unanswerable)} unanswerable)")
    print(f"  by type: {dict(Counter(r['type'] for r in rows))}")
    print(f"  by repo: {dict(Counter(r['repo'] for r in rows))}")
    print("  no question, span or commit is reused from gold.jsonl")


if __name__ == "__main__":
    main()
