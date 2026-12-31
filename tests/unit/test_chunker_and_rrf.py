from __future__ import annotations

import uuid

from rag_ops.ingestion.chunker import chunk_blocks
from rag_ops.ingestion.parsers import parse_markdown
from rag_ops.providers.embeddings import compute_hash_embedding
from rag_ops.retrieval.service import extract_query_terms, rrf_fuse


def test_parse_markdown_preserves_heading_breadcrumbs() -> None:
    md = (
        "# Тарифы\n\nВведение.\n\n"
        "## Business\n\nСтоимость 18 900 ₽.\n\n"
        "### SLA\n\nДоступность 99.9%."
    )
    blocks = parse_markdown(md)
    assert len(blocks) == 3
    assert blocks[0].section == "Тарифы"
    assert blocks[1].section == "Тарифы > Business"
    assert blocks[2].section == "Тарифы > Business > SLA"


def test_chunk_blocks_respects_size_and_overlap() -> None:
    md = "# Section\n\n" + "\n\n".join(
        f"Абзац номер {i}. " + ("Подробное описание регламента платформы NordFlow. " * 6)
        for i in range(6)
    )
    blocks = parse_markdown(md)
    chunks = chunk_blocks(blocks, target_chars=450, max_chars=700, overlap_chars=80)
    assert len(chunks) >= 3
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert all(c.section == "Section" for c in chunks)
    assert all(len(c.content) <= 700 for c in chunks)


def test_hash_embedding_is_deterministic_and_normalized() -> None:
    v1 = compute_hash_embedding("Ошибка ERR-502 при доставке вебхуков", dim=768)
    v2 = compute_hash_embedding("Ошибка ERR-502 при доставке вебхуков", dim=768)
    assert v1 == v2
    assert len(v1) == 768
    norm_sq = sum(x * x for x in v1)
    assert abs(norm_sq - 1.0) < 1e-6


def test_extract_query_terms_separates_exact_codes() -> None:
    ru_terms, codes = extract_query_terms(
        "Что делать при ошибке ERR-502 и инциденте SEV-1 по 152-ФЗ?"
    )
    assert "err-502" in codes
    assert "sev-1" in codes
    assert "152-фз" in codes
    assert "что" not in ru_terms
    assert "ошибке" in ru_terms


def test_rrf_fuse_boosts_hybrid_and_exact_code_match() -> None:
    doc_id = uuid.uuid4()
    c1, c2, c3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    vec_rows = [
        {
            "chunk_id": c1,
            "document_id": doc_id,
            "doc_slug": "doc_a",
            "title": "A",
            "category": "general",
            "section": None,
            "page_number": None,
            "content": "vec only",
            "vec_similarity": 0.70,
        },
        {
            "chunk_id": c2,
            "document_id": doc_id,
            "doc_slug": "doc_b",
            "title": "B",
            "category": "technical",
            "section": "ERR-502",
            "page_number": None,
            "content": "ERR-502 gateway",
            "vec_similarity": 0.50,
        },
    ]
    fts_rows = [
        {
            "chunk_id": c2,
            "document_id": doc_id,
            "doc_slug": "doc_b",
            "title": "B",
            "category": "technical",
            "section": "ERR-502",
            "page_number": None,
            "content": "ERR-502 gateway",
            "fts_score": 1.5,
            "exact_code_match": True,
        },
        {
            "chunk_id": c3,
            "document_id": doc_id,
            "doc_slug": "doc_c",
            "title": "C",
            "category": "general",
            "section": None,
            "page_number": None,
            "content": "noise",
            "fts_score": 0.001,
            "exact_code_match": False,
        },
    ]
    fused = rrf_fuse(vec_rows=vec_rows, fts_rows=fts_rows, w_vec=0.4, w_fts=0.6, top_k=5)
    assert fused[0].chunk_id == c2
    assert fused[0].exact_code_match is True
    assert all(c.chunk_id != c3 for c in fused)
