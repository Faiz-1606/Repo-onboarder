

from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.config import ALLOWED_ORIGINS, FRONTEND_DIR, PORT, STORAGE_ROOT
from backend.generate import synthesize_answer
from backend.ingest import ingest_repo
from backend.models import (
    ChatRequest,
    ChatResponse,
    HealthResponse,
    IndexRequest,
    IndexResponse,
    IndexStats,
    IndexStatusResponse,
    ReviewCommentOut,
    ReviewRequest,
    ReviewResponse,
    ReviewUsage,
    SessionStatus,
)
from backend.retrieve import retrieve_context
from backend.vectorstore import RepoVectorStore

app = FastAPI(
    title="Repo Onboarding Assistant",
    description="Ask questions about an unfamiliar codebase, answered from its "
    "code and its commit history.",
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


@dataclass
class Session:
    """One indexed repository: how it is doing, and what it produced."""

    status: SessionStatus = "indexing"
    store: RepoVectorStore | None = None
    stats: IndexStats | None = None
    error: str | None = None



SESSIONS: dict[str, Session] = {}


def run_indexing(session_id: str, repo_url: str) -> None:
    """Background worker: clone, chunk, index, then flip the session to ready."""
    session = SESSIONS[session_id]
    store: RepoVectorStore | None = None

    try:
        store = RepoVectorStore(STORAGE_ROOT / session_id)
        stats = ingest_repo(repo_url, store)

        
        session.store = store
        session.stats = IndexStats(**stats)
        session.status = "ready"
    except Exception as exc:
        if store is not None:
            
            store.close()
        session.error = str(exc)
        session.status = "failed"


@app.post("/index", response_model=IndexResponse)
def start_indexing(
    request: IndexRequest,
    background_tasks: BackgroundTasks,
) -> IndexResponse:
    """Begin indexing a repository. Returns straight away."""
    session_id = str(uuid.uuid4())
    SESSIONS[session_id] = Session()
    background_tasks.add_task(run_indexing, session_id, request.repo_url)
    return IndexResponse(session_id=session_id, status="indexing")


@app.get("/index/{session_id}", response_model=IndexStatusResponse)
def indexing_status(session_id: str) -> IndexStatusResponse:
    """Poll target. Carries stats once ready, or the exception text if it failed."""
    session = SESSIONS.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    return IndexStatusResponse(
        status=session.status,
        stats=session.stats,
        error=session.error,
    )


@app.post("/chat", response_model=ChatResponse)
def chat(request: ChatRequest) -> ChatResponse:
    """Answer one question. Each call is independent - no conversation memory."""
    session = SESSIONS.get(request.session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")
    if session.status != "ready" or session.store is None:
        raise HTTPException(
            status_code=400,
            detail=f"Session is not ready to answer questions (status: {session.status})",
        )

    result = retrieve_context(session.store, request.question, top_k=request.top_k)
    answer = synthesize_answer(request.question, result.context)

    return ChatResponse(
        answer=answer,
        route=result.route,
        code_hits=result.code_hits,
        commit_hits=result.commit_hits,
    )


@app.post("/api/review", response_model=ReviewResponse)
def review_pull_request(request: ReviewRequest) -> ReviewResponse:
    """Review a GitHub pull request.

    Synchronous, unlike /index. A review is a handful of LLM calls rather than
    a whole repository walk, so the caller can wait - but it is the slowest
    endpoint here by a wide margin, and the frontend shows progress for it.

    Repo context is supplied by an already-indexed session when `session_id` is
    given. Without one the reviewer still works, on the diff alone; the response
    says which happened via `had_repo_context` so the UI can be honest about
    what the review could see.
    """
    # Imported here rather than at module scope so the Q&A app does not pay the
    # reviewer's import cost on startup, and so a deployment that never reviews
    # a PR never touches it.
    from reviewer.github import fetch_by_url
    from reviewer.llm import LLMClient
    from reviewer.pipeline import CONFIGS, review as run_review

    if request.config not in CONFIGS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown config {request.config!r}. "
                   f"Expected one of: {', '.join(CONFIGS)}",
        )

    try:
        pull = fetch_by_url(request.pr_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Could not fetch that pull request: {exc}",
        ) from None

    if not pull.head_files:
        raise HTTPException(
            status_code=422,
            detail="None of the changed files are in a language this project "
                   "parses (Python, JS, JSX, TS, TSX), so no units can be "
                   "reviewed.",
        )

    store = None
    if request.session_id:
        session = SESSIONS.get(request.session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Unknown session id.")
        if session.status != "ready":
            raise HTTPException(
                status_code=409,
                detail=f"That session is {session.status}; context needs a "
                       f"finished index.",
            )
        store = session.store

    result = run_review(
        pull.diff_text, pull.head_files, CONFIGS[request.config],
        LLMClient(), store=store,
    )

    usage = result.usage
    return ReviewResponse(
        pull_request=pull.slug,
        title=pull.title,
        config=result.config,
        comments=[
            ReviewCommentOut(
                file=c.file, line=c.line, severity=c.severity,
                problem=c.problem, evidence=c.evidence, author=c.author,
            )
            for c in result.comments
        ],
        units_reviewed=result.units,
        units_skipped=result.skipped_units,
        usage=ReviewUsage(
            calls=usage.get("calls", 0),
            live_calls=usage.get("live_calls", 0),
            total_tokens=usage.get("total_tokens", 0),
            llm_seconds=usage.get("llm_seconds", 0.0),
        ),
        wall_seconds=round(result.wall_seconds, 2),
        warnings=result.errors,
        had_repo_context=store is not None,
    )


@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """Liveness probe."""
    return HealthResponse(status="ok")



if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=PORT)
