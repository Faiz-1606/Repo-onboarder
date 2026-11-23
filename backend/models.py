

from typing import Literal

from pydantic import BaseModel, Field

from backend.config import DEFAULT_TOP_K


Route = Literal["code", "commits", "both"]
SessionStatus = Literal["indexing", "ready", "failed"]


class IndexRequest(BaseModel):
    repo_url: str = Field(min_length=1)


class IndexResponse(BaseModel):
    session_id: str
    status: SessionStatus


class IndexStats(BaseModel):
    code_chunks_indexed: int
    commit_chunks_indexed: int
    files_seen: int


class IndexStatusResponse(BaseModel):
    status: SessionStatus
    
    stats: IndexStats | None = None
    error: str | None = None


class ChatRequest(BaseModel):
    session_id: str
    question: str = Field(min_length=1)
    
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=20)


class ChatResponse(BaseModel):
    answer: str
   
    route: Route
    code_hits: int
    commit_hits: int


class HealthResponse(BaseModel):
    status: str


# --- PR review ------------------------------------------------------------


class ReviewRequest(BaseModel):
    pr_url: str = Field(min_length=1)
    # Which design to run. Defaults to the one the eval recommends, which is
    # NOT the multi-agent one: on the held-out split the multi-agent configs
    # caught no bug that this single call missed, at ~2.7x the tokens. See
    # eval/reviewer/REPORT.md.
    config: str = "B-single-context"
    # When given and already indexed, the session's repo supplies caller,
    # callee and test context. Without it the reviewer sees the diff alone.
    session_id: str | None = None


class ReviewCommentOut(BaseModel):
    file: str
    line: int
    severity: str
    problem: str
    evidence: str = ""
    author: str = ""


class ReviewUsage(BaseModel):
    calls: int = 0
    live_calls: int = 0
    total_tokens: int = 0
    llm_seconds: float = 0.0


class ReviewResponse(BaseModel):
    pull_request: str
    title: str = ""
    config: str
    comments: list[ReviewCommentOut] = Field(default_factory=list)
    units_reviewed: list[str] = Field(default_factory=list)
    units_skipped: list[str] = Field(default_factory=list)
    usage: ReviewUsage
    wall_seconds: float = 0.0
    warnings: list[str] = Field(default_factory=list)
    # True when repo context was actually available, so the UI can say whether
    # the review saw callers and tests or only the diff.
    had_repo_context: bool = False
