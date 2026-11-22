"""Builds eval/gold.jsonl. The gold set is authored here so it is reviewable.

Every gold span was taken from `eval/inspect_chunks.py` output at the pinned
commit, not typed from memory, and `eval/validate_gold.py` re-checks each one
against the corpus. Label corrections after the first run are logged in
eval/LABEL_CHANGES.md.

  python eval/build_gold.py
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

EVAL_ROOT = Path(__file__).resolve().parent


def span(file: str, start: int, end: int) -> dict:
    return {"file": file, "start": start, "end": end}


RQ = "src/requests/"
FL = "src/flask/"

# (id, type, route, split, question, gold spans, gold commits, evidence)
REQUESTS = [
    ("r-id-01", "identifier", "code", "dev",
     "What is the purpose of the super_len function?",
     [span(RQ + "utils.py", 160, 228)], [],
     "super_len is the function that computes a payload length, trying __len__, a len attribute, fstat on a file descriptor, then tell/seek."),
    ("r-id-02", "identifier", "code", "dev",
     "Where is CaseInsensitiveDict implemented?",
     [span(RQ + "structures.py", 20, 93)], [],
     "The CaseInsensitiveDict class is defined here, including the lower_items helper its docstring advertises."),
    ("r-id-03", "identifier", "code", "holdout",
     "What does should_strip_auth decide?",
     [span(RQ + "sessions.py", 154, 184)], [],
     "should_strip_auth is the method whose docstring says it decides whether the Authorization header is removed when redirecting."),
    ("r-id-04", "identifier", "code", "dev",
     "Explain what guess_json_utf does.",
     [span(RQ + "utils.py", 1008, 1037)], [],
     "guess_json_utf inspects the byte-order mark and null-byte pattern of a JSON byte string to name its UTF encoding."),
    ("r-id-05", "identifier", "code", "dev",
     "Find the cert_verify method on the HTTP adapter.",
     [span(RQ + "adapters.py", 307, 363)], [],
     "cert_verify is defined on HTTPAdapter here and resolves the CA bundle and client certificate paths for the connection."),

    ("r-nl-01", "nl", "code", "dev",
     "How does the library work out the size of what it is about to send?",
     [span(RQ + "utils.py", 160, 228)], [],
     "This is the body-size computation: it tries a length attribute, then fstat on a file descriptor, then the current and end offsets."),
    ("r-nl-02", "nl", "code", "dev",
     "If a server sends the client onward to a different machine, what keeps the original credentials from going along too?",
     [span(RQ + "sessions.py", 154, 184)], [],
     "This method returns true when the scheme, host or port of the new target differs, which is what causes the header carrying credentials to be dropped."),
    ("r-nl-03", "nl", "code", "dev",
     "What stops the client looping forever when every reply sends it onward again?",
     [span(RQ + "sessions.py", 186, 307)], [],
     "The generator that follows hops counts them and raises once the configured ceiling is passed."),
    ("r-nl-04", "nl", "code", "holdout",
     "How does the client work out how to decode a reply when the server never says?",
     [span(RQ + "models.py", 896, 904)], [],
     "This property delegates to whichever detection library is installed and falls back to utf-8 when none is."),
    ("r-nl-05", "nl", "code", "dev",
     "What happens to a file that was already partly consumed when the same call has to be repeated?",
     [span(RQ + "utils.py", 1139, 1155)], [],
     "This helper moves the handle back to the offset recorded before the first attempt, and raises when it cannot."),
    ("r-nl-06", "nl", "code", "holdout",
     "How does the client decide to skip a configured intermediary for one particular destination?",
     [span(RQ + "utils.py", 810, 870)], [],
     "This function evaluates the bypass list, including network-range and exact-name matching, to decide whether to go direct."),
    ("r-nl-07", "nl", "code", "dev",
     "Which call turns an unsuccessful reply into an exception?",
     [span(RQ + "models.py", 1144, 1171)], [],
     "This method inspects the numeric result and raises with a formatted message for client and server failures."),

    ("r-cm-01", "commit", "commits", "dev",
     "Why were leading slashes kept in the request path?",
     [], ["fd628095d7b9ddbf3e987d8a4bf0e6062768916f"],
     "This commit is titled Preserve leading slashes in request path_url and is the change that introduced the behaviour."),
    ("r-cm-02", "commit", "commits", "holdout",
     "Why was a self-reference prevented in the redirect history?",
     [], ["ef439eb779c1eba7cbdeeeb302b11e1e061b4b7d"],
     "This commit, Prevent Response self-reference in redirect history, is the only indexed change addressing it."),
    ("r-cm-03", "commit", "commits", "dev",
     "Why were the digest authentication hash algorithms changed to declare they are not used for security?",
     [], ["a044b020dea43230585126901684a0f30ec635a8"],
     "This commit moves the digest hashes to usedforsecurity=False, which is exactly what the question asks about."),

    ("r-un-01", "unanswerable", "code", "dev",
     "Does this library ship a built-in WebSocket client?", [], [],
     "requests has no WebSocket support at this commit, so there is no code to cite."),
    ("r-un-02", "unanswerable", "code", "holdout",
     "How do I turn on HTTP/2 support?", [], [],
     "requests speaks HTTP/1.1 only through urllib3 at this commit; no such switch exists."),
    ("r-un-03", "unanswerable", "code", "dev",
     "Where is the asynchronous session class implemented?", [], [],
     "requests is synchronous at this commit; there is no async session."),
    ("r-un-04", "unanswerable", "commits", "dev",
     "Why was the built-in response caching layer removed?", [], [],
     "requests never had a built-in response cache, so no commit removed one."),
]

FLASK = [
    ("f-id-01", "identifier", "code", "dev",
     "What does the send_file helper do?",
     [span(FL + "helpers.py", 417, 540)], [],
     "send_file is defined here and its docstring states it sends the contents of a file to the client."),
    ("f-id-02", "identifier", "code", "holdout",
     "What is from_prefixed_env for?",
     [span(FL + "config.py", 126, 185)], [],
     "This method loads environment variables beginning with the configured prefix and coerces their values."),
    ("f-id-03", "identifier", "code", "dev",
     "Explain the should_set_cookie method.",
     [span(FL + "sessions.py", 233, 247)], [],
     "should_set_cookie is the session hook whose docstring describes when a Set-Cookie header is emitted."),
    ("f-id-04", "identifier", "code", "dev",
     "What does ensure_sync do?",
     [span(FL + "app.py", 1108, 1120)], [],
     "ensure_sync wraps coroutine view functions so a blocking worker can call them, returning plain functions untouched."),
    ("f-id-05", "identifier", "code", "dev",
     "Where is copy_current_request_context defined?",
     [span(FL + "ctx.py", 154, 206)], [],
     "The copy_current_request_context decorator is defined here, for running a background task inside the active context."),

    ("f-nl-01", "nl", "code", "dev",
     "How do I hand something stored on disk back to the caller?",
     [span(FL + "helpers.py", 417, 540)], [],
     "This helper accepts either a path or an open handle and builds the reply that streams it out."),
    ("f-nl-02", "nl", "code", "dev",
     "How can settings be picked up from the surrounding shell instead of being written in the source?",
     [span(FL + "config.py", 126, 185)], [],
     "This method reads prefixed variables out of the process environment, strips the prefix, and converts the values."),
    ("f-nl-03", "nl", "code", "holdout",
     "What decides whether the signed browser token is written again on a particular reply?",
     [span(FL + "sessions.py", 233, 247)], [],
     "This hook returns true when the stored data changed, or when it is permanent and refresh-on-each-request is enabled."),
    ("f-nl-04", "nl", "code", "dev",
     "How does a coroutine view get executed by a worker that only understands blocking calls?",
     [span(FL + "app.py", 1108, 1120)], [],
     "This method detects a coroutine function and wraps it so it is driven to completion synchronously."),
    ("f-nl-05", "nl", "code", "dev",
     "How does the framework locate the folder a given dotted name lives in?",
     [span(FL + "helpers.py", 587, 641)], [],
     "This function resolves a package or module to its containing directory, falling back to the working directory."),
    ("f-nl-06", "nl", "code", "holdout",
     "What happens when a view raises something unexpected that the application knows how to deal with?",
     [span(FL + "app.py", 880, 914)], [],
     "This method looks up a registered handler for the raised type and forwards protocol errors to the other path."),
    ("f-nl-07", "nl", "code", "dev",
     "What controls whether sibling subdomains also receive the stored browser token?",
     [span(FL + "sessions.py", 175, 185)], [],
     "This property produces the Domain attribute, which is what widens a cookie from one exact name to its subdomains."),

    ("f-cm-01", "commit", "commits", "dev",
     "Why was the splitting of bracketed network addresses corrected?",
     [], ["7203feabf723edae0286ae5dc64fec8ac4c91735",
          "de8429ffda8cfb54db175529e2bae72a24e1fa7e",
          "05e9c6bd630ecf4ec0ec884b1fc7901663737bc7"],
     "Three indexed commits cover this fix: the server-name parse, the session-transaction case, and the merge that titles it as the partition-on-colon bug."),
    ("f-cm-02", "commit", "commits", "dev",
     "Why was a dedicated decorator for query-string routes added?",
     [], ["d8eaaba824655046958d1a97f11780de460c3271",
          "89992954ec71b594b1b911f98977cdc8ad46a057"],
     "Both the merge and the implementing commit are titled for adding the query route decorator."),
    ("f-cm-03", "commit", "commits", "holdout",
     "Why was the template auto-escaping choice made to ignore letter case?",
     [], ["dcbede0cb00df32e7f1895e19e37d5f40a75d1f6",
          "9368fb3f3c52d74534d14c1bef03c79c103356cd"],
     "These two commits make the auto-escape extension comparison case-insensitive, which is the change asked about."),

    ("f-un-01", "unanswerable", "code", "holdout",
     "Where is the built-in object-relational mapper defined?", [], [],
     "Flask ships no ORM; persistence is left to extensions, so there is nothing to cite."),
    ("f-un-02", "unanswerable", "code", "dev",
     "How do I switch on the bundled admin dashboard?", [], [],
     "Flask has no bundled admin interface at this commit."),
    ("f-un-03", "unanswerable", "code", "dev",
     "Does the framework include a database migration command?", [], [],
     "There is no migration command in Flask itself; that lives in a separate extension."),
    ("f-un-04", "unanswerable", "commits", "dev",
     "Why was the bundled WebSocket support removed?", [], [],
     "Flask never bundled WebSocket support, so no commit removed it."),
]

FASTAPI = [
    ("a-id-01", "identifier", "code", "dev",
     "What does is_body_allowed_for_status_code check?",
     [span("fastapi/utils.py", 26, 40)], [],
     "This function returns false for anything under 200 plus 204, 205 and 304, which are the codes that may not carry a body."),
    ("a-id-02", "identifier", "code", "dev",
     "What is serialize_response responsible for?",
     [span("fastapi/routing.py", 329, 369)], [],
     "serialize_response validates the returned value against the response field and raises a validation error on failure."),
    ("a-id-03", "identifier", "code", "dev",
     "Explain ensure_multipart_is_installed.",
     [span("fastapi/dependencies/utils.py", 119, 145)], [],
     "This function imports the multipart parser and raises a runtime error naming the install problem when it is absent or the wrong package."),
    ("a-id-04", "identifier", "code", "holdout",
     "What does generate_unique_id produce?",
     [span("fastapi/utils.py", 95, 100)], [],
     "It builds an operation id from the route name and path, replacing non-word characters and appending the first method."),
    ("a-id-05", "identifier", "code", "dev",
     "Where is the HTTPBearer security class defined?",
     [span("fastapi/security/http.py", 224, 320)], [],
     "The HTTPBearer class is defined here and its docstring describes the credentials object it returns."),

    ("a-nl-01", "nl", "code", "dev",
     "Which numeric results mean the reply must not carry any content at all?",
     [span("fastapi/utils.py", 26, 40)], [],
     "This predicate encodes exactly that rule, naming the empty-body codes explicitly."),
    ("a-nl-02", "nl", "code", "holdout",
     "What check runs before file uploads are accepted, and what does it complain about?",
     [span("fastapi/dependencies/utils.py", 119, 145)], [],
     "This guard verifies the parsing library is present and is the right one, logging and raising a descriptive failure otherwise."),
    ("a-nl-03", "nl", "code", "dev",
     "How are nested mappings combined so that inner keys are not lost?",
     [span("fastapi/utils.py", 103, 118)], [],
     "This routine recurses when both sides hold a mapping and concatenates when both hold a sequence, rather than overwriting."),
    ("a-nl-04", "nl", "code", "dev",
     "How are the names written inside curly braces in a route pattern pulled out?",
     [span("fastapi/utils.py", 43, 44)], [],
     "This one-liner runs a regular expression over the pattern and returns the braced names as a set."),
    ("a-nl-05", "nl", "code", "holdout",
     "How is a blocking view kept from stalling the event loop?",
     [span("fastapi/routing.py", 372, 385)], [],
     "This function awaits a coroutine endpoint directly but dispatches a plain one to a worker thread instead."),
    ("a-nl-06", "nl", "code", "dev",
     "What is done with values like infinity before a reply is encoded?",
     [span("fastapi/routing.py", 318, 326)], [],
     "This helper walks the data and replaces non-finite numbers, preserving dictionary keys, before encoding."),

    ("a-cm-01", "commit", "commits", "dev",
     "Why was a configurable ceiling on incoming payload size introduced?",
     [], ["55ee14be5e915409a2150366a64f8b26c9ae7c83"],
     "This commit adds configurable request body size limits, which is the feature the question is about."),
    ("a-cm-02", "commit", "commits", "holdout",
     "Why was support for an older Python release dropped?",
     [], ["28eaf6a22c4e70f415868132d5ca948d21821360"],
     "This is the breaking-change commit that drops Python 3.10 in the indexed window."),
    ("a-cm-03", "commit", "commits", "dev",
     "Why did cleanup of yield-based dependencies change when a request is cancelled?",
     [], ["5f4f9c197654e22c39456bd9c3928069d54c0c41"],
     "This commit fixes async yield dependency cleanup on cancellation, the exact behaviour asked about."),
    ("a-cm-04", "commit", "commits", "dev",
     "Why is the read position of an uploaded file preserved during conversion?",
     [], ["b47e166dd56023e65812de7904416794b8fdfc8d"],
     "This commit preserves uploaded file positions when converting to bytes."),

    ("a-un-01", "unanswerable", "code", "dev",
     "Where is the built-in database migration tool implemented?", [], [],
     "FastAPI ships no migration tooling, so there is nothing to cite."),
    ("a-un-02", "unanswerable", "code", "dev",
     "How do I enable the bundled server-rendered admin interface?", [], [],
     "FastAPI has no bundled admin interface."),
    ("a-un-03", "unanswerable", "code", "holdout",
     "Does the framework provide a built-in background job queue with retries?", [], [],
     "FastAPI offers fire-and-forget background tasks only; there is no queue with retry semantics."),
]


def main() -> None:
    rows = []
    for repo, items in (("requests", REQUESTS), ("flask", FLASK), ("fastapi", FASTAPI)):
        for qid, qtype, route, split, question, gold, commits, evidence in items:
            rows.append({
                "id": qid,
                "repo": repo,
                "type": qtype,
                "route": route,
                "split": split,
                "question": question,
                "gold": gold,
                "gold_commits": commits,
                "evidence": evidence,
            })

    assert len({r["id"] for r in rows}) == len(rows), "duplicate question ids"
    for row in rows:
        answerable = row["type"] != "unanswerable"
        has_gold = bool(row["gold"] or row["gold_commits"])
        assert answerable == has_gold, f"{row['id']}: gold does not match its type"

    out = EVAL_ROOT / "gold.jsonl"
    out.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    print(f"wrote {out.relative_to(EVAL_ROOT.parent)} with {len(rows)} questions")
    for label, key in (("type", "type"), ("repo", "repo"), ("split", "split")):
        print(f"  by {label:5}: {dict(Counter(r[key] for r in rows))}")
    held = [r for r in rows if r["split"] == "holdout"]
    print(f"  holdout by type: {dict(Counter(r['type'] for r in held))}")
    print(f"  holdout by repo: {dict(Counter(r['repo'] for r in held))}")


if __name__ == "__main__":
    main()
