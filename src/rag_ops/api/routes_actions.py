from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from rag_ops.api.schemas import ActionDecisionRequest
from rag_ops.db.session import get_db_session
from rag_ops.domain.hitl import (
    ActionConflictError,
    ActionNotFoundError,
    action_to_dict,
    approve_action,
    list_audit_logs,
    list_pending_actions,
    reject_action,
)

router = APIRouter(prefix="/api/v1/actions", tags=["hitl"])


@router.get("")
async def get_actions(
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    actions = await list_pending_actions(session, status_filter=status_filter, limit=limit)
    return {"actions": [action_to_dict(a) for a in actions]}


@router.post("/{action_id}/approve")
async def approve(
    action_id: uuid.UUID,
    body: ActionDecisionRequest | None = None,
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    req = body or ActionDecisionRequest()
    try:
        action, newly_executed = await approve_action(
            session,
            action_id,
            operator=req.operator,
            comment=req.comment,
        )
    except ActionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ActionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return {**action_to_dict(action), "newly_executed": newly_executed}


@router.post("/{action_id}/reject")
async def reject(
    action_id: uuid.UUID,
    body: ActionDecisionRequest | None = None,
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    req = body or ActionDecisionRequest()
    try:
        action = await reject_action(
            session,
            action_id,
            operator=req.operator,
            comment=req.comment,
        )
    except ActionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ActionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return action_to_dict(action)


@router.get("/audit/logs")
async def get_audit_logs(
    limit: int = Query(default=40, ge=1, le=200),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    logs = await list_audit_logs(session, limit=limit)
    return {
        "logs": [
            {
                "id": str(entry.id),
                "entity_type": entry.entity_type,
                "entity_id": entry.entity_id,
                "event_type": entry.event_type,
                "actor": entry.actor,
                "details": entry.details,
                "created_at": entry.created_at.isoformat() if entry.created_at else None,
            }
            for entry in logs
        ]
    }
