from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from rag_ops.agent.guardrails import filter_citation_ids, verify_citations
from rag_ops.agent.prompts import build_system_prompt
from rag_ops.agent.tools import (
    TOOL_REGISTRY,
    CheckRefundArgs,
    DraftReplyArgs,
    GetOrderArgs,
    ProposeEscalationArgs,
    ProposeRefundArgs,
    SearchKBArgs,
    get_openai_tool_schemas,
)
from rag_ops.config import Settings
from rag_ops.db.models import AgentRun
from rag_ops.domain.hitl import action_to_dict, create_pending_action
from rag_ops.domain.orders import (
    evaluate_refund_eligibility,
    get_order_by_code,
    order_to_dict,
)
from rag_ops.providers.base import LLMMessage, LLMProvider, ToolCall
from rag_ops.providers.cost_table import estimate_cost_usd
from rag_ops.retrieval.service import RetrievalService

logger = logging.getLogger(__name__)


class BudgetExceededError(RuntimeError):
    pass


@dataclass(slots=True)
class AgentEvent:
    event: str  # step | tool_call | tool_result | hitl_created | done | error
    data: dict[str, Any]


@dataclass(slots=True)
class AgentExecutionResult:
    run_id: uuid.UUID
    session_id: str
    status: str
    answer: str
    citations: list[dict[str, Any]]
    pending_actions: list[dict[str, Any]]
    trace: list[dict[str, Any]]
    usage: dict[str, Any]
    mode: str
    model: str
    steps_count: int
    latency_ms: int
    raw_events: list[AgentEvent] = field(default_factory=list)


async def get_today_spend_usd(session: AsyncSession) -> Decimal:
    start_of_day = datetime.now(tz=UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    res = await session.execute(
        select(func.coalesce(func.sum(AgentRun.estimated_cost_usd), 0)).where(
            AgentRun.created_at >= start_of_day
        )
    )
    return Decimal(str(res.scalar_one() or 0))


class AgentOrchestrator:
    """Transparent custom Agent Loop with deterministic tools, HITL, budget & citation checks."""

    def __init__(
        self,
        *,
        settings: Settings,
        llm: LLMProvider,
        retrieval: RetrievalService,
    ) -> None:
        self._settings = settings
        self._llm = llm
        self._retrieval = retrieval

    async def _check_daily_budget(self, session: AsyncSession) -> None:
        if self._llm.mode in {"mock", "ollama", "byok"}:
            return
        if self._settings.daily_cost_budget_usd <= 0:
            return
        spent = await get_today_spend_usd(session)
        limit = Decimal(str(self._settings.daily_cost_budget_usd))
        if spent >= limit:
            raise BudgetExceededError(
                f"Дневной бюджет сервера превышен (${spent:.4f} / ${limit:.4f}). "
                "Переключитесь на mock/ollama или используйте свой ключ (BYOK)."
            )

    async def _execute_tool(
        self,
        session: AsyncSession,
        *,
        run_id: uuid.UUID,
        session_id: str,
        tc: ToolCall,
        citation_pool: dict[str, dict[str, Any]],
        created_actions: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Execute a registered tool. Returns (json_payload, newly_created_hitl_actions)."""
        spec = TOOL_REGISTRY.get(tc.name)
        if spec is None:
            return {"error": f"Unknown tool: {tc.name}"}, []

        if "_raw_arguments_error" in tc.arguments:
            return {"error": f"Invalid JSON arguments: {tc.arguments['_raw_arguments_error']}"}, []

        try:
            parsed = spec.args_model.model_validate(tc.arguments)
        except ValidationError as exc:
            return {"error": "Validation error", "details": exc.errors()}, []

        if isinstance(parsed, SearchKBArgs):
            chunks = await self._retrieval.search(
                session,
                parsed.query,
                category=parsed.category,
                top_k=parsed.top_k,
            )
            payload_chunks: list[dict[str, Any]] = []
            for ch in chunks:
                cid = f"C{len(citation_pool) + 1}"
                ch.citation_id = cid
                cite = ch.to_citation_dict()
                citation_pool[cid] = cite
                payload_chunks.append({**cite, "content": ch.content})
            return {
                "query": parsed.query,
                "count": len(payload_chunks),
                "chunks": payload_chunks,
            }, []

        if isinstance(parsed, GetOrderArgs):
            order = await get_order_by_code(session, parsed.order_code)
            if order is None:
                return {"found": False, "order_code": parsed.order_code.upper()}, []
            return {"found": True, "order": order_to_dict(order)}, []

        if isinstance(parsed, CheckRefundArgs):
            order = await get_order_by_code(session, parsed.order_code)
            if order is None:
                return {"found": False, "order_code": parsed.order_code.upper()}, []
            verdict = evaluate_refund_eligibility(order)
            return {"found": True, **verdict.to_dict()}, []

        if isinstance(parsed, ProposeRefundArgs):
            order = await get_order_by_code(session, parsed.order_code)
            if order is None:
                return {"error": f"Order {parsed.order_code} not found"}, []
            verdict = evaluate_refund_eligibility(order)
            if not verdict.eligible:
                return {
                    "status": "blocked_by_policy",
                    "order_code": order.order_code,
                    "reason": verdict.reason,
                    "reason_code": verdict.reason_code,
                }, []
            if parsed.amount_rub > order.amount_rub:
                return {
                    "status": "blocked_by_policy",
                    "error": (
                        f"Requested refund {parsed.amount_rub} exceeds "
                        f"order amount {order.amount_rub}"
                    ),
                }, []
            cites = filter_citation_ids(parsed.citation_ids, citation_pool)
            action, created = await create_pending_action(
                session,
                run_id=run_id,
                session_id=session_id,
                action_type="refund",
                approval_level=verdict.approval_level,
                payload={
                    "order_code": order.order_code,
                    "amount_rub": parsed.amount_rub,
                    "plan": order.plan,
                    "reason_code": verdict.reason_code,
                },
                rationale=parsed.reason,
                citations=cites,
            )
            action_dict = action_to_dict(action)
            if created:
                created_actions.append(action_dict)
            return {
                "status": "pending_approval",
                "action_id": str(action.id),
                "approval_level": action.approval_level,
                "created_new": created,
                "note": "Action NOT executed yet. Human operator approval is required.",
            }, [action_dict] if created else []

        if isinstance(parsed, ProposeEscalationArgs):
            cites = filter_citation_ids(parsed.citation_ids, citation_pool)
            normalized_order = (
                parsed.order_code.strip().upper().lstrip("#") if parsed.order_code else None
            )
            action, created = await create_pending_action(
                session,
                run_id=run_id,
                session_id=session_id,
                action_type="escalation",
                approval_level="L1",
                payload={
                    "order_code": normalized_order,
                    "target_team": parsed.target_team,
                    "priority": parsed.priority,
                    "summary": parsed.summary,
                },
                rationale=parsed.summary,
                citations=cites,
            )
            action_dict = action_to_dict(action)
            if created:
                created_actions.append(action_dict)
            return {
                "status": "pending_approval",
                "action_id": str(action.id),
                "target_team": parsed.target_team,
                "created_new": created,
            }, [action_dict] if created else []

        if isinstance(parsed, DraftReplyArgs):
            cites = filter_citation_ids(parsed.citation_ids, citation_pool)
            normalized_order = (
                parsed.order_code.strip().upper().lstrip("#") if parsed.order_code else None
            )
            action, created = await create_pending_action(
                session,
                run_id=run_id,
                session_id=session_id,
                action_type="customer_reply",
                approval_level="L1",
                payload={
                    "order_code": normalized_order,
                    "message": parsed.message,
                },
                rationale="Черновик ответа клиенту от AI-ассистента",
                citations=cites,
            )
            action_dict = action_to_dict(action)
            if created:
                created_actions.append(action_dict)
            return {
                "status": "pending_approval",
                "action_id": str(action.id),
                "created_new": created,
            }, [action_dict] if created else []

        return {"error": f"Unhandled tool: {tc.name}"}, []

    async def stream_run(
        self,
        session: AsyncSession,
        *,
        user_query: str,
        session_id: str | None = None,
    ) -> AsyncIterator[AgentEvent]:
        await self._check_daily_budget(session)

        resolved_session = (session_id or f"sess-{uuid.uuid4().hex[:10]}").strip()[:128]
        started = time.perf_counter()

        run = AgentRun(
            session_id=resolved_session,
            user_query=user_query,
            llm_mode=self._llm.mode,
            model=self._llm.model,
            status="running",
        )
        session.add(run)
        await session.commit()
        await session.refresh(run)

        messages: list[LLMMessage] = [
            LLMMessage(role="system", content=build_system_prompt()),
            LLMMessage(role="user", content=user_query),
        ]
        tool_schemas = get_openai_tool_schemas()
        citation_pool: dict[str, dict[str, Any]] = {}
        created_actions: list[dict[str, Any]] = []
        trace: list[dict[str, Any]] = []

        prompt_tokens = 0
        completion_tokens = 0
        steps_count = 0
        final_answer = ""
        run_status = "completed"

        try:
            for step in range(1, self._settings.max_agent_steps + 1):
                steps_count = step
                step_event = AgentEvent(event="step", data={"step": step, "mode": self._llm.mode})
                yield step_event

                llm_resp = await self._llm.chat_with_tools(messages, tool_schemas)
                prompt_tokens += llm_resp.usage.prompt_tokens
                completion_tokens += llm_resp.usage.completion_tokens
                total_tokens = prompt_tokens + completion_tokens

                if total_tokens > self._settings.max_tokens_per_run:
                    run_status = "budget_exceeded"
                    final_answer = (
                        "Выполнение остановлено: превышен лимит токенов на один запуск "
                        f"({total_tokens} / {self._settings.max_tokens_per_run})."
                    )
                    trace.append(
                        {"step": step, "type": "token_limit_exceeded", "tokens": total_tokens}
                    )
                    break

                if not llm_resp.tool_calls:
                    final_answer = (llm_resp.content or "").strip()
                    trace.append(
                        {
                            "step": step,
                            "type": "final_answer",
                            "prompt_tokens": llm_resp.usage.prompt_tokens,
                            "completion_tokens": llm_resp.usage.completion_tokens,
                        }
                    )
                    break

                messages.append(
                    LLMMessage(
                        role="assistant",
                        content=llm_resp.content,
                        tool_calls=llm_resp.tool_calls,
                    )
                )

                for tc in llm_resp.tool_calls:
                    yield AgentEvent(
                        event="tool_call",
                        data={"step": step, "name": tc.name, "arguments": tc.arguments},
                    )
                    result_payload, new_actions = await self._execute_tool(
                        session,
                        run_id=run.id,
                        session_id=resolved_session,
                        tc=tc,
                        citation_pool=citation_pool,
                        created_actions=created_actions,
                    )
                    summary_payload = result_payload
                    if tc.name == "search_knowledge_base" and "chunks" in result_payload:
                        summary_payload = {
                            "query": result_payload["query"],
                            "count": result_payload["count"],
                            "chunks": [
                                {
                                    "citation_id": c["citation_id"],
                                    "doc_slug": c["doc_slug"],
                                    "section": c["section"],
                                    "page_number": c["page_number"],
                                    "rrf_score": c["rrf_score"],
                                    "exact_code_match": c["exact_code_match"],
                                }
                                for c in result_payload["chunks"]
                            ],
                        }

                    trace.append(
                        {
                            "step": step,
                            "type": "tool",
                            "tool": tc.name,
                            "arguments": tc.arguments,
                            "result_summary": summary_payload,
                        }
                    )
                    yield AgentEvent(
                        event="tool_result",
                        data={"step": step, "name": tc.name, "result": summary_payload},
                    )
                    for act in new_actions:
                        yield AgentEvent(event="hitl_created", data=act)

                    messages.append(
                        LLMMessage(
                            role="tool",
                            tool_call_id=tc.id,
                            name=tc.name,
                            content=json.dumps(result_payload, ensure_ascii=False),
                        )
                    )
            else:
                if not final_answer:
                    run_status = "budget_exceeded"
                    final_answer = (
                        "Агент достиг лимита шагов "
                        f"(MAX_AGENT_STEPS={self._settings.max_agent_steps}). "
                        "Попробуйте уточнить запрос."
                    )

            verification = verify_citations(final_answer, citation_pool)
            if verification.stripped_ids:
                trace.append(
                    {
                        "type": "citation_guardrail",
                        "invalid_citations_stripped": verification.stripped_ids,
                    }
                )
            citations_out = (
                verification.valid_citations
                if verification.valid_citations
                else list(citation_pool.values())[:5]
                if run_status == "completed" and citation_pool
                else []
            )
            # Only attach unreferenced chunks if the answer didn't explicitly abstain
            lower_ans = final_answer.lower()
            if not verification.valid_citations and (
                "нет информации" in lower_ans or "нет подтверждённых данных" in lower_ans
            ):
                citations_out = []

            latency_ms = int((time.perf_counter() - started) * 1000)
            total_tokens = prompt_tokens + completion_tokens
            cost_usd = estimate_cost_usd(
                self._llm.model,
                prompt_tokens,
                completion_tokens,
                mode=self._llm.mode,
            )

            run.status = run_status
            run.steps_count = steps_count
            run.prompt_tokens = prompt_tokens
            run.completion_tokens = completion_tokens
            run.total_tokens = total_tokens
            run.estimated_cost_usd = cost_usd
            run.latency_ms = latency_ms
            run.final_answer = final_answer
            run.citations = citations_out
            run.trace = trace
            await session.commit()

            usage_dict = {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
                "estimated_cost_usd": float(cost_usd),
                "latency_ms": latency_ms,
                "steps_count": steps_count,
            }
            yield AgentEvent(
                event="done",
                data={
                    "run_id": str(run.id),
                    "session_id": resolved_session,
                    "status": run_status,
                    "answer": final_answer,
                    "citations": citations_out,
                    "pending_actions": created_actions,
                    "trace": trace,
                    "usage": usage_dict,
                    "mode": self._llm.mode,
                    "model": self._llm.model,
                },
            )
        except Exception as exc:
            logger.exception("Agent run failed: %s", type(exc).__name__)
            latency_ms = int((time.perf_counter() - started) * 1000)
            run.status = "failed"
            run.latency_ms = latency_ms
            run.trace = [*trace, {"type": "error", "error": type(exc).__name__}]
            await session.commit()
            yield AgentEvent(
                event="error",
                data={"run_id": str(run.id), "error": str(exc)[:400]},
            )

    async def run(
        self,
        session: AsyncSession,
        *,
        user_query: str,
        session_id: str | None = None,
    ) -> AgentExecutionResult:
        events: list[AgentEvent] = []
        done_data: dict[str, Any] | None = None
        async for ev in self.stream_run(session, user_query=user_query, session_id=session_id):
            events.append(ev)
            if ev.event == "done":
                done_data = ev.data
            elif ev.event == "error":
                raise RuntimeError(str(ev.data.get("error", "Agent execution failed")))

        if done_data is None:
            raise RuntimeError("Agent stream finished without done event")

        usage = done_data["usage"]
        return AgentExecutionResult(
            run_id=uuid.UUID(done_data["run_id"]),
            session_id=str(done_data["session_id"]),
            status=str(done_data["status"]),
            answer=str(done_data["answer"]),
            citations=list(done_data["citations"]),
            pending_actions=list(done_data["pending_actions"]),
            trace=list(done_data["trace"]),
            usage=usage,
            mode=str(done_data["mode"]),
            model=str(done_data["model"]),
            steps_count=int(usage["steps_count"]),
            latency_ms=int(usage["latency_ms"]),
            raw_events=events,
        )
