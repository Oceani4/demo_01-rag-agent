from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    database: Literal["ok", "error"]
    pgvector_version: str | None = None
    llm_mode: str
    llm_model: str
    embedding_mode: str
    embedding_model: str
    indexed_documents: int = 0
    warnings: list[str] = Field(default_factory=list)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=128)


class ChatResponse(BaseModel):
    run_id: str
    session_id: str
    status: str
    answer: str
    citations: list[dict[str, Any]]
    pending_actions: list[dict[str, Any]]
    trace: list[dict[str, Any]]
    usage: dict[str, Any]
    mode: str
    model: str


class ActionDecisionRequest(BaseModel):
    operator: str = Field(default="operator", min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=1000)
