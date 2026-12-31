from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

ToolKind = Literal["READ", "WRITE_HITL"]


class SearchKBArgs(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    category: str | None = Field(default=None, max_length=100)
    top_k: int = Field(default=5, ge=1, le=10)


class GetOrderArgs(BaseModel):
    order_code: str = Field(min_length=3, max_length=64)


class CheckRefundArgs(BaseModel):
    order_code: str = Field(min_length=3, max_length=64)


class ProposeRefundArgs(BaseModel):
    order_code: str = Field(min_length=3, max_length=64)
    amount_rub: int = Field(gt=0)
    reason: str = Field(min_length=3, max_length=1000)
    citation_ids: list[str] = Field(default_factory=list)


class ProposeEscalationArgs(BaseModel):
    target_team: Literal["l2_support", "billing", "legal", "antifraud"]
    priority: Literal["low", "medium", "high", "critical"] = "medium"
    summary: str = Field(min_length=3, max_length=1000)
    order_code: str | None = Field(default=None, max_length=64)
    citation_ids: list[str] = Field(default_factory=list)


class DraftReplyArgs(BaseModel):
    message: str = Field(min_length=3, max_length=2000)
    order_code: str | None = Field(default=None, max_length=64)
    citation_ids: list[str] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    kind: ToolKind
    args_model: type[BaseModel]

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.args_model.model_json_schema(),
            },
        }


TOOL_REGISTRY: dict[str, ToolSpec] = {
    "search_knowledge_base": ToolSpec(
        name="search_knowledge_base",
        description=(
            "Гибридный поиск (векторный + русский полнотекстовый + точные коды) по "
            "базе знаний NordFlow. Возвращает фрагменты с citation_id (C1..C5)."
        ),
        kind="READ",
        args_model=SearchKBArgs,
    ),
    "get_order": ToolSpec(
        name="get_order",
        description="Получить данные заказа клиента из базы данных по коду (например, ORD-1042).",
        kind="READ",
        args_model=GetOrderArgs,
    ),
    "check_refund_eligibility": ToolSpec(
        name="check_refund_eligibility",
        description=(
            "Детерминированный расчёт права на возврат и требуемого уровня подтверждения "
            "(L1 / L2 / not_eligible) по регламенту NordFlow."
        ),
        kind="READ",
        args_model=CheckRefundArgs,
    ),
    "propose_refund": ToolSpec(
        name="propose_refund",
        description=(
            "Создать заявку на возврат в очереди Human-in-the-Loop. "
            "НЕ выполняет возврат до подтверждения оператором."
        ),
        kind="WRITE_HITL",
        args_model=ProposeRefundArgs,
    ),
    "propose_escalation": ToolSpec(
        name="propose_escalation",
        description=(
            "Создать заявку на эскалацию тикета в команду l2_support / billing / "
            "legal / antifraud в очереди Human-in-the-Loop."
        ),
        kind="WRITE_HITL",
        args_model=ProposeEscalationArgs,
    ),
    "draft_customer_reply": ToolSpec(
        name="draft_customer_reply",
        description=(
            "Сохранить черновик ответа клиенту в очереди Human-in-the-Loop "
            "для проверки и подтверждения оператором."
        ),
        kind="WRITE_HITL",
        args_model=DraftReplyArgs,
    ),
}


def get_openai_tool_schemas() -> list[dict[str, Any]]:
    return [spec.to_openai_tool() for spec in TOOL_REGISTRY.values()]
