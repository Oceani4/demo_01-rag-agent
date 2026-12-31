from __future__ import annotations

import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from rag_ops.agent.orchestrator import AgentOrchestrator, BudgetExceededError
from rag_ops.api.schemas import ChatRequest, ChatResponse
from rag_ops.config import get_settings
from rag_ops.db.session import get_db_session
from rag_ops.providers.factory import (
    BYOKOverride,
    create_embedding_provider,
    create_llm_provider,
)
from rag_ops.retrieval.service import RetrievalService

router = APIRouter(prefix="/api/v1", tags=["chat"])


def _build_byok(
    api_key: str | None,
    base_url: str | None,
    model: str | None,
) -> BYOKOverride | None:
    if not api_key or not api_key.strip():
        return None
    return BYOKOverride(
        api_key=api_key.strip(),
        base_url=base_url.strip() if base_url and base_url.strip() else None,
        model=model.strip() if model and model.strip() else None,
    )


def _build_orchestrator(byok: BYOKOverride | None) -> AgentOrchestrator:
    settings = get_settings()
    try:
        llm = create_llm_provider(settings, byok=byok)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    embedder = create_embedding_provider(settings)
    retrieval = RetrievalService(embedder)
    return AgentOrchestrator(settings=settings, llm=llm, retrieval=retrieval)


@router.post("/chat", response_model=ChatResponse)
async def chat(
    body: ChatRequest,
    session: AsyncSession = Depends(get_db_session),
    x_llm_api_key: str | None = Header(default=None),
    x_llm_base_url: str | None = Header(default=None),
    x_llm_model: str | None = Header(default=None),
) -> ChatResponse:
    byok = _build_byok(x_llm_api_key, x_llm_base_url, x_llm_model)
    orchestrator = _build_orchestrator(byok)
    try:
        result = await orchestrator.run(
            session,
            user_query=body.message,
            session_id=body.session_id,
        )
    except BudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    return ChatResponse(
        run_id=str(result.run_id),
        session_id=result.session_id,
        status=result.status,
        answer=result.answer,
        citations=result.citations,
        pending_actions=result.pending_actions,
        trace=result.trace,
        usage=result.usage,
        mode=result.mode,
        model=result.model,
    )


@router.post("/chat/stream")
async def chat_stream(
    body: ChatRequest,
    session: AsyncSession = Depends(get_db_session),
    x_llm_api_key: str | None = Header(default=None),
    x_llm_base_url: str | None = Header(default=None),
    x_llm_model: str | None = Header(default=None),
) -> StreamingResponse:
    byok = _build_byok(x_llm_api_key, x_llm_base_url, x_llm_model)
    orchestrator = _build_orchestrator(byok)

    async def event_gen() -> AsyncIterator[str]:
        try:
            async for ev in orchestrator.stream_run(
                session,
                user_query=body.message,
                session_id=body.session_id,
            ):
                payload = json.dumps(ev.data, ensure_ascii=False)
                yield f"event: {ev.event}\ndata: {payload}\n\n"
        except BudgetExceededError as exc:
            payload = json.dumps({"error": str(exc)}, ensure_ascii=False)
            yield f"event: error\ndata: {payload}\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
