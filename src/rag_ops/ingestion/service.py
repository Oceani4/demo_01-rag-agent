from __future__ import annotations

import hashlib
import logging
import re
import uuid
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from rag_ops.db.models import Document, DocumentChunk
from rag_ops.ingestion.chunker import chunk_blocks
from rag_ops.ingestion.parsers import infer_title, parse_document
from rag_ops.providers.base import EmbeddingProvider

logger = logging.getLogger(__name__)

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9_-]+")
ALLOWED_SOURCE_TYPES = {"md", "txt", "pdf"}


def normalize_slug(raw: str) -> str:
    stem = Path(raw).stem.lower().replace(" ", "_")
    slug = _SLUG_CLEAN_RE.sub("_", stem).strip("_")
    return slug[:180] or f"doc_{uuid.uuid4().hex[:8]}"


def infer_category_from_slug(slug: str) -> str:
    if "pricing" in slug or "plan" in slug:
        return "pricing"
    if "sla" in slug or "incident" in slug:
        return "sla"
    if "refund" in slug:
        return "refunds"
    if "escalation" in slug:
        return "operations"
    if "faq" in slug or "tech" in slug:
        return "technical"
    if "security" in slug or "compliance" in slug:
        return "security"
    if "onboarding" in slug or "migration" in slug:
        return "onboarding"
    if "discount" in slug or "partner" in slug:
        return "discounts"
    return "general"


class IngestionService:
    def __init__(self, embedder: EmbeddingProvider) -> None:
        self._embedder = embedder

    async def register_document(
        self,
        session: AsyncSession,
        *,
        slug: str,
        title: str,
        category: str,
        source_type: str,
        data: bytes,
    ) -> Document:
        kind = source_type.lower().lstrip(".")
        if kind not in ALLOWED_SOURCE_TYPES:
            raise ValueError(
                f"Unsupported file type '.{kind}'. Allowed: {sorted(ALLOWED_SOURCE_TYPES)}"
            )
        content_hash = hashlib.sha256(data).hexdigest()

        existing_result = await session.execute(select(Document).where(Document.slug == slug))
        doc = existing_result.scalar_one_or_none()
        if doc is None:
            doc = Document(
                slug=slug,
                title=title,
                category=category,
                source_type=kind,
                status="pending",
                content_hash=content_hash,
                chunk_count=0,
            )
            session.add(doc)
        else:
            doc.title = title
            doc.category = category
            doc.source_type = kind
            doc.content_hash = content_hash
            doc.status = "pending"
            doc.error_message = None

        await session.commit()
        await session.refresh(doc)
        return doc

    async def index_document(
        self,
        session: AsyncSession,
        document_id: uuid.UUID,
        data: bytes,
    ) -> Document:
        result = await session.execute(select(Document).where(Document.id == document_id))
        doc = result.scalar_one()
        doc.status = "processing"
        doc.error_message = None
        await session.commit()

        try:
            blocks = parse_document(data, doc.source_type)
            chunks = chunk_blocks(blocks)
            if not chunks:
                raise ValueError("Document produced no extractable text chunks")

            embeddings = await self._embedder.embed_texts([c.content for c in chunks])
            if len(embeddings) != len(chunks):
                raise RuntimeError("Embedding provider returned unexpected vector count")

            await session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == doc.id))
            for chunk, vector in zip(chunks, embeddings, strict=True):
                session.add(
                    DocumentChunk(
                        document_id=doc.id,
                        chunk_index=chunk.chunk_index,
                        section=chunk.section,
                        page_number=chunk.page_number,
                        content=chunk.content,
                        token_count=chunk.token_count,
                        metadata_={
                            "doc_slug": doc.slug,
                            "title": doc.title,
                            "category": doc.category,
                            "source_type": doc.source_type,
                            "page_number": chunk.page_number,
                        },
                        embedding=vector,
                    )
                )

            doc.status = "indexed"
            doc.chunk_count = len(chunks)
            doc.embedding_model = self._embedder.model
            doc.error_message = None
            await session.commit()
            await session.refresh(doc)
            return doc
        except Exception as exc:
            await session.rollback()
            logger.exception("Failed to index document %s", doc.slug)
            fail_result = await session.execute(select(Document).where(Document.id == document_id))
            failed_doc = fail_result.scalar_one()
            failed_doc.status = "failed"
            failed_doc.error_message = str(exc)[:1000]
            await session.commit()
            await session.refresh(failed_doc)
            return failed_doc

    async def ingest_bytes(
        self,
        session: AsyncSession,
        *,
        filename: str,
        data: bytes,
        slug: str | None = None,
        title: str | None = None,
        category: str | None = None,
    ) -> Document:
        source_type = Path(filename).suffix.lower().lstrip(".")
        resolved_slug = slug or normalize_slug(filename)
        resolved_title = title or infer_title(data, source_type, fallback=resolved_slug)
        resolved_category = category or infer_category_from_slug(resolved_slug)
        doc = await self.register_document(
            session,
            slug=resolved_slug,
            title=resolved_title,
            category=resolved_category,
            source_type=source_type,
            data=data,
        )
        return await self.index_document(session, doc.id, data)
