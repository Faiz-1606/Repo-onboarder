"""Deciding whether the repository can answer the question at all.

The original mechanism was a floor on the raw cosine score. The eval showed it
fires on nothing: all 11 unanswerable questions scored above the 0.6 floor, the
worst at 0.910 for a class the repository does not contain. The reason is
structural - a bi-encoder score measures how close the nearest chunk is, and in
an index of thousands of chunks something is always close to any fluent English
sentence. The absolute score carries almost no signal about whether an answer
exists.

The rules here each look for a different kind of signal:

  margin      How much better is the best chunk than the ones behind it? A real
              answer tends to stand out from its neighbours; a question the
              repository cannot answer returns a flat shelf of equally mediocre
              matches. This needs no extra model and no extra latency, because
              the scores are already in hand.

  reranker    What does a model that reads the question and the chunk together
              think? Far more accurate than any function of the bi-encoder
              scores, at ~820 ms and ~190 MB.

  identifier  Did the question name a symbol that is not in the index at all?
              Narrow by construction - it only fires on questions that name an
              identifier - but when it fires it is close to certain.
"""

from __future__ import annotations

import re

from backend.config import (
    ABSTAIN_MARGIN_THRESHOLD,
    ABSTAIN_RERANK_THRESHOLD,
    ABSTAIN_STRATEGY,
    CODE_COLLECTION,
)

# A token shaped like a code identifier rather than an English word: snake_case,
# camelCase, PascalCase, or a dotted/qualified name. A plain lowercase word is
# deliberately excluded - "session" is both an English word and a class name,
# and treating it as an identifier would fire this rule on ordinary prose.
IDENTIFIER_SHAPED = re.compile(
    r"\b(?:"
    r"[a-z0-9]+_[a-z0-9_]+"          # snake_case
    r"|[a-z]+[A-Z][A-Za-z0-9]*"      # camelCase
    r"|[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*"  # PascalCase
    r")\b"
)


def identifier_candidates(question: str) -> list[str]:
    """Identifier-shaped tokens in the question, in order of appearance."""
    seen: list[str] = []
    for match in IDENTIFIER_SHAPED.finditer(question):
        token = match.group(0)
        if token not in seen:
            seen.append(token)
    return seen


def margin(scores: list[float]) -> float | None:
    """How far the best score sits above the worst one returned.

    None when there is nothing to compare against: a single result is not
    evidence either way, and treating it as zero separation would abstain on
    exactly the narrow queries that are most likely to be right.
    """
    if len(scores) < 2:
        return None
    return scores[0] - scores[-1]


def margin_abstains(
    scores: list[float],
    threshold: float = ABSTAIN_MARGIN_THRESHOLD,
) -> bool:
    """True when the top result fails to stand out from the rest."""
    separation = margin(scores)
    if separation is None:
        return False
    return separation < threshold


def rerank_abstains(
    best_logit: float | None,
    threshold: float = ABSTAIN_RERANK_THRESHOLD,
) -> bool:
    """True when the cross-encoder scores even the best chunk as irrelevant."""
    if best_logit is None:
        return False
    return best_logit < threshold


def identifier_abstains(question: str, store, collection: str = CODE_COLLECTION) -> bool:
    """True when the question names identifiers and the index holds none of them.

    Uses the same exact-name payload filter that call-graph expansion uses, so
    it asks the index directly rather than keeping a second copy of the symbol
    table in sync.

    Only fires when the question actually names something identifier-shaped. A
    question phrased entirely in prose yields no candidates and is answered,
    which is the honest behaviour - this rule has no opinion about prose.
    """
    candidates = identifier_candidates(question)
    if not candidates:
        return False

    for name in candidates:
        found = store.search(
            collection, name, top_k=1, filter_field="name", filter_value=name
        )
        if found:
            return False
    return True


def should_abstain(
    *,
    question: str,
    scores: list[float],
    store=None,
    best_rerank_logit: float | None = None,
    strategy: str = ABSTAIN_STRATEGY,
    searched_code: bool = True,
) -> bool:
    """Apply the configured strategy. Unknown names answer rather than abstain.

    Failing toward answering is deliberate: a misconfigured strategy name
    should degrade to the old behaviour, not silently mute the whole system.

    `searched_code` guards the identifier rule, which asks the *code* index
    whether a symbol exists. On a history-only question that test is not just
    uninformative, it is backwards: "why was parse_header removed" names a
    symbol that is absent from the code index precisely because the commit
    being asked about removed it. Abstaining there would suppress the one
    commit that answers the question. So the rule has no standing when the
    code collection was not searched.
    """
    if strategy == "margin":
        return margin_abstains(scores)
    if strategy == "reranker":
        return rerank_abstains(best_rerank_logit)
    if strategy == "identifier":
        if not searched_code or store is None:
            return False
        return identifier_abstains(question, store)
    return False
