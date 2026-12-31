"""Thin FastMCP stdio adapter exposing NordFlow RAG, Order, and HITL services."""

from __future__ import annotations

import json
import uuid
from typing import Any

from mcp.server.fastmcp import FastMCP
from sqlalchemy import select

from rag_ops.config import get_settings
from rag_ops.db.models import AgentRun, Document
from rag_ops.db.session import get_session_factory
from rag_ops.domain.hitl import action_to_dict, create_pending_action, list_pending_actions
from rag_ops.domain.orders import (
    evaluate_refund_eligibility,
    get_order_by_code,
    order_to_dict,
)
from rag_ops.providers.factory import create_embedding_provider
from rag_ops.retrieval.service import RetrievalService

mcp = FastMCP("nordflow-rag-ops")


def _build_retrieval() -> RetrievalService:
    settings = get_settings()
    return RetrievalService(create_embedding_provider(settings))


async def _ensure_mcp_run(session: Any, query: str) -> uuid.UUID:
    run = AgentRun(
        session_id="mcp-stdio",
        user_query=query,
        llm_mode="mcp",
        model="external-mcp-client",
        status="completed",
    )
    session.add(run)
    await session.flush()
    return run.id


@mcp.tool()
async def search_knowledge_base(
    query: str,
    category: str | None = None,
    top_k: int = 5,
) -> list[dict[str, Any]]:
    """Гибридный поиск (pgvector + FTS + RRF) по базе знаний NordFlow."""
    retrieval = _build_retrieval()
    session_factory = get_session_factory()
    async with session_factory() as session:
        chunks = await retrieval.search(
            session,
            query,
            category=category,
            top_k=max(1, min(10, top_k)),
        )
        out: list[dict[str, Any]] = []
        for idx, ch in enumerate(chunks, start=1):
            ch.citation_id = f"C{idx}"
            out.append({**ch.to_citation_dict(), "content": ch.content})
        return out


@mcp.tool()
async def get_order(order_code: str) -> dict[str, Any]:
    """Получить данные заказа по коду (например, ORD-1042)."""
    session_factory = get_session_factory()
    async with session_factory() as session:
        order = await get_order_by_code(session, order_code)
        if order is None:
            return {"found": False, "order_code": order_code.upper()}
        return {"found": True, "order": order_to_dict(order)}


@mcp.tool()
async def check_refund_eligibility(order_code: str) -> dict[str, Any]:
    """Детерминированная проверка права на возврат и уровня подтверждения (L1/L2)."""
    session_factory = get_session_factory()
    async with session_factory() as session:
        order = await get_order_by_code(session, order_code)
        if order is None:
            return {"found": False, "order_code": order_code.upper()}
        return {"found": True, **evaluate_refund_eligibility(order).to_dict()}


@mcp.tool()
async def propose_refund(order_code: str, amount_rub: int, reason: str) -> dict[str, Any]:
    """Создать HITL-заявку на возврат (не исполняется до подтверждения оператором)."""
    session_factory = get_session_factory()
    async with session_factory() as session:
        order = await get_order_by_code(session, order_code)
        if order is None:
            return {"error": f"Order {order_code} not found"}
        verdict = evaluate_refund_eligibility(order)
        if not verdict.eligible:
            return {"status": "blocked_by_policy", "reason": verdict.reason}
        if amount_rub <= 0 or amount_rub > order.amount_rub:
            return {"status": "blocked_by_policy", "error": "Invalid refund amount"}
        run_id = await _ensure_mcp_run(session, f"MCP propose_refund {order.order_code}")
        action, created = await create_pending_action(
            session,
            run_id=run_id,
            session_id="mcp-stdio",
            action_type="refund",
            approval_level=verdict.approval_level,
            payload={
                "order_code": order.order_code,
                "amount_rub": amount_rub,
                "plan": order.plan,
                "reason_code": verdict.reason_code,
            },
            rationale=reason,
            citations=[],
        )
        return {
            "status": "pending_approval",
            "action_id": str(action.id),
            "approval_level": action.approval_level,
            "created_new": created,
        }


@mcp.tool()
async def propose_escalation(
    target_team: str,
    summary: str,
    priority: str = "medium",
    order_code: str | None = None,
) -> dict[str, Any]:
    """Создать HITL-заявку на эскалацию тикета."""
    if target_team not in {"l2_support", "billing", "legal", "antifraud"}:
        return {"error": f"Invalid target_team: {target_team}"}
    if priority not in {"low", "medium", "high", "critical"}:
        return {"error": f"Invalid priority: {priority}"}
    session_factory = get_session_factory()
    async with session_factory() as session:
        run_id = await _ensure_mcp_run(session, f"MCP propose_escalation {target_team}")
        action, created = await create_pending_action(
            session,
            run_id=run_id,
            session_id="mcp-stdio",
            action_type="escalation",
            approval_level="L1",
            payload={
                "order_code": order_code.upper().lstrip("#") if order_code else None,
                "target_team": target_team,
                "priority": priority,
                "summary": summary,
            },
            rationale=summary,
            citations=[],
        )
        return {
            "status": "pending_approval",
            "action_id": str(action.id),
            "created_new": created,
        }


@mcp.resource("kb://documents")
async def kb_documents_resource() -> str:
    """Каталог документов базы знаний и их статусов индексации."""
    session_factory = get_session_factory()
    async with session_factory() as session:
        res = await session.execute(select(Document).order_by(Document.slug.asc()))
        items = [
            {
                "slug": d.slug,
                "title": d.title,
                "category": d.category,
                "source_type": d.source_type,
                "status": d.status,
                "chunk_count": d.chunk_count,
            }
            for d in res.scalars().all()
        ]
        return json.dumps(items, ensure_ascii=False, indent=2)


@mcp.resource("hitl://pending")
async def hitl_pending_resource() -> str:
    """Текущая очередь HITL-заявок, ожидающих подтверждения оператора."""
    session_factory = get_session_factory()
    async with session_factory() as session:
        actions = await list_pending_actions(session, status_filter="pending", limit=50)
        return json.dumps([action_to_dict(a) for a in actions], ensure_ascii=False, indent=2)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
