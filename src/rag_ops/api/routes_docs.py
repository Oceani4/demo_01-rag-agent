from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
    status,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from rag_ops.config import get_settings
from rag_ops.db.models import Document, DocumentChunk
from rag_ops.db.session import get_db_session, get_session_factory
from rag_ops.ingestion.parsers import infer_title
from rag_ops.ingestion.service import (
    ALLOWED_SOURCE_TYPES,
    IngestionService,
    infer_category_from_slug,
    normalize_slug,
)
from rag_ops.providers.factory import create_embedding_provider

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])

MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB


def _doc_to_dict(doc: Document) -> dict[str, Any]:
    return {
        "id": str(doc.id),
        "slug": doc.slug,
        "title": doc.title,
        "category": doc.category,
        "source_type": doc.source_type,
        "status": doc.status,
        "chunk_count": doc.chunk_count,
        "embedding_model": doc.embedding_model,
        "error_message": doc.error_message,
        "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
    }


async def _background_index(document_id: uuid.UUID, data: bytes) -> None:
    settings = get_settings()
    embedder = create_embedding_provider(settings)
    service = IngestionService(embedder)
    session_factory = get_session_factory()
    async with session_factory() as session:
        await service.index_document(session, document_id, data)


@router.get("")
async def list_documents(session: AsyncSession = Depends(get_db_session)) -> dict[str, Any]:
    res = await session.execute(select(Document).order_by(Document.slug.asc()))
    docs = [_doc_to_dict(d) for d in res.scalars().all()]
    return {"documents": docs}


@router.post("", status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    category: str | None = Form(default=None),
    title: str | None = Form(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    filename = file.filename or "upload.txt"
    source_type = Path(filename).suffix.lower().lstrip(".")
    if source_type not in ALLOWED_SOURCE_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type '.{source_type}'. Allowed: md, txt, pdf.",
        )

    data = await file.read()
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Empty file.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.",
        )

    slug = normalize_slug(filename)
    resolved_title = (title or "").strip() or infer_title(data, source_type, fallback=slug)
    resolved_category = (category or "").strip() or infer_category_from_slug(slug)

    settings = get_settings()
    embedder = create_embedding_provider(settings)
    service = IngestionService(embedder)
    doc = await service.register_document(
        session,
        slug=slug,
        title=resolved_title,
        category=resolved_category,
        source_type=source_type,
        data=data,
    )
    background_tasks.add_task(_background_index, doc.id, data)
    return _doc_to_dict(doc)


@router.get("/{document_id}")
async def get_document(
    document_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    res = await session.execute(select(Document).where(Document.id == document_id))
    doc = res.scalar_one_or_none()
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")

    chunks_res = await session.execute(
        select(DocumentChunk)
        .where(DocumentChunk.document_id == doc.id)
        .order_by(DocumentChunk.chunk_index.asc())
        .limit(50)
    )
    chunks = [
        {
            "chunk_index": ch.chunk_index,
            "section": ch.section,
            "page_number": ch.page_number,
            "token_count": ch.token_count,
            "content": ch.content,
            "preview": ch.content[:320],
        }
        for ch in chunks_res.scalars().all()
    ]
    return {**_doc_to_dict(doc), "chunks": chunks}
