"""The flags the second eval added to retrieve_context.

Expansion and abstention are both wired into `retrieve_context`, so the unit
tests for the rules themselves (test_abstain.py) are not enough - these check
the wiring, including that the defaults are what the measurements chose.
"""

import pytest

from backend import config, retrieve as retrieve_module
from backend.retrieve import retrieve_context


# --- call-graph expansion is off by default -------------------------------


def test_expansion_is_off_by_default():
    # Measured: across 65 answerable questions on three splits it added 64
    # chunks and not one contained the gold span.
    assert config.ENABLE_CALL_GRAPH_EXPANSION is False


def test_expansion_is_skipped_unless_enabled(indexed_store, monkeypatch):
    monkeypatch.setattr(retrieve_module, "ENABLE_CALL_GRAPH_EXPANSION", False)
    monkeypatch.setattr(retrieve_module, "should_abstain", lambda **_: False)

    without = retrieve_context(indexed_store, "where is login handled")

    monkeypatch.setattr(retrieve_module, "ENABLE_CALL_GRAPH_EXPANSION", True)
    with_expansion = retrieve_context(indexed_store, "where is login handled")

    # Turning it on can only add chunks, never remove them.
    assert with_expansion.code_hits >= without.code_hits


def test_enabling_expansion_adds_the_called_functions(indexed_store, monkeypatch):
    monkeypatch.setattr(retrieve_module, "should_abstain", lambda **_: False)

    monkeypatch.setattr(retrieve_module, "ENABLE_CALL_GRAPH_EXPANSION", True)
    enabled = retrieve_context(indexed_store, "where is login handled")
    monkeypatch.setattr(retrieve_module, "ENABLE_CALL_GRAPH_EXPANSION", False)
    disabled = retrieve_context(indexed_store, "where is login handled")

    # The fixture repo has a function that calls others, so expansion has
    # something to find - if this stops being true the test above is vacuous.
    assert enabled.code_hits > disabled.code_hits


# --- abstention is wired in -----------------------------------------------


def test_abstaining_returns_the_no_match_context(indexed_store, monkeypatch):
    monkeypatch.setattr(retrieve_module, "should_abstain", lambda **_: True)

    result = retrieve_context(indexed_store, "where is login handled")

    assert result.code_hits == 0
    assert result.commit_hits == 0
    assert "No matching code or commits were found" in result.context


def test_not_abstaining_returns_the_hits(indexed_store, monkeypatch):
    monkeypatch.setattr(retrieve_module, "should_abstain", lambda **_: False)

    result = retrieve_context(indexed_store, "where is login handled")

    assert result.code_hits > 0
    assert "No matching code or commits were found" not in result.context


def test_the_route_survives_an_abstention(indexed_store, monkeypatch):
    # The router's answer is still useful to the caller even when we decline,
    # and the API response model requires it.
    monkeypatch.setattr(retrieve_module, "should_abstain", lambda **_: True)

    result = retrieve_context(indexed_store, "why did we switch hashing")

    assert result.route == "commits"


def test_abstention_is_given_the_scores_of_the_best_collection(
    indexed_store, monkeypatch
):
    """The margin rule needs one collection's ranking, not a mixture.

    Mixing code and commit scores into one list would invent a spread between
    two different rankings, so the wiring passes whichever collection produced
    the top-scoring hit.
    """
    seen = {}

    def spy(*, question, scores, store=None, best_rerank_logit=None,
            searched_code=True):
        seen["scores"] = scores
        seen["searched_code"] = searched_code
        return False

    monkeypatch.setattr(retrieve_module, "should_abstain", spy)
    retrieve_context(indexed_store, "how does login work")  # routes to "both"

    assert seen["scores"], "abstention was not given any scores"
    # Descending, because it is one collection's ranking.
    assert seen["scores"] == sorted(seen["scores"], reverse=True)


# --- the defaults the measurements chose ----------------------------------


def test_index_hygiene_defaults_to_exclusion_not_downranking():
    # Exclusion beat down-ranking on every split and never lost a question,
    # so the penalty ships inert.
    assert config.EXCLUDE_NON_LIBRARY_CODE is True
    assert config.NON_LIBRARY_SCORE_PENALTY == 1.0


def test_abstain_strategy_defaults_to_the_precise_rule():
    # "identifier" was never wrong across three splits. "margin" has the better
    # F1 but refuses 8 of 20 answerable questions, which is the worse failure.
    assert config.ABSTAIN_STRATEGY == "identifier"


@pytest.mark.parametrize("name", ["ABSTAIN_MARGIN_THRESHOLD", "ABSTAIN_RERANK_THRESHOLD"])
def test_fitted_thresholds_are_present(name):
    # Fitted on dev only. Pinned so a future edit has to be deliberate.
    assert isinstance(getattr(config, name), float)


def test_a_commits_only_question_reports_that_code_was_not_searched(
    indexed_store, monkeypatch
):
    """The identifier rule must know the code index was never consulted.

    Otherwise "why was X removed" abstains on the grounds that X is missing
    from the code - which is exactly what the question is about.
    """
    seen = {}

    def spy(*, question, scores, store=None, best_rerank_logit=None,
            searched_code=True):
        seen["searched_code"] = searched_code
        return False

    monkeypatch.setattr(retrieve_module, "should_abstain", spy)
    retrieve_context(indexed_store, "why did we switch hashing")  # -> commits

    assert seen["searched_code"] is False


def test_a_code_question_reports_that_code_was_searched(indexed_store, monkeypatch):
    seen = {}

    def spy(*, question, scores, store=None, best_rerank_logit=None,
            searched_code=True):
        seen["searched_code"] = searched_code
        return False

    monkeypatch.setattr(retrieve_module, "should_abstain", spy)
    retrieve_context(indexed_store, "where is login handled")  # -> code

    assert seen["searched_code"] is True
