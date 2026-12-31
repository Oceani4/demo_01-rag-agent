from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from rag_ops.config import get_settings
from rag_ops.db.models import AgentRun, AuditLog, Document, PendingAction, Ticket
from rag_ops.db.session import get_db_session
from rag_ops.domain.orders import list_orders, order_to_dict, reset_seed_orders

router = APIRouter(prefix="/api/v1", tags=["ops"])


@router.get("/orders")
async def get_orders(session: AsyncSession = Depends(get_db_session)) -> dict[str, Any]:
    orders = await list_orders(session)
    return {"orders": [order_to_dict(o) for o in orders]}


@router.get("/tickets")
async def get_tickets(session: AsyncSession = Depends(get_db_session)) -> dict[str, Any]:
    res = await session.execute(select(Ticket).order_by(Ticket.created_at.desc()).limit(50))
    return {
        "tickets": [
            {
                "id": str(t.id),
                "ticket_code": t.ticket_code,
                "order_code": t.order_code,
                "target_team": t.target_team,
                "priority": t.priority,
                "summary": t.summary,
                "status": t.status,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in res.scalars().all()
        ]
    }


@router.get("/runs")
async def get_runs(
    limit: int = Query(default=25, ge=1, le=100),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    res = await session.execute(select(AgentRun).order_by(AgentRun.created_at.desc()).limit(limit))
    return {
        "runs": [
            {
                "id": str(r.id),
                "session_id": r.session_id,
                "user_query": r.user_query,
                "llm_mode": r.llm_mode,
                "model": r.model,
                "status": r.status,
                "steps_count": r.steps_count,
                "total_tokens": r.total_tokens,
                "estimated_cost_usd": float(r.estimated_cost_usd),
                "latency_ms": r.latency_ms,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in res.scalars().all()
        ]
    }


@router.get("/runs/{run_id}")
async def get_run(
    run_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    res = await session.execute(select(AgentRun).where(AgentRun.id == run_id))
    r = res.scalar_one_or_none()
    if r is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found.")
    return {
        "id": str(r.id),
        "session_id": r.session_id,
        "user_query": r.user_query,
        "llm_mode": r.llm_mode,
        "model": r.model,
        "status": r.status,
        "steps_count": r.steps_count,
        "prompt_tokens": r.prompt_tokens,
        "completion_tokens": r.completion_tokens,
        "total_tokens": r.total_tokens,
        "estimated_cost_usd": float(r.estimated_cost_usd),
        "latency_ms": r.latency_ms,
        "final_answer": r.final_answer,
        "citations": r.citations,
        "trace": r.trace,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


@router.get("/metrics/summary")
async def metrics_summary(session: AsyncSession = Depends(get_db_session)) -> dict[str, Any]:
    settings = get_settings()
    start_of_day = datetime.now(tz=UTC).replace(hour=0, minute=0, second=0, microsecond=0)

    totals_res = await session.execute(
        select(
            func.count(AgentRun.id),
            func.coalesce(func.sum(AgentRun.total_tokens), 0),
            func.coalesce(func.sum(AgentRun.estimated_cost_usd), 0),
            func.coalesce(func.avg(AgentRun.latency_ms), 0),
        )
    )
    total_runs, total_tokens, total_cost, avg_latency = totals_res.one()

    today_res = await session.execute(
        select(func.coalesce(func.sum(AgentRun.estimated_cost_usd), 0)).where(
            AgentRun.created_at >= start_of_day
        )
    )
    today_cost = today_res.scalar_one()

    hitl_res = await session.execute(
        select(PendingAction.status, func.count(PendingAction.id)).group_by(PendingAction.status)
    )
    hitl_counts = {str(st): int(cnt) for st, cnt in hitl_res.all()}

    return {
        "total_runs": int(total_runs or 0),
        "total_tokens": int(total_tokens or 0),
        "total_cost_usd": float(total_cost or 0),
        "today_cost_usd": float(today_cost or 0),
        "daily_budget_usd": settings.daily_cost_budget_usd,
        "avg_latency_ms": round(float(avg_latency or 0)),
        "hitl_counts": {
            "pending": hitl_counts.get("pending", 0),
            "executed": hitl_counts.get("executed", 0),
            "rejected": hitl_counts.get("rejected", 0),
        },
        "llm_mode": settings.llm_mode,
        "llm_model": settings.active_llm_model,
        "embedding_mode": settings.embedding_mode,
    }


@router.post("/demo/reset")
async def reset_demo(session: AsyncSession = Depends(get_db_session)) -> dict[str, Any]:
    if not get_settings().allow_demo_reset:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Demo reset is disabled.",
        )

    await session.execute(delete(Ticket))
    await session.execute(delete(PendingAction))
    await session.execute(delete(AuditLog))
    await session.execute(delete(AgentRun))
    orders_reset = await reset_seed_orders(session, commit=False)
    await session.commit()

    docs_res = await session.execute(select(func.count(Document.id)))
    documents_preserved = int(docs_res.scalar_one() or 0)

    return {
        "status": "ok",
        "orders_reset": orders_reset,
        "documents_preserved": documents_preserved,
    }
