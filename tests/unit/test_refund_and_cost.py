from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from rag_ops.db.models import Order
from rag_ops.domain.orders import evaluate_refund_eligibility
from rag_ops.providers.cost_table import estimate_cost_usd


def _make_order(
    *,
    code: str,
    plan: str = "business",
    category: str = "subscription",
    amount_rub: int = 18900,
    status: str = "paid",
    days_ago: int = 5,
    incident_code: str | None = None,
    downtime: float | None = None,
) -> Order:
    return Order(
        order_code=code,
        customer_name="Test Co",
        customer_email="test@example.com",
        plan=plan,
        category=category,
        amount_rub=amount_rub,
        status=status,
        purchased_at=datetime.now(tz=UTC) - timedelta(days=days_ago),
        incident_code=incident_code,
        incident_downtime_hours=downtime,
    )


def test_refund_eligibility_matrix_matches_policy() -> None:
    now = datetime.now(tz=UTC)

    e1041 = evaluate_refund_eligibility(
        _make_order(code="ORD-1041", plan="starter", amount_rub=3500, days_ago=5),
        now=now,
    )
    assert e1041.eligible is True
    assert e1041.approval_level == "L1"
    assert e1041.reason_code == "standard_l1"

    e1042 = evaluate_refund_eligibility(
        _make_order(
            code="ORD-1042",
            plan="business",
            amount_rub=18900,
            days_ago=10,
            incident_code="SEV-1",
            downtime=5.0,
        ),
        now=now,
    )
    assert e1042.eligible is True
    assert e1042.approval_level == "L2"
    assert e1042.reason_code == "sev1_sla_exception"

    e1043 = evaluate_refund_eligibility(
        _make_order(code="ORD-1043", plan="business", amount_rub=12000, days_ago=45),
        now=now,
    )
    assert e1043.eligible is False
    assert e1043.reason_code == "expired_window"
    assert e1043.recommended_escalation_team == "billing"

    e1044 = evaluate_refund_eligibility(
        _make_order(
            code="ORD-1044",
            plan="business",
            category="custom_integration",
            amount_rub=35000,
            days_ago=3,
        ),
        now=now,
    )
    assert e1044.eligible is False
    assert e1044.reason_code == "non_refundable_service"

    e1045 = evaluate_refund_eligibility(
        _make_order(code="ORD-1045", plan="enterprise", amount_rub=59000, days_ago=7),
        now=now,
    )
    assert e1045.eligible is True
    assert e1045.approval_level == "L2"
    assert e1045.reason_code == "over_l1_limit"

    e1099 = evaluate_refund_eligibility(
        _make_order(
            code="ORD-1099",
            plan="enterprise",
            amount_rub=90000,
            status="disputed",
            days_ago=20,
        ),
        now=now,
    )
    assert e1099.eligible is False
    assert e1099.reason_code == "disputed_payment"
    assert e1099.recommended_escalation_team == "antifraud"


def test_estimate_cost_usd() -> None:
    assert estimate_cost_usd("mock-copilot-v1", 1000, 500, mode="mock") == Decimal("0.000000")
    assert estimate_cost_usd("qwen2.5:7b-instruct", 1000, 500, mode="ollama") == Decimal("0.000000")
    cost = estimate_cost_usd("google/gemini-2.5-flash", 1000, 1000, mode="openrouter")
    assert cost == Decimal("0.000750")
