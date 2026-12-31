from __future__ import annotations

import pytest

from rag_ops.agent.guardrails import verify_citations
from rag_ops.mcp_server import mcp


def test_verify_citations_strips_hallucinated_ids() -> None:
    pool = {
        "C1": {"citation_id": "C1", "doc_slug": "02_sla_and_incidents"},
        "C2": {"citation_id": "C2", "doc_slug": "05_technical_faq"},
    }
    answer = "Смотри SLA [C1], код ERR-502 [C2] и несуществующую ссылку [C99]."
    res = verify_citations(answer, pool)
    assert [c["citation_id"] for c in res.valid_citations] == ["C1", "C2"]
    assert res.stripped_ids == ["C99"]


@pytest.mark.asyncio
async def test_mcp_server_registers_expected_tools_and_resources() -> None:
    tools = await mcp.list_tools()
    tool_names = {t.name for t in tools}
    assert {
        "search_knowledge_base",
        "get_order",
        "check_refund_eligibility",
        "propose_refund",
        "propose_escalation",
    }.issubset(tool_names)

    resources = await mcp.list_resources()
    uris = {str(r.uri) for r in resources}
    assert {"kb://documents", "hitl://pending"}.issubset(uris)
