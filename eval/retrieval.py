"""Retrieval as a callable, for evaluation. No LLM is ever involved here.

`retrieve(query, k, config, index=...)` returns ranked `Result`s. The default
config is production behaviour; every other config changes one thing, so a
difference in the numbers can be attributed to that one thing.

Routing and call-graph expansion are *imported* from `backend.retrieve` rather
than reimplemented - copies would let the eval drift from the app and still
look green. `eval/parity_check.py` proves the default config matches
`backend.retrieve.retrieve_context` on the same queries.

One deliberate difference from production, which changes no result:

  Production puts the relevance floor inside the vector store, via the
  embedder's `score_threshold`, so Qdrant applies it during search. Here the
  stores are built unfiltered and the floor is applied afterwards. A threshold
  is a monotone cut on a descending score ordering, so "the top-k points above
  the floor" and "the above-floor members of the top-k" are the same set.
  That lets one index serve both the production-parity run and the unfiltered
  rankings that hit@k needs, instead of indexing the corpus twice.
  parity_check.py confirms this empirically rather than taking it on trust.
"""

from __future__ import annotations

import shutil
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path

from backend.config import (
    CODE_COLLECTION,
    COMMIT_COLLECTION,
    DEFAULT_TOP_K,
    SEMANTIC_SCORE_THRESHOLD,
)

# The app's own router, expander and down-ranking search. Not copies - the
# eval must measure the shipped implementation, not a parallel one.
from backend.rerank import payload_text, rerank_scores
from backend.retrieve import classify_query, expand_via_calls, search_code
from backend.vectorstore import (
    FastEmbedEmbedder,
    RepoVectorStore,
    SearchHit,
    TfidfEmbedder,
)
from eval.corpus import CACHE_DIR, RepoCorpus

TFIDF = "tfidf"
DENSE = "dense"
HYBRID = "hybrid"


@dataclass(frozen=True)
class Result:
    """One retrieved item, flattened to what scoring needs."""

    collection: str
    score: float
    key: str
    file: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    commit_hash: str | None = None
    name: str | None = None
    via_expansion: bool = False
    rerank_score: float | None = None


@dataclass(frozen=True)
class RetrievalConfig:
    """Which vectors, and whether call-graph expansion runs."""

    name: str
    vectors: str = DENSE
    expansion: bool = True
    # None disables the floor, which is what the ranking metrics need. The
    # production default is the semantic embedder's own floor.
    score_floor: float | None = SEMANTIC_SCORE_THRESHOLD
    rrf_k: int = 60
    # How deep each ranked list is read before fusing - deeper than k, so RRF
    # can promote something one vector type ranked badly.
    fusion_depth: int = 50

    # Index hygiene. `exclude_non_library` selects the corpus variant, so it is
    # an index-time choice and the caller must hand this config the matching
    # RepoIndex. `non_library_penalty` is a query-time choice and works against
    # the full index.
    exclude_non_library: bool = False
    non_library_penalty: float = 1.0

    # 0 disables cross-encoder reranking. Any higher value reranks that many
    # of the top code results and reorders them by the cross-encoder logit.
    rerank_top_n: int = 0

    def stores_needed(self) -> tuple[str, ...]:
        return (TFIDF, DENSE) if self.vectors == HYBRID else (self.vectors,)


# Production: dense vectors, expansion on, the semantic floor applied.
PRODUCTION = RetrievalConfig(name="production", vectors=DENSE, expansion=True)


def _make_embedder(vectors: str):
    """An embedder with its relevance floor neutralised.

    The floor is applied in `retrieve` instead - see the module docstring.
    """
    if vectors == TFIDF:
        return TfidfEmbedder()  # its floor is already 0.0
    embedder = FastEmbedEmbedder()
    embedder.score_threshold = 0.0  # instance attribute shadows the class one
    return embedder


def _key(collection: str, payload: dict) -> str:
    """Stable identity for fusion and de-duplication."""
    if collection == COMMIT_COLLECTION:
        return payload["commit_hash"]
    return payload["chunk_id"]


def _to_result(
    collection: str,
    hit: SearchHit,
    *,
    via_expansion: bool = False,
    score: float | None = None,
) -> Result:
    payload = hit.payload
    effective = hit.score if score is None else score

    if collection == COMMIT_COLLECTION:
        return Result(
            collection=collection,
            score=effective,
            key=payload["commit_hash"],
            commit_hash=payload["commit_hash"],
            via_expansion=via_expansion,
        )
    return Result(
        collection=collection,
        score=effective,
        key=payload["chunk_id"],
        file=payload["file_path"],
        start_line=payload["start_line"],
        end_line=payload["end_line"],
        name=payload.get("name"),
        via_expansion=via_expansion,
    )


class RepoIndex:
    """The built vector stores for one repo, one per vector type.

    Separate stores because TF-IDF and dense vectors have different widths and
    cannot share a Qdrant collection. Both are built from the same cached
    chunks, so the only thing that differs between configs is the vectors.

    Built fresh per process and reused across configs within a run. Qdrant's
    on-disk collections would survive a restart but the fitted embedder would
    not - TF-IDF needs its vocabulary back before it can embed a query at all -
    so there is nothing to gain from persisting them between runs.
    """

    def __init__(
        self,
        corpus: RepoCorpus,
        vector_types: tuple[str, ...],
        tag: str = "",
        persist: bool = False,
    ) -> None:
        self.corpus = corpus
        self.stores: dict[str, RepoVectorStore] = {}
        self.index_seconds: dict[str, float] = {}
        self.reused: dict[str, bool] = {}
        self._persist = persist

        if persist:
            # A dense index is safe to keep between runs: FastEmbedEmbedder.fit
            # is a no-op, so nothing corpus-specific is lost by not re-fitting.
            # That is not true of TF-IDF, which would lose its vocabulary and
            # then be unable to embed a query at all - so persistence is
            # opt-in and only used for the dense comparison runs.
            self._root = CACHE_DIR / "stores" / f"{corpus.repo}-{corpus.commit[:12]}{tag}"
            self._root.mkdir(parents=True, exist_ok=True)
        else:
            self._root = Path(tempfile.mkdtemp(prefix=f"eval_{corpus.repo}_"))

        for vectors in vector_types:
            store = RepoVectorStore(
                self._root / vectors,
                embedder_factory=lambda v=vectors: _make_embedder(v),
            )
            started = time.perf_counter()
            reused = True
            for collection, texts, payloads in (
                (CODE_COLLECTION, corpus.code_texts, corpus.code_payloads),
                (COMMIT_COLLECTION, corpus.commit_texts, corpus.commit_payloads),
            ):
                if persist and vectors != TFIDF and self._already_indexed(
                    store, collection, len(texts)
                ):
                    # Register the embedder without re-upserting. search()
                    # looks it up per collection and returns nothing if it is
                    # missing; for a pretrained model there is nothing to fit.
                    store._embedders[collection] = store._embedder_factory()
                else:
                    store.index(collection, texts, payloads)
                    reused = False
            self.index_seconds[vectors] = time.perf_counter() - started
            self.reused[vectors] = reused
            self.stores[vectors] = store

    @staticmethod
    def _already_indexed(store: RepoVectorStore, collection: str, expected: int) -> bool:
        """Is this collection already on disk with the right number of points?

        The count is the guard: a partially written collection from an
        interrupted run must be rebuilt, not silently reused.
        """
        try:
            if not store._client.collection_exists(collection):
                return False
            return store._client.count(collection).count == expected
        except Exception:
            return False

    def close(self) -> None:
        for store in self.stores.values():
            store.close()
        if not self._persist:
            shutil.rmtree(self._root, ignore_errors=True)


def _search(
    index: RepoIndex, vectors: str, collection: str, query: str, limit: int
) -> list[SearchHit]:
    return index.stores[vectors].search(collection, query, top_k=limit)


def _fuse(
    ranked_lists: list[list[SearchHit]], collection: str, rrf_k: int
) -> list[tuple[str, float, SearchHit]]:
    """Reciprocal rank fusion: score = sum of 1 / (rrf_k + rank), rank from 1.

    Plain Python, as specified. Rank is 1-based, the convention in the original
    RRF paper; with a fixed rrf_k the choice shifts every score by the same
    amount and cannot change the ordering.
    """
    scores: dict[str, float] = {}
    best_hit: dict[str, SearchHit] = {}

    for ranked in ranked_lists:
        for rank, hit in enumerate(ranked, start=1):
            key = _key(collection, hit.payload)
            scores[key] = scores.get(key, 0.0) + 1.0 / (rrf_k + rank)
            # Kept only to carry a payload forward; the fused score is what ranks.
            if key not in best_hit or hit.score > best_hit[key].score:
                best_hit[key] = hit

    ordered = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    return [(key, score, best_hit[key]) for key, score in ordered]


def _ranked_hits(
    index: RepoIndex,
    collection: str,
    query: str,
    k: int,
    config: RetrievalConfig,
) -> list[tuple[SearchHit, float]]:
    """The ranked (hit, score) pairs for one collection under one config.

    Shared by `retrieve` and by expansion seeding, so both see exactly the
    same ranking.
    """
    if config.vectors == HYBRID:
        lists = [
            _search(index, v, collection, query, config.fusion_depth)
            for v in (TFIDF, DENSE)
        ]
        fused = _fuse(lists, collection, config.rrf_k)
        # An RRF score is not a similarity, so a similarity floor cannot be
        # applied to it. The harness thresholds hybrid on its own scale.
        return [(hit, score) for _k, score, hit in fused][:k]

    if collection == CODE_COLLECTION and config.non_library_penalty < 1.0:
        # The shipped implementation, which over-fetches before penalising so
        # the penalty can actually promote library code from below the cutoff.
        hits = search_code(
            index.stores[config.vectors], query, top_k=k,
            penalty=config.non_library_penalty,
        )
    else:
        hits = _search(index, config.vectors, collection, query, k)

    if config.score_floor is not None:
        hits = [h for h in hits if h.score >= config.score_floor]
    return [(hit, hit.score) for hit in hits]


def retrieve(
    query: str,
    k: int = DEFAULT_TOP_K,
    config: RetrievalConfig = PRODUCTION,
    *,
    index: RepoIndex,
) -> list[Result]:
    """Route the query, search the chosen collection(s), return ranked results.

    Code results come first, then expansion results, then commit results -
    the order the app formats them in.
    """
    route = classify_query(query)
    results: list[Result] = []

    if route in ("code", "both"):
        ranked = _ranked_hits(index, CODE_COLLECTION, query, k, config)

        rerank_by_key: dict[str, float] = {}
        if config.rerank_top_n:
            # Reranking reads a deeper shortlist than k, then keeps the best k.
            # Reranking only the top k could reorder them but never rescue a
            # chunk the bi-encoder ranked below the cutoff, which is most of
            # what a cross-encoder is for.
            shortlist = _ranked_hits(
                index, CODE_COLLECTION, query, config.rerank_top_n, config
            )
            documents = [payload_text(hit.payload) for hit, _s in shortlist]
            logits = rerank_scores(query, documents)
            scored = sorted(
                zip(shortlist, logits), key=lambda pair: pair[1], reverse=True
            )
            ranked = [(hit, score) for (hit, score), _logit in scored[:k]]
            rerank_by_key = {
                _key(CODE_COLLECTION, hit.payload): logit
                for (hit, _s), logit in zip(shortlist, logits)
            }

        for hit, score in ranked:
            result = _to_result(CODE_COLLECTION, hit, score=score)
            logit = rerank_by_key.get(_key(CODE_COLLECTION, hit.payload))
            results.append(
                replace(result, rerank_score=logit) if logit is not None else result
            )

        if config.expansion and ranked:
            # expand_via_calls reads payload["calls"] off the best hit and does
            # an exact-name filtered lookup, so the vector type barely matters;
            # the dense store is used when both exist because that is what
            # production uses.
            store = index.stores.get(DENSE) or index.stores[config.vectors]
            seed = [hit for hit, _s in ranked]
            for hit in expand_via_calls(store, seed):
                results.append(
                    _to_result(CODE_COLLECTION, hit, via_expansion=True)
                )

    if route in ("commits", "both"):
        ranked = _ranked_hits(index, COMMIT_COLLECTION, query, k, config)
        results.extend(
            _to_result(COMMIT_COLLECTION, hit, score=score) for hit, score in ranked
        )

    return results
