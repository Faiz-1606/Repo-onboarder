"""Deciding whether to answer at all.

Why this exists: the shipped 0.6 cosine floor fired on none of the 11
unanswerable questions in the eval - one of them scored 0.910 - because a
bi-encoder score measures how close the nearest chunk is, not whether it
answers anything. These tests pin the replacement rules.
"""

import pytest

from backend.abstain import (
    identifier_abstains,
    identifier_candidates,
    margin,
    margin_abstains,
    rerank_abstains,
    should_abstain,
)
from backend.vectorstore import SearchHit


# --- identifier detection -------------------------------------------------


@pytest.mark.parametrize(
    "question, expected",
    [
        ("What does super_len do?", ["super_len"]),
        ("Explain ensure_multipart_is_installed.", ["ensure_multipart_is_installed"]),
        ("What does getRuntimeKey return?", ["getRuntimeKey"]),
        ("Where is CaseInsensitiveDict implemented?", ["CaseInsensitiveDict"]),
        ("What does parseCidrPrefix validate?", ["parseCidrPrefix"]),
        # Several, de-duplicated and in order.
        ("Does send_file call send_from_directory?", ["send_file", "send_from_directory"]),
        ("send_file and send_file again", ["send_file"]),
    ],
)
def test_identifier_shaped_tokens_are_found(question, expected):
    assert identifier_candidates(question) == expected


@pytest.mark.parametrize(
    "question",
    [
        "How are passwords hashed?",
        "What stops the client looping forever when every reply sends it onward again?",
        "Where is the built-in object-relational mapper defined?",
        "Why was support for an older Python release dropped?",
        "How do I turn on HTTP/2 support?",
    ],
)
def test_plain_prose_names_no_identifier(question):
    # A lowercase English word must not count as an identifier: "session" is
    # both a word and a class name, and treating it as one would fire this
    # rule on ordinary questions. An all-caps acronym is not one either.
    assert identifier_candidates(question) == []


@pytest.mark.parametrize(
    "question, expected",
    [
        ("Does this library ship a built-in WebSocket client?", ["WebSocket"]),
        ("How do I enable the bundled GraphQL endpoint?", ["GraphQL"]),
    ],
)
def test_capitalised_technology_names_count_as_identifiers(question, expected):
    """Documented behaviour, with a real upside and a real risk.

    A PascalCase token cannot be distinguished from a class name by shape
    alone, so "WebSocket" is treated like "CaseInsensitiveDict". That is
    useful: both example questions are unanswerable, and because neither name
    is a symbol in the index the identifier rule abstains on them correctly.

    The risk is the mirror image - an *answerable* question that mentions a
    technology by name, say "how does the TypeScript chunker work", would also
    abstain if "TypeScript" happens not to be a symbol. The rule is therefore
    only safe where precision matters more than recall, which is why it is not
    the default. See eval/REPORT.md for its measured precision.
    """
    assert identifier_candidates(question) == expected


# --- the margin rule ------------------------------------------------------


def test_margin_is_the_spread_of_the_returned_scores():
    assert margin([0.90, 0.80, 0.70]) == pytest.approx(0.20)


def test_margin_is_undefined_for_fewer_than_two_results():
    # One result is not evidence either way, and calling it zero separation
    # would abstain on exactly the narrow queries most likely to be right.
    assert margin([0.9]) is None
    assert margin([]) is None


def test_margin_abstains_on_a_flat_shelf_of_results():
    assert margin_abstains([0.812, 0.808, 0.805], threshold=0.03) is True


def test_margin_answers_when_the_top_result_stands_out():
    assert margin_abstains([0.88, 0.70, 0.66], threshold=0.03) is False


def test_margin_answers_when_there_is_nothing_to_compare():
    assert margin_abstains([0.5], threshold=0.5) is False


# --- the reranker rule ----------------------------------------------------


def test_reranker_abstains_on_a_low_logit():
    assert rerank_abstains(-10.5, threshold=-7.0) is True


def test_reranker_answers_on_a_high_logit():
    assert rerank_abstains(2.3, threshold=-7.0) is False


def test_reranker_answers_when_it_did_not_run():
    assert rerank_abstains(None, threshold=-7.0) is False


# --- the identifier rule --------------------------------------------------


class FakeStore:
    """Answers exact-name filtered lookups from a fixed symbol table."""

    def __init__(self, known):
        self.known = set(known)
        self.queried = []

    def search(self, collection, query, top_k=5, filter_field=None, filter_value=None):
        self.queried.append(filter_value)
        if filter_value in self.known:
            return [SearchHit(score=1.0, payload={"name": filter_value})]
        return []


def test_identifier_rule_abstains_when_the_symbol_is_absent():
    store = FakeStore(known={"super_len"})

    assert identifier_abstains("What does total_bytes_sent do?", store) is True
    assert store.queried == ["total_bytes_sent"]


def test_identifier_rule_answers_when_the_symbol_exists():
    store = FakeStore(known={"super_len"})

    assert identifier_abstains("What does super_len do?", store) is False


def test_identifier_rule_answers_if_any_named_symbol_exists():
    store = FakeStore(known={"send_file"})

    assert identifier_abstains("Does nope_missing call send_file?", store) is False


def test_identifier_rule_does_not_fire_on_prose():
    store = FakeStore(known=set())

    # No identifier named, so the rule has no opinion and must not abstain.
    assert identifier_abstains("Where is the built-in ORM defined?", store) is False
    assert store.queried == []


# --- dispatch -------------------------------------------------------------


def test_should_abstain_dispatches_to_margin():
    assert should_abstain(
        question="anything", scores=[0.81, 0.80], strategy="margin"
    ) is True


def test_should_abstain_dispatches_to_reranker():
    assert should_abstain(
        question="anything", scores=[], best_rerank_logit=-11.0, strategy="reranker"
    ) is True


def test_should_abstain_dispatches_to_identifier():
    store = FakeStore(known=set())

    assert should_abstain(
        question="What does missing_thing do?", scores=[0.9, 0.1],
        store=store, strategy="identifier",
    ) is True


def test_none_strategy_never_abstains():
    assert should_abstain(
        question="anything", scores=[0.81, 0.80], strategy="none"
    ) is False


def test_an_unknown_strategy_answers_rather_than_muting_everything():
    # Failing toward answering is deliberate: a typo in the setting should
    # degrade to the old behaviour, not silently mute the whole system.
    assert should_abstain(
        question="anything", scores=[0.81, 0.80], strategy="typo"
    ) is False


# --- the identifier rule has no standing on a history-only question -------


def test_identifier_rule_is_skipped_when_code_was_not_searched():
    """A "why was X removed" question names a symbol that is *supposed* to be
    absent from the code index - the commit being asked about removed it.

    Abstaining there would suppress the one commit that answers the question,
    so the rule only applies when the code collection was actually searched.
    """
    store = FakeStore(known=set())

    assert should_abstain(
        question="Why was parse_header removed?",
        scores=[0.9, 0.5],
        store=store,
        strategy="identifier",
        searched_code=False,
    ) is False
    assert store.queried == [], "the code index should not even be consulted"


def test_identifier_rule_still_applies_when_code_was_searched():
    store = FakeStore(known=set())

    assert should_abstain(
        question="What does parse_header do?",
        scores=[0.9, 0.5],
        store=store,
        strategy="identifier",
        searched_code=True,
    ) is True


def test_searched_code_does_not_gate_the_other_rules():
    # The margin rule is about score shape, not about symbols, so a
    # history-only question must still be able to abstain on it.
    assert should_abstain(
        question="why did it change", scores=[0.81, 0.80],
        strategy="margin", searched_code=False,
    ) is True
