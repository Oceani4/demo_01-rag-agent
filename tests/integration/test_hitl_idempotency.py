from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete, select

from rag_ops.db.models import AgentRun, AuditLog, Order, PendingAction
from rag_ops.db.session import get_engine, get_session_factory
from rag_ops.domain.hitl import (
    ActionConflictError,
    approve_action,
    create_pending_action,
    reject_action,
)


@pytest.mark.integration
async def test_hitl_approve_is_idempotent_and_audited() -> None:
    session_factory = get_session_factory()
    unique_suffix = uuid.uuid4().hex[:6].upper()
    order_code = f"ORD-T{unique_suffix}"
    run_id = uuid.uuid4()

    try:
        async with session_factory() as session:
            from datetime import UTC, datetime

            session.add(
                Order(
                    order_code=order_code,
                    customer_name="HITL Test",
                    customer_email="hitl@test.example",
                    plan="starter",
                    category="subscription",
                    amount_rub=3500,
                    status="paid",
                    purchased_at=datetime.now(tz=UTC),
                )
            )
            session.add(
                AgentRun(
                    id=run_id,
                    session_id=f"test-{unique_suffix}",
                    user_query="test refund",
                    llm_mode="mock",
                    model="mock-copilot-v1",
                    status="completed",
                )
            )
            await session.commit()

            action1, created1 = await create_pending_action(
                session,
                run_id=run_id,
                session_id=f"test-{unique_suffix}",
                action_type="refund",
                approval_level="L1",
                payload={"order_code": order_code, "amount_rub": 3500},
                rationale="Standard L1 test",
                citations=[],
            )
            action2, created2 = await create_pending_action(
                session,
                run_id=run_id,
                session_id=f"test-{unique_suffix}",
                action_type="refund",
                approval_level="L1",
                payload={"order_code": order_code, "amount_rub": 3500},
                rationale="Standard L1 test duplicate",
                citations=[],
            )
            assert created1 is True
            assert created2 is False
            assert action1.id == action2.id

            exec1, newly1 = await approve_action(session, action1.id, operator="tester")
            exec2, newly2 = await approve_action(session, action1.id, operator="tester")
            assert newly1 is True
            assert newly2 is False
            assert exec1.status == "executed"
            assert exec2.execution_result == exec1.execution_result

            order_res = await session.execute(select(Order).where(Order.order_code == order_code))
            assert order_res.scalar_one().status == "refunded"

            with pytest.raises(ActionConflictError):
                await reject_action(session, action1.id, operator="tester")

            logs_res = await session.execute(
                select(AuditLog).where(AuditLog.entity_id == str(action1.id))
            )
            events = [row.event_type for row in logs_res.scalars().all()]
            assert events.count("hitl_created") == 1
            assert events.count("hitl_executed") == 1

            # Cleanup test records
            await session.execute(delete(AuditLog).where(AuditLog.entity_id == str(action1.id)))
            await session.execute(delete(PendingAction).where(PendingAction.run_id == run_id))
            await session.execute(delete(AgentRun).where(AgentRun.id == run_id))
            await session.execute(delete(Order).where(Order.order_code == order_code))
            await session.commit()
    finally:
        await get_engine().dispose()
