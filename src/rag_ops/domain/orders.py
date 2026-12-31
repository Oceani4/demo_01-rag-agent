from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from rag_ops.db.models import Order

L1_REFUND_LIMIT_RUB = 5000
REFUND_WINDOW_DAYS = 14
SEV1_MIN_DOWNTIME_HOURS = 4.0


@dataclass(slots=True)
class RefundEligibility:
    order_code: str
    eligible: bool
    approval_level: str  # L1 | L2 | not_eligible
    reason_code: str
    reason: str
    amount_rub: int
    plan: str
    category: str
    order_status: str
    age_days: int
    incident_code: str | None
    incident_downtime_hours: float | None
    recommended_escalation_team: str | None = None
    recommended_priority: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def order_to_dict(order: Order) -> dict[str, Any]:
    return {
        "order_code": order.order_code,
        "customer_name": order.customer_name,
        "customer_email": order.customer_email,
        "plan": order.plan,
        "category": order.category,
        "amount_rub": order.amount_rub,
        "status": order.status,
        "purchased_at": order.purchased_at.isoformat(),
        "incident_code": order.incident_code,
        "incident_downtime_hours": order.incident_downtime_hours,
    }


def evaluate_refund_eligibility(
    order: Order,
    *,
    now: datetime | None = None,
) -> RefundEligibility:
    """Deterministic business rule engine for NordFlow refunds (never delegated to LLM)."""
    current = now or datetime.now(tz=UTC)
    purchased = order.purchased_at
    if purchased.tzinfo is None:
        purchased = purchased.replace(tzinfo=UTC)
    age_days = max(0, (current - purchased).days)

    base: dict[str, Any] = {
        "order_code": order.order_code,
        "amount_rub": order.amount_rub,
        "plan": order.plan,
        "category": order.category,
        "order_status": order.status,
        "age_days": age_days,
        "incident_code": order.incident_code,
        "incident_downtime_hours": order.incident_downtime_hours,
    }

    if order.status == "refunded":
        return RefundEligibility(
            **base,
            eligible=False,
            approval_level="not_eligible",
            reason_code="already_refunded",
            reason="По заказу уже выполнен возврат ранее.",
        )

    if order.status == "disputed":
        return RefundEligibility(
            **base,
            eligible=False,
            approval_level="not_eligible",
            reason_code="disputed_payment",
            reason=(
                "Заказ находится в статусе спорного платежа (disputed). "
                "Возврат через первую линию запрещён — требуется эскалация в antifraud."
            ),
            recommended_escalation_team="antifraud",
            recommended_priority="high",
        )

    if order.category == "custom_integration":
        return RefundEligibility(
            **base,
            eligible=False,
            approval_level="not_eligible",
            reason_code="non_refundable_service",
            reason=(
                "Услуги кастомной интеграции (custom_integration) являются невозвратными "
                "согласно регламенту возвратов (§4.2)."
            ),
        )

    downtime = float(order.incident_downtime_hours or 0.0)
    if (
        order.incident_code == "SEV-1"
        and downtime > SEV1_MIN_DOWNTIME_HOURS
        and order.plan in {"business", "enterprise"}
    ):
        return RefundEligibility(
            **base,
            eligible=True,
            approval_level="L2",
            reason_code="sev1_sla_exception",
            reason=(
                f"Подтверждён инцидент SEV-1 длительностью {downtime:.1f} ч (> 4 ч) на тарифе "
                f"{order.plan}: доступен полный возврат или компенсация 20% "
                "с подтверждением L2."
            ),
        )

    if age_days > REFUND_WINDOW_DAYS:
        return RefundEligibility(
            **base,
            eligible=False,
            approval_level="not_eligible",
            reason_code="expired_window",
            reason=(
                f"С момента покупки прошло {age_days} дн. (лимит {REFUND_WINDOW_DAYS} дн. "
                "без инцидента SEV-1). Возможна эскалация в billing."
            ),
            recommended_escalation_team="billing",
            recommended_priority="medium",
        )

    if order.amount_rub <= L1_REFUND_LIMIT_RUB:
        return RefundEligibility(
            **base,
            eligible=True,
            approval_level="L1",
            reason_code="standard_l1",
            reason=(
                f"Стандартный возврат в пределах {REFUND_WINDOW_DAYS} дн. "
                f"и суммы ≤ {L1_REFUND_LIMIT_RUB} ₽ (подтверждение оператора L1)."
            ),
        )

    return RefundEligibility(
        **base,
        eligible=True,
        approval_level="L2",
        reason_code="over_l1_limit",
        reason=(
            f"Сумма возврата {order.amount_rub} ₽ превышает лимит L1 "
            f"({L1_REFUND_LIMIT_RUB} ₽), требуется подтверждение руководителя L2."
        ),
    )


async def get_order_by_code(session: AsyncSession, order_code: str) -> Order | None:
    normalized = order_code.strip().upper().lstrip("#")
    result = await session.execute(select(Order).where(Order.order_code == normalized))
    return result.scalar_one_or_none()


async def list_orders(session: AsyncSession) -> list[Order]:
    result = await session.execute(select(Order).order_by(Order.order_code.asc()))
    return list(result.scalars().all())


def _resolve_seed_orders_path() -> Path:
    candidates = [
        Path(__file__).resolve().parents[3] / "data" / "seed_orders.json",
        Path.cwd() / "data" / "seed_orders.json",
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError(
        "seed_orders.json not found in expected locations: " + ", ".join(str(p) for p in candidates)
    )


async def reset_seed_orders(session: AsyncSession, *, commit: bool = True) -> int:
    """Restore synthetic demo orders from data/seed_orders.json (idempotent upsert)."""
    orders_path = _resolve_seed_orders_path()
    raw: list[dict[str, Any]] = json.loads(orders_path.read_text(encoding="utf-8"))
    now = datetime.now(tz=UTC)

    for item in raw:
        purchased_at = now - timedelta(days=int(item["days_ago"]))
        order_code = str(item["order_code"])
        res = await session.execute(select(Order).where(Order.order_code == order_code))
        order = res.scalar_one_or_none()
        if order is None:
            order = Order(
                order_code=order_code,
                customer_name=str(item["customer_name"]),
                customer_email=str(item["customer_email"]),
                plan=str(item["plan"]),
                category=str(item["category"]),
                amount_rub=int(item["amount_rub"]),
                status=str(item["status"]),
                purchased_at=purchased_at,
                incident_code=item["incident_code"],
                incident_downtime_hours=item["incident_downtime_hours"],
            )
            session.add(order)
        else:
            order.customer_name = str(item["customer_name"])
            order.customer_email = str(item["customer_email"])
            order.plan = str(item["plan"])
            order.category = str(item["category"])
            order.amount_rub = int(item["amount_rub"])
            order.status = str(item["status"])
            order.purchased_at = purchased_at
            order.incident_code = item["incident_code"]
            order.incident_downtime_hours = item["incident_downtime_hours"]

    if commit:
        await session.commit()
    return len(raw)
