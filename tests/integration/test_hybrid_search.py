from __future__ import annotations

from pathlib import Path

import pytest

from rag_ops.db.session import get_engine, get_session_factory
from rag_ops.ingestion.parsers import parse_pdf
from rag_ops.providers.embeddings import DeterministicHashEmbedding
from rag_ops.retrieval.service import RetrievalService

KB_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "kb"


@pytest.mark.integration
async def test_cyrillic_pdf_parsing_extracts_pages_and_sections() -> None:
    pdf_path = KB_DIR / "03_refund_policy.pdf"
    blocks = parse_pdf(pdf_path.read_bytes())
    assert len(blocks) == 3
    joined = "\n".join(b.text for b in blocks)
    assert "custom_integration" in joined
    assert "SEV-1" in joined
    assert "5 000" in joined
    assert [b.page_number for b in blocks] == [1, 2, 3]


@pytest.mark.integration
async def test_hybrid_search_finds_exact_error_code_and_policy_pdf() -> None:
    embedder = DeterministicHashEmbedding(dim=768)
    retrieval = RetrievalService(embedder)
    session_factory = get_session_factory()
    try:
        async with session_factory() as session:
            err_chunks = await retrieval.search(
                session, "Что делать при ошибке ERR-502 с вебхуками?", top_k=5
            )
            assert err_chunks
            assert err_chunks[0].doc_slug == "05_technical_faq"
            assert err_chunks[0].exact_code_match is True

            sla_chunks = await retrieval.search(
                session, "компенсация при инциденте SEV-1 простой более 4 часов", top_k=5
            )
            slugs = {c.doc_slug for c in sla_chunks}
            assert "02_sla_and_incidents" in slugs

            pdf_chunks = await retrieval.search(
                session, "возврат custom_integration §4.2 невозвратные услуги", top_k=5
            )
            assert any(c.doc_slug == "03_refund_policy" and c.page_number == 3 for c in pdf_chunks)
    finally:
        await get_engine().dispose()


@pytest.mark.integration
async def test_hybrid_search_returns_empty_for_unrelated_query() -> None:
    embedder = DeterministicHashEmbedding(dim=768)
    retrieval = RetrievalService(embedder)
    session_factory = get_session_factory()
    try:
        async with session_factory() as session:
            chunks = await retrieval.search(
                session, "рецепт борща с пампушками и чесноком", top_k=5
            )
            assert chunks == []
    finally:
        await get_engine().dispose()
