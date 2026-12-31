"""Reindex all knowledge base documents using the active embedding provider."""

from __future__ import annotations

import asyncio
from pathlib import Path

from rag_ops.config import get_settings
from rag_ops.db.session import get_engine, get_session_factory
from rag_ops.ingestion.service import IngestionService
from rag_ops.providers.factory import create_embedding_provider

ROOT_DIR = Path(__file__).resolve().parent.parent
KB_DIR = ROOT_DIR / "data" / "kb"


async def main() -> None:
    settings = get_settings()
    embedder = create_embedding_provider(settings)
    ingestion = IngestionService(embedder)
    files = sorted(p for p in KB_DIR.iterdir() if p.suffix.lower() in {".md", ".txt", ".pdf"})
    session_factory = get_session_factory()
    try:
        async with session_factory() as session:
            for path in files:
                doc = await ingestion.ingest_bytes(
                    session,
                    filename=path.name,
                    data=path.read_bytes(),
                )
                print(f"  [{doc.status}] {doc.slug} (model={doc.embedding_model})")
        print(f"Reindexed {len(files)} KB documents with {embedder.model}.")
    finally:
        await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
