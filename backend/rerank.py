"""Optional cross-encoder reranking, for deciding whether to answer at all.

A bi-encoder scores the question and a chunk independently and compares the
two vectors, which is what makes the index possible - every chunk is embedded
once, ahead of time. The cost is that it never sees the pair together, so its
score answers "how close is the nearest chunk", which in a large repository is
nearly independent of whether that chunk answers the question. That is why the
0.6 cosine floor turned out to fire on nothing: every unanswerable question in
the eval still had a neighbour above it.

A cross-encoder reads the question and the chunk *together* and emits a single
relevance logit. It cannot be precomputed, so it only runs over a shortlist the
bi-encoder already produced. Measured on this project:

  * +113 MB to load, +73 MB inference arena, 407 MB total alongside the
    embedding model - inside a 512 MB host, with about 100 MB spare.
  * ~41 ms per pair single-threaded, so ~820 ms to rerank 20 chunks.

That latency is the reason this is off by default. See eval/REPORT.md.
"""

from __future__ import annotations

from backend.config import (
    EMBEDDING_CACHE_DIR,
    EMBEDDING_THREADS,
    RERANK_MODEL,
)

# One loaded model shared by every caller, for the same reason the embedding
# model is: a pretrained cross-encoder holds no per-corpus state, so loading it
# twice would double 113 MB for nothing.
_SHARED_RERANKERS: dict[str, object] = {}


def _reranker(model_name: str):
    if model_name not in _SHARED_RERANKERS:
        # Deferred so the dependency stays optional and a deployment that never
        # reranks does not pay the import or the memory.
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        options = {"model_name": model_name, "threads": EMBEDDING_THREADS}
        if EMBEDDING_CACHE_DIR:
            options["cache_dir"] = EMBEDDING_CACHE_DIR
        _SHARED_RERANKERS[model_name] = TextCrossEncoder(**options)
    return _SHARED_RERANKERS[model_name]


def payload_text(payload: dict) -> str:
    """The text a stored chunk is shown to the cross-encoder as.

    Mirrors `backend.ingest._code_chunk_text` - signature and docstring ahead
    of the body - so the reranker reads the chunk the same way the index
    embedded it, rather than a different view of the same code.
    """
    parts = [f"{payload.get('kind', '')} {payload.get('name', '')}".strip()]
    if payload.get("parent"):
        parts.append(f"in class {payload['parent']}")
    if payload.get("docstring"):
        parts.append(payload["docstring"])
    if payload.get("source"):
        parts.append(payload["source"])
    return "\n".join(parts)


def rerank_scores(
    query: str,
    documents: list[str],
    model_name: str = RERANK_MODEL,
) -> list[float]:
    """Relevance logits for each document against the query, in input order.

    These are logits, not similarities: roughly -11 for unrelated text up to
    about +10 for a direct answer. The scale is wide and signed, which is what
    makes a threshold on it meaningful where a cosine threshold was not.
    """
    if not documents:
        return []
    return [float(score) for score in _reranker(model_name).rerank(query, documents)]
