import pytest
from httpx import AsyncClient
from sqlalchemy import text

from rag_ops.db.session import get_session_factory

EXPECTED_TABLES = {
    "alembic_version",
    "documents",
    "document_chunks",
    "orders",
    "tickets",
    "agent_runs",
    "pending_actions",
    "audit_logs",
}

EXPECTED_CHUNK_INDEXES = {
    "ix_document_chunks_embedding_hnsw",
    "ix_document_chunks_tsv_ru",
    "ix_document_chunks_tsv_simple",
}


@pytest.mark.integration
async def test_health_endpoint_ok(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["database"] == "ok"
    assert payload["pgvector_version"] is not None
    assert payload["llm_mode"] == "mock"
    assert payload["embedding_mode"] == "local_hash"


@pytest.mark.integration
async def test_schema_tables_and_indexes_exist() -> None:
    session_factory = get_session_factory()
    async with session_factory() as session:
        tables_result = await session.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        )
        tables: set[str] = set(tables_result.scalars().all())
        assert EXPECTED_TABLES.issubset(tables)

        idx_result = await session.execute(
            text(
                "SELECT indexname FROM pg_indexes "
                "WHERE schemaname = 'public' AND tablename = 'document_chunks'"
            )
        )
        indexes: set[str] = set(idx_result.scalars().all())
        assert EXPECTED_CHUNK_INDEXES.issubset(indexes)
