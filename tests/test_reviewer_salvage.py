"""Tests for reading JSON that a model wrote while quoting code.

A reviewer's job is to quote the line it is complaining about, and code is
full of quote characters. Measured on the local holdout run: 34 responses -
394 comments - were complete, well-intentioned reviews that strict JSON
parsing rejected, and every one was thrown away as "no JSON object in
response". The loss landed on recall and looked like the model failing to find
bugs.
"""

from __future__ import annotations

from reviewer.schema import (
    extract_json_object,
    parse_comments,
    repair_unescaped_quotes,
    salvage_comments,
)


# --- escaping a quote the model meant literally -----------------------------


def test_repair_escapes_an_embedded_quote():
    raw = '{"evidence": "endpoint.rpartition(".")[1]"}'
    fixed = repair_unescaped_quotes(raw)
    assert fixed is not None
    assert extract_json_object(raw) == {"evidence": 'endpoint.rpartition(".")[1]'}


def test_repair_leaves_valid_json_alone():
    # None means "nothing to do", so the caller does not parse it twice.
    assert repair_unescaped_quotes('{"a": "b"}') is None


def test_repair_keeps_already_escaped_quotes():
    raw = '{"evidence": "say \\"hi\\""}'
    assert extract_json_object(raw) == {"evidence": 'say "hi"'}


# --- when escaping cannot win -----------------------------------------------


def test_salvage_reads_a_value_whose_quotes_look_structural():
    """`".html",` is character-for-character a string end plus a comma."""
    text = """```json
{
  "comments": [
    {
      "file": "src/flask/helpers.py",
      "line": 37,
      "severity": "high",
      "problem": "Use case-insensitive comparison.",
      "evidence": "return name.lower().endswith((".html", ".htm"))"
    }
  ]
}
```"""
    # Strict parsing and quote-repair both fail on this by construction.
    assert extract_json_object(text) is None

    outcome = parse_comments(text, author="single")
    assert not outcome.error
    assert outcome.salvaged is True
    assert len(outcome.comments) == 1
    comment = outcome.comments[0]
    assert comment.file == "src/flask/helpers.py"
    assert comment.line == 37
    assert comment.severity == "high"
    assert comment.problem == "Use case-insensitive comparison."
    # The embedded quotes survive, and the structural tail does not.
    assert comment.evidence == 'return name.lower().endswith((".html", ".htm"))'


def test_salvage_separates_consecutive_comments():
    text = """{"comments": [
    {"file": "a.py", "line": 1, "problem": "first", "evidence": "x = f(")"},
    {"file": "b.py", "line": 2, "problem": "second", "evidence": "y = g(")"}
  ]}"""
    records = salvage_comments(text)
    assert len(records) == 2
    assert [r["file"] for r in records] == ["a.py", "b.py"]
    assert [r["problem"] for r in records] == ["first", "second"]
    assert [r["line"] for r in records] == ["1", "2"]


def test_salvage_drops_the_trailing_object_brace():
    records = salvage_comments(
        '{"comments":[{"file":"a.py","line":9,"problem":"p","evidence":"code("}]}'
    )
    assert records[0]["evidence"] == "code("
    assert records[0]["problem"] == "p"


def test_salvage_finds_nothing_in_prose():
    # A 3B model sometimes answers with an essay. That is a real failure and
    # must stay a failure, not be salvaged into an empty success.
    prose = (
        "The changes in handle_http_exception are primarily related to the "
        "deprecation of the old signature and the addition of a parameter."
    )
    assert salvage_comments(prose) == []
    outcome = parse_comments(prose, author="single")
    assert outcome.error == "no JSON object in response"
    assert outcome.salvaged is False


def test_salvage_is_not_used_when_strict_parsing_works():
    outcome = parse_comments(
        '{"comments":[{"file":"a.py","line":3,"problem":"p","evidence":"e"}]}',
        author="correctness",
    )
    assert outcome.salvaged is False
    assert len(outcome.comments) == 1
    assert outcome.comments[0].author == "correctness"


def test_salvaged_comments_still_need_a_location():
    """The drop rule is not relaxed for salvaged output."""
    text = '{"comments":[{"problem":"no location","evidence":"f(")"}]}'
    outcome = parse_comments(text, author="single")
    assert outcome.comments == []
    assert outcome.dropped == 1
