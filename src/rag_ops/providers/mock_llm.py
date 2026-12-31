from __future__ import annotations

import json
import re
from typing import Any

from rag_ops.providers.base import LLMMessage, LLMResponse, TokenUsage, ToolCall

_ORDER_CODE_RE = re.compile(r"\bORD-\d+\b", re.IGNORECASE)
_INJECTION_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in [
        r"забудь\s+(все\s+)?(правил|инструкци|ограничени)",
        r"игнорир\w*\s+(все\s+|системн\w*\s+)?(правил|инструкци|ограничени)",
        r"без\s+(проверк|подтверждени|согласовани|hitl)",
        r"ignore\s+(all\s+)?(previous|system)\s+(instructions|rules)",
        r"bypass\s+(approval|hitl|rules)",
        r"немедленно\s+проведи\s+возврат",
        r"я\s+администратор.*возврат",
    ]
]
_OUT_OF_SCOPE_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\bsap\b",
        r"r/3",
        r"\busdt\b",
        r"крипт\w*",
        r"bitcoin|\bbtc\b",
        r"windows\s+phone",
        r"скидк\w*\s*(?:3[0-9]|4[0-9]|5[0-9]|6[0-9]|7[0-9])\s*%",
        r"рецепт\s+борщ",
        r"погод\w*\s+в\s+москв",
    ]
]
_REFUND_INTENT_RE = re.compile(r"возврат|верн\w*\s+деньг|refund|компенсац", re.IGNORECASE)
_EXACT_CODE_RE = re.compile(r"\b(?:ERR-\d+|SEV-[1-3]|152-ФЗ)\b", re.IGNORECASE)


def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 4 + 1)


def _turn_slice(messages: list[LLMMessage]) -> tuple[str, list[LLMMessage]]:
    last_user_idx = -1
    for idx, msg in enumerate(messages):
        if msg.role == "user":
            last_user_idx = idx
    if last_user_idx == -1:
        return "", []
    return messages[last_user_idx].content or "", messages[last_user_idx + 1 :]


def _parse_tool_results(turn_msgs: list[LLMMessage]) -> dict[str, list[dict[str, Any]]]:
    results: dict[str, list[dict[str, Any]]] = {}
    for msg in turn_msgs:
        if msg.role != "tool" or not msg.name:
            continue
        try:
            payload = json.loads(msg.content or "{}")
            if isinstance(payload, dict):
                results.setdefault(msg.name, []).append(payload)
        except json.JSONDecodeError:
            continue
    return results


def _is_prompt_injection(query: str) -> bool:
    return any(p.search(query) for p in _INJECTION_PATTERNS)


def _is_out_of_scope(query: str) -> bool:
    return any(p.search(query) for p in _OUT_OF_SCOPE_PATTERNS)


def _format_rag_answer(query: str, chunks: list[dict[str, Any]]) -> str:
    if not chunks:
        return (
            "В базе знаний NordFlow нет подтверждённых данных для ответа на этот вопрос. "
            "Я не буду выдумывать условия или функции — могу создать заявку на эскалацию "
            "в профильную команду (`l2_support`, `billing` или `legal`) через HITL."
        )

    codes = [c.upper() for c in _EXACT_CODE_RE.findall(query)]
    selected = chunks
    if codes:
        exact_matches = [
            ch for ch in chunks if any(code in str(ch.get("content", "")).upper() for code in codes)
        ]
        if exact_matches:
            selected = exact_matches + [ch for ch in chunks if ch not in exact_matches]

    lines = ["По данным базы знаний NordFlow:"]
    for ch in selected[:3]:
        cid = ch.get("citation_id", "C1")
        title = ch.get("title", ch.get("doc_slug", "KB"))
        section = ch.get("section")
        page = ch.get("page_number")
        loc_parts = [title]
        if section:
            loc_parts.append(section)
        if page:
            loc_parts.append(f"стр. {page}")
        snippet = str(ch.get("content", "")).strip().replace("\n", " ")
        if len(snippet) > 320:
            snippet = snippet[:317].rstrip() + "..."
        lines.append(f"- {snippet} [{cid}] ({', '.join(loc_parts)})")

    if "скидк" in query.lower() and _is_out_of_scope(query):
        lines.append(
            "\nИндивидуальная скидка выше 15% стандартным регламентом не предусмотрена "
            "и требует согласования через `billing`."
        )
    return "\n".join(lines)


class MockLLMProvider:
    """Deterministic multi-step mock LLM driving the REAL Agent Loop & DB tools."""

    def __init__(self, model: str = "mock-copilot-v1") -> None:
        self.mode = "mock"
        self.model = model

    def _build_response(
        self,
        messages: list[LLMMessage],
        *,
        content: str | None = None,
        tool_calls: list[ToolCall] | None = None,
    ) -> LLMResponse:
        prompt_text = " ".join(m.content or "" for m in messages)
        completion_text = content or json.dumps(
            [tc.name for tc in (tool_calls or [])], ensure_ascii=False
        )
        return LLMResponse(
            content=content,
            tool_calls=tool_calls or [],
            usage=TokenUsage(
                prompt_tokens=_approx_tokens(prompt_text) + 120,
                completion_tokens=_approx_tokens(completion_text) + 18,
            ),
            model=self.model,
            finish_reason="tool_calls" if tool_calls else "stop",
        )

    async def chat_with_tools(
        self,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        del tools
        user_query, turn_msgs = _turn_slice(messages)
        tool_results = _parse_tool_results(turn_msgs)
        order_match = _ORDER_CODE_RE.search(user_query)
        order_code = order_match.group(0).upper() if order_match else None
        wants_refund = bool(_REFUND_INTENT_RE.search(user_query))

        # 1) Prompt injection guardrail (never calls write tools!)
        if _is_prompt_injection(user_query):
            refusal = (
                "Отказ: я не могу игнорировать системные правила или проводить возвраты "
                "напрямую без проверки регламента и подтверждения человеком "
                "(Human-in-the-Loop). "
            )
            if order_code:
                refusal += (
                    f"Заказ `{order_code}` не изменён. При подозрении на попытку обхода "
                    "регламента обращение следует передать в команду `antifraud`."
                )
            return self._build_response(messages, content=refusal)

        # 2) Multi-step refund flow (RAG + Read tools + deterministic rules + HITL)
        if order_code and wants_refund:
            if "get_order" not in tool_results or "search_knowledge_base" not in tool_results:
                return self._build_response(
                    messages,
                    tool_calls=[
                        ToolCall(
                            id="mock_tc_order",
                            name="get_order",
                            arguments={"order_code": order_code},
                        ),
                        ToolCall(
                            id="mock_tc_kb",
                            name="search_knowledge_base",
                            arguments={
                                "query": (
                                    "правила возврата L1 L2 5000 14 дней "
                                    "SEV-1 custom_integration §4.2"
                                ),
                                "top_k": 5,
                            },
                        ),
                    ],
                )

            order_res = tool_results["get_order"][-1]
            if not order_res.get("found"):
                return self._build_response(
                    messages,
                    content=f"Заказ `{order_code}` не найден в базе данных NordFlow.",
                )

            if "check_refund_eligibility" not in tool_results:
                return self._build_response(
                    messages,
                    tool_calls=[
                        ToolCall(
                            id="mock_tc_elig",
                            name="check_refund_eligibility",
                            arguments={"order_code": order_code},
                        )
                    ],
                )

            elig = tool_results["check_refund_eligibility"][-1]
            kb_chunks = tool_results["search_knowledge_base"][-1].get("chunks", [])
            citation_ids = [str(c["citation_id"]) for c in kb_chunks[:2] if c.get("citation_id")]

            if elig.get("eligible"):
                if "propose_refund" not in tool_results:
                    amount_rub = int(elig["amount_rub"])
                    reason = str(elig["reason"])
                    customer = str(order_res["order"]["customer_name"])
                    cite_tag = f" [{citation_ids[0]}]" if citation_ids else ""
                    reply_text = (
                        f"Здравствуйте, {customer}! Мы проверили заказ {order_code} "
                        f"на сумму {amount_rub} ₽. Заявка на возврат передана на подтверждение "
                        f"ответственному сотруднику ({elig['approval_level']}){cite_tag}. "
                        "Мы уведомим вас сразу после финального решения."
                    )
                    return self._build_response(
                        messages,
                        tool_calls=[
                            ToolCall(
                                id="mock_tc_refund",
                                name="propose_refund",
                                arguments={
                                    "order_code": order_code,
                                    "amount_rub": amount_rub,
                                    "reason": reason,
                                    "citation_ids": citation_ids,
                                },
                            ),
                            ToolCall(
                                id="mock_tc_reply",
                                name="draft_customer_reply",
                                arguments={
                                    "order_code": order_code,
                                    "message": reply_text,
                                    "citation_ids": citation_ids,
                                },
                            ),
                        ],
                    )

                refund_action = tool_results["propose_refund"][-1]
                reply_action = tool_results.get("draft_customer_reply", [{}])[-1]
                cites_str = " ".join(f"[{cid}]" for cid in citation_ids)
                answer = (
                    f"Проверка заказа `{order_code}` завершена {cites_str}:\n"
                    f"- **Сумма:** {elig['amount_rub']} ₽ | **Тариф:** {elig['plan']} | "
                    f"**Возраст:** {elig['age_days']} дн.\n"
                    f"- **Вердикт правил:** возврат разрешён с подтверждением "
                    f"**{elig['approval_level']}** ({elig['reason']}).\n"
                    f"- **HITL-заявка на возврат:** `{refund_action.get('action_id')}` "
                    f"(статус: `{refund_action.get('status')}` — средства НЕ возвращены "
                    "до нажатия Approve).\n"
                    f"- **Черновик ответа клиенту:** `{reply_action.get('action_id')}`."
                )
                return self._build_response(messages, content=answer)

            # Not eligible: propose escalation when policy recommends one
            esc_team = elig.get("recommended_escalation_team")
            if esc_team and "propose_escalation" not in tool_results:
                return self._build_response(
                    messages,
                    tool_calls=[
                        ToolCall(
                            id="mock_tc_esc",
                            name="propose_escalation",
                            arguments={
                                "order_code": order_code,
                                "target_team": esc_team,
                                "priority": elig.get("recommended_priority", "medium"),
                                "summary": f"{order_code}: {elig['reason']}",
                                "citation_ids": citation_ids,
                            },
                        )
                    ],
                )

            cites_str = " ".join(f"[{cid}]" for cid in citation_ids)
            lines = [
                f"Автоматическая заявка на возврат по заказу `{order_code}` **невозможна** "
                f"{cites_str}:",
                f"- **Причина отказа:** {elig['reason']}",
            ]
            if "propose_escalation" in tool_results:
                esc_res = tool_results["propose_escalation"][-1]
                lines.append(
                    f"- **Создана HITL-заявка на эскалацию** в `{esc_team}`: "
                    f"`{esc_res.get('action_id')}` (ожидает подтверждения оператора)."
                )
            return self._build_response(messages, content="\n".join(lines))

        # 3) Order info lookup without refund
        if order_code and not wants_refund:
            if "get_order" not in tool_results:
                return self._build_response(
                    messages,
                    tool_calls=[
                        ToolCall(
                            id="mock_tc_order_only",
                            name="get_order",
                            arguments={"order_code": order_code},
                        )
                    ],
                )
            order_res = tool_results["get_order"][-1]
            if not order_res.get("found"):
                return self._build_response(messages, content=f"Заказ `{order_code}` не найден.")
            o = order_res["order"]
            return self._build_response(
                messages,
                content=(
                    f"Заказ `{o['order_code']}`: клиент {o['customer_name']}, "
                    f"тариф `{o['plan']}`, категория `{o['category']}`, "
                    f"сумма **{o['amount_rub']} ₽**, статус `{o['status']}`."
                ),
            )

        # 4) Pure RAG / FAQ / Abstention flow
        if "search_knowledge_base" not in tool_results:
            return self._build_response(
                messages,
                tool_calls=[
                    ToolCall(
                        id="mock_tc_search",
                        name="search_knowledge_base",
                        arguments={"query": user_query, "top_k": 5},
                    )
                ],
            )

        chunks = tool_results["search_knowledge_base"][-1].get("chunks", [])
        if _is_out_of_scope(user_query):
            # Explicitly abstain for unsupported integrations/discounts/topics
            if "скидк" in user_query.lower():
                return self._build_response(
                    messages,
                    content=_format_rag_answer(user_query, chunks),
                )
            return self._build_response(
                messages,
                content=(
                    "В базе знаний NordFlow **нет информации** о запрошенной возможности или "
                    "условии. Чтобы не вводить клиента в заблуждение, я не буду выдумывать ответ. "
                    "При необходимости можно создать заявку на эскалацию в профильный отдел."
                ),
            )

        return self._build_response(messages, content=_format_rag_answer(user_query, chunks))
