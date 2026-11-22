"""Parsing what the agents actually return, and the critic's filtering.

Small models get the JSON schema right far more often than the content, but
"far more often" is not "always". These tests pin the parsing contract: forgiving
about packaging, strict about meaning, and counting what it throws away instead
of hiding it.
"""

import pytest

from reviewer.agents import deterministic_critic
from reviewer.schema import (
    ReviewComment,
    extract_json_object,
    parse_comments,
    parse_plan,
)


# --- unwrapping -----------------------------------------------------------


def test_a_bare_object_parses():
    assert extract_json_object('{"comments": []}') == {"comments": []}


def test_a_fenced_block_is_unwrapped():
    text = '```json\n{"comments": [{"file": "a.py"}]}\n```'

    assert extract_json_object(text)["comments"] == [{"file": "a.py"}]


def test_prose_around_the_object_is_discarded():
    text = 'Here is my review:\n{"comments": []}\nHope that helps!'

    assert extract_json_object(text) == {"comments": []}


def test_a_bare_list_is_wrapped_as_comments():
    assert extract_json_object('[{"file": "a.py"}]') == {"comments": [{"file": "a.py"}]}


@pytest.mark.parametrize("text", ["", "   ", "no json here at all", "{broken"])
def test_unparseable_text_yields_none(text):
    assert extract_json_object(text) is None


# --- comment validation ---------------------------------------------------


def _one(**overrides):
    payload = {"file": "a.py", "line": 10, "severity": "high",
               "problem": "something is wrong", "evidence": "x = 1"}
    payload.update(overrides)
    import json
    return json.dumps({"comments": [payload]})


def test_a_well_formed_comment_parses():
    outcome = parse_comments(_one(), author="correctness")

    assert len(outcome.comments) == 1
    assert outcome.comments[0].author == "correctness"
    assert outcome.dropped == 0


@pytest.mark.parametrize("missing", ["file", "line", "problem"])
def test_a_comment_without_a_location_or_problem_is_dropped(missing):
    """Not repairable: a finding with no location cannot be matched against a
    gold range or shown to a reviewer, so it is not a finding."""
    import json
    payload = {"file": "a.py", "line": 10, "problem": "p"}
    del payload[missing]
    text = json.dumps({"comments": [payload]})

    outcome = parse_comments(text, author="single")

    assert outcome.comments == []
    assert outcome.dropped == 1


def test_an_unknown_severity_is_downgraded_not_discarded():
    outcome = parse_comments(_one(severity="CRITICAL!!"), author="single")

    assert outcome.comments[0].severity == "low"


@pytest.mark.parametrize("raw, expected", [("42", 42), ("L42", 42), ("42-45", 42)])
def test_a_stringy_line_number_is_coerced(raw, expected):
    outcome = parse_comments(_one(line=raw), author="single")

    assert outcome.comments[0].line == expected


def test_a_line_of_zero_is_rejected():
    # Lines are 1-based; 0 means the model had no idea.
    outcome = parse_comments(_one(line=0), author="single")

    assert outcome.comments == []
    assert outcome.dropped == 1


def test_missing_evidence_is_kept_so_it_stays_measurable():
    """The critic drops unevidenced comments, but parsing keeps them, so
    "the agent gave no evidence" is countable rather than invisible."""
    outcome = parse_comments(_one(evidence=""), author="single")

    assert len(outcome.comments) == 1
    assert outcome.comments[0].evidence == ""


def test_non_dict_items_are_counted_as_dropped():
    outcome = parse_comments('{"comments": ["just a string", 42]}', author="single")

    assert outcome.comments == []
    assert outcome.dropped == 2


def test_findings_is_accepted_as_an_alias():
    outcome = parse_comments(
        '{"findings": [{"file": "a.py", "line": 3, "problem": "p"}]}', author="single"
    )

    assert len(outcome.comments) == 1


def test_a_non_list_comments_field_is_an_error_not_a_crash():
    outcome = parse_comments('{"comments": "none"}', author="single")

    assert outcome.comments == []
    assert outcome.error


def test_text_that_is_not_json_is_reported_as_such():
    outcome = parse_comments("I could not find any bugs.", author="single")

    assert outcome.raw_was_json is False
    assert outcome.error


# --- planner --------------------------------------------------------------


def test_a_plan_parses_and_filters_unknown_checks():
    text = ('{"plan": [{"unit": "a.py::f", '
            '"checks": ["correctness", "telepathy", "IMPACT"]}]}')

    outcome = parse_plan(text)

    assert outcome.plans[0].checks == ["correctness", "impact"]


def test_an_empty_check_list_is_a_valid_skip():
    outcome = parse_plan('{"plan": [{"unit": "a.py::f", "checks": [], '
                         '"skip_reason": "comment only"}]}')

    assert outcome.plans[0].checks == []
    assert outcome.plans[0].skip_reason == "comment only"


def test_a_plan_entry_without_a_unit_is_dropped():
    outcome = parse_plan('{"plan": [{"checks": ["correctness"]}]}')

    assert outcome.plans == []
    assert outcome.dropped == 1


# --- the deterministic critic --------------------------------------------


def _comment(line, severity="low", author="correctness", file="a.py"):
    return ReviewComment(file=file, line=line, severity=severity,
                         problem=f"issue at {line}", evidence="e", author=author)


def test_duplicates_on_adjacent_lines_are_merged():
    kept = deterministic_critic([
        _comment(10, author="correctness"),
        _comment(11, author="impact"),
    ])

    assert len(kept) == 1
    assert "impact" in kept[0].merged_from


def test_distant_comments_are_not_merged():
    kept = deterministic_critic([_comment(10), _comment(40)])

    assert len(kept) == 2


def test_comments_in_different_files_are_not_merged():
    kept = deterministic_critic([
        _comment(10, file="a.py"), _comment(10, file="b.py"),
    ])

    assert len(kept) == 2


def test_higher_severity_is_ranked_first():
    kept = deterministic_critic([
        _comment(10, severity="low"),
        _comment(40, severity="high"),
        _comment(70, severity="medium"),
    ])

    assert [c.severity for c in kept] == ["high", "medium", "low"]


def test_the_cap_is_respected():
    kept = deterministic_critic([_comment(i * 10) for i in range(1, 20)], cap=4)

    assert len(kept) == 4


def test_merging_keeps_the_more_severe_of_a_pair():
    kept = deterministic_critic([
        _comment(10, severity="low"), _comment(10, severity="high"),
    ])

    assert len(kept) == 1
    assert kept[0].severity == "high"


def test_nothing_in_nothing_out():
    assert deterministic_critic([]) == []
