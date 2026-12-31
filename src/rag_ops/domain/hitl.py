from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from rag_ops.db.models import AuditLog, Order, PendingAction, Ticket


class ActionNotFoundError(LookupError):
    pass


class ActionConflictError(RuntimeError):
    pass


def compute_idempotency_key(
    *,
    session_id: str,
    action_type: str,
    payload: dict[str, Any],
) -> str:
    canonical = json.dumps(
        {"session_id": session_id, "action_type": action_type, "payload": payload},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def action_to_dict(action: PendingAction) -> dict[str, Any]:
    return {
        "id": str(action.id),
        "run_id": str(action.run_id),
        "action_type": action.action_type,
        "approval_level": action.approval_level,
        "idempotency_key": action.idempotency_key,
        "status": action.status,
        "payload": action.payload,
        "rationale": action.rationale,
        "citations": action.citations,
        "reviewed_by": action.reviewed_by,
        "review_comment": action.review_comment,
        "execution_result": action.execution_result,
        "created_at": action.created_at.isoformat() if action.created_at else None,
        "reviewed_at": action.reviewed_at.isoformat() if action.reviewed_at else None,
        "executed_at": action.executed_at.isoformat() if action.executed_at else None,
    }


async def log_audit_event(
    session: AsyncSession,
    *,
    entity_type: str,
    entity_id: str,
    event_type: str,
    actor: str,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    entry = AuditLog(
        entity_type=entity_type,
        entity_id=entity_id,
        event_type=event_type,
        actor=actor,
        details=details or {},
    )
    session.add(entry)
    return entry


async def create_pending_action(
    session: AsyncSession,
    *,
    run_id: uuid.UUID,
    session_id: str,
    action_type: str,
    approval_level: str,
    payload: dict[str, Any],
    rationale: str,
    citations: list[dict[str, Any]],
) -> tuple[PendingAction, bool]:
    """Create a HITL PendingAction idempotently. Returns (action, created_new)."""
    key = compute_idempotency_key(
        session_id=session_id,
        action_type=action_type,
        payload=payload,
    )
    existing_res = await session.execute(
        select(PendingAction).where(PendingAction.idempotency_key == key)
    )
    existing = existing_res.scalar_one_or_none()
    if existing is not None:
        return existing, False

    action = PendingAction(
        run_id=run_id,
        action_type=action_type,
        approval_level=approval_level,
        idempotency_key=key,
        status="pending",
        payload=payload,
        rationale=rationale,
        citations=citations,
    )
    session.add(action)
    await session.flush()

    await log_audit_event(
        session,
        entity_type="pending_action",
        entity_id=str(action.id),
        event_type="hitl_created",
        actor="agent",
        details={
            "action_type": action_type,
            "approval_level": approval_level,
            "run_id": str(run_id),
        },
    )
    await session.commit()
    await session.refresh(action)
    return action, True


async def approve_action(
    session: AsyncSession,
    action_id: uuid.UUID,
    *,
    operator: str = "operator",
    comment: str | None = None,
) -> tuple[PendingAction, bool]:
    """Atomically approve and execute a PendingAction. Returns (action, newly_executed)."""
    res = await session.execute(
        select(PendingAction).where(PendingAction.id == action_id).with_for_update()
    )
    action = res.scalar_one_or_none()
    if action is None:
        raise ActionNotFoundError(f"PendingAction {action_id} not found")

    if action.status == "executed":
        return action, False
    if action.status == "rejected":
        raise ActionConflictError("Cannot approve a rejected action.")

    now = datetime.now(tz=UTC)
    exec_result: dict[str, Any]

    if action.action_type == "refund":
        order_code = str(action.payload["order_code"]).upper()
        amount_rub = int(action.payload["amount_rub"])
        order_res = await session.execute(
            select(Order).where(Order.order_code == order_code).with_for_update()
        )
        order = order_res.scalar_one_or_none()
        if order is None:
            raise ActionConflictError(f"Order {order_code} no longer exists.")
        if order.status == "refunded":
            raise ActionConflictError(f"Order {order_code} is already refunded.")
        if order.status == "disputed":
            raise ActionConflictError(
                f"Order {order_code} is disputed and cannot be refunded directly."
            )
        if amount_rub > order.amount_rub:
            raise ActionConflictError(
                f"Requested refund {amount_rub} exceeds order amount {order.amount_rub}."
            )
        order.status = "refunded"
        exec_result = {
            "order_code": order_code,
            "refunded_amount_rub": amount_rub,
            "order_status": "refunded",
        }
    elif action.action_type == "escalation":
        ticket_code = f"TCK-{uuid.uuid4().hex[:6].upper()}"
        ticket = Ticket(
            ticket_code=ticket_code,
            order_code=action.payload.get("order_code"),
            target_team=str(action.payload["target_team"]),
            priority=str(action.payload.get("priority", "medium")),
            summary=str(action.payload["summary"]),
            status="open",
            created_from_action_id=action.id,
        )
        session.add(ticket)
        exec_result = {
            "ticket_code": ticket_code,
            "target_team": ticket.target_team,
            "priority": ticket.priority,
            "ticket_status": "open",
        }
    elif action.action_type == "customer_reply":
        exec_result = {
            "dispatched": True,
            "order_code": action.payload.get("order_code"),
            "channel": "support_draft_queue",
        }
    else:
        raise ActionConflictError(f"Unsupported action_type: {action.action_type}")

    action.status = "executed"
    action.reviewed_by = operator
    action.review_comment = comment
    action.reviewed_at = now
    action.executed_at = now
    action.execution_result = exec_result

    await log_audit_event(
        session,
        entity_type="pending_action",
        entity_id=str(action.id),
        event_type="hitl_executed",
        actor=operator,
        details={
            "action_type": action.action_type,
            "approval_level": action.approval_level,
            "execution_result": exec_result,
            "comment": comment,
        },
    )
    await session.commit()
    await session.refresh(action)
    return action, True


async def reject_action(
    session: AsyncSession,
    action_id: uuid.UUID,
    *,
    operator: str = "operator",
    comment: str | None = None,
) -> PendingAction:
    res = await session.execute(
        select(PendingAction).where(PendingAction.id == action_id).with_for_update()
    )
    action = res.scalar_one_or_none()
    if action is None:
        raise ActionNotFoundError(f"PendingAction {action_id} not found")
    if action.status == "executed":
        raise ActionConflictError("Cannot reject an already executed action.")
    if action.status == "rejected":
        return action

    now = datetime.now(tz=UTC)
    action.status = "rejected"
    action.reviewed_by = operator
    action.review_comment = comment
    action.reviewed_at = now

    await log_audit_event(
        session,
        entity_type="pending_action",
        entity_id=str(action.id),
        event_type="hitl_rejected",
        actor=operator,
        details={"action_type": action.action_type, "comment": comment},
    )
    await session.commit()
    await session.refresh(action)
    return action


async def list_pending_actions(
    session: AsyncSession,
    *,
    status_filter: str | None = None,
    limit: int = 50,
) -> list[PendingAction]:
    stmt = select(PendingAction).order_by(PendingAction.created_at.desc()).limit(limit)
    if status_filter:
        stmt = stmt.where(PendingAction.status == status_filter)
    res = await session.execute(stmt)
    return list(res.scalars().all())


async def list_audit_logs(session: AsyncSession, *, limit: int = 40) -> list[AuditLog]:
    res = await session.execute(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit))
    return list(res.scalars().all())
