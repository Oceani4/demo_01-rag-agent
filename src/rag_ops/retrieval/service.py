from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from rag_ops.providers.base import EmbeddingProvider

_TOKEN_RE = re.compile(r"[a-zа-яё0-9]+(?:-[a-zа-яё0-9]+)*", re.IGNORECASE)
_CODE_RE = re.compile(r"^[a-z]{2,}-\d+$|^\d+-[a-zа-яё]{2,}$", re.IGNORECASE)

_STOPWORDS = {
    "а",
    "без",
    "более",
    "будет",
    "бы",
    "в",
    "вам",
    "вас",
    "все",
    "вы",
    "где",
    "да",
    "для",
    "до",
    "его",
    "ее",
    "если",
    "есть",
    "еще",
    "же",
    "за",
    "и",
    "из",
    "или",
    "их",
    "к",
    "как",
    "какая",
    "какие",
    "какой",
    "когда",
    "кто",
    "ли",
    "лишь",
    "мне",
    "может",
    "можно",
    "мы",
    "на",
    "над",
    "нам",
    "не",
    "нет",
    "но",
    "ну",
    "о",
    "об",
    "от",
    "очень",
    "по",
    "под",
    "при",
    "про",
    "с",
    "со",
    "так",
    "там",
    "то",
    "только",
    "у",
    "уже",
    "хотя",
    "что",
    "чтобы",
    "эта",
    "эти",
    "это",
    "этот",
    "я",
    "the",
    "and",
    "for",
    "with",
    "what",
    "when",
    "how",
    "are",
    "is",
    "in",
    "of",
    "to",
    "on",
    "at",
    "by",
    "do",
    "does",
    "can",
    "nordflow",
}


@dataclass(slots=True)
class RetrievedChunk:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    doc_slug: str
    title: str
    category: str
    section: str | None
    page_number: int | None
    content: str
    vec_similarity: float
    fts_score: float
    exact_code_match: bool
    rrf_score: float
    citation_id: str = ""

    def to_citation_dict(self) -> dict[str, Any]:
        raw_snip = self.content.strip()
        if len(raw_snip) > 420:
            cut = raw_snip[:420].rsplit(" ", 1)[0]
            snippet = cut + "..."
        else:
            snippet = raw_snip
        return {
            "citation_id": self.citation_id,
            "doc_slug": self.doc_slug,
            "title": self.title,
            "category": self.category,
            "section": self.section,
            "page_number": self.page_number,
            "rrf_score": round(self.rrf_score, 5),
            "vec_similarity": round(self.vec_similarity, 4),
            "fts_score": round(self.fts_score, 4),
            "exact_code_match": self.exact_code_match,
            "snippet": snippet,
        }


def extract_query_terms(query: str) -> tuple[list[str], list[str]]:
    """Return (russian_terms, exact_codes) sanitized for safe PostgreSQL to_tsquery."""
    ru_terms: list[str] = []
    exact_codes: list[str] = []
    seen_ru: set[str] = set()
    seen_code: set[str] = set()

    for raw in _TOKEN_RE.findall(query.lower().replace("ё", "е")):
        if len(raw) < 2:
            continue
        if _CODE_RE.match(raw):
            if raw not in seen_code:
                seen_code.add(raw)
                exact_codes.append(raw)
            continue
        if raw in _STOPWORDS:
            continue
        if "-" in raw:
            for part in raw.split("-"):
                if len(part) >= 2 and part not in _STOPWORDS and part not in seen_ru:
                    seen_ru.add(part)
                    ru_terms.append(part)
        elif raw not in seen_ru:
            seen_ru.add(raw)
            ru_terms.append(raw)
    return ru_terms[:16], exact_codes[:8]


def _build_ru_tsquery(terms: list[str]) -> str:
    return " | ".join(terms)


def _build_simple_tsquery(codes: list[str], extra_terms: list[str]) -> str:
    clauses: list[str] = []
    for code in codes:
        # Let Postgres parser tokenize hyphenated codes identically to to_tsvector
        # (e.g. 'err-502' -> 'err' & '-502').
        clauses.append(f"({code})" if "-" in code else code)
    for term in extra_terms:
        if any(ch.isdigit() for ch in term) or (term.isascii() and len(term) >= 3):
            clauses.append(term)
    return " | ".join(clauses)


def rrf_fuse(
    *,
    vec_rows: list[dict[str, Any]],
    fts_rows: list[dict[str, Any]],
    w_vec: float,
    w_fts: float,
    k: int = 60,
    top_k: int = 5,
    min_vec_sim: float = 0.25,
    min_fts_score: float = 0.01,
) -> list[RetrievedChunk]:
    by_id: dict[uuid.UUID, dict[str, Any]] = {}
    vec_ranks: dict[uuid.UUID, int] = {}
    fts_ranks: dict[uuid.UUID, int] = {}

    for rank, row in enumerate(vec_rows, start=1):
        cid = row["chunk_id"]
        sim = float(row["vec_similarity"])
        by_id.setdefault(cid, dict(row))
        by_id[cid]["vec_similarity"] = sim
        by_id[cid].setdefault("fts_score", 0.0)
        by_id[cid].setdefault("exact_code_match", False)
        if sim >= min_vec_sim:
            vec_ranks[cid] = rank

    for rank, row in enumerate(fts_rows, start=1):
        cid = row["chunk_id"]
        fts_score = float(row["fts_score"])
        exact = bool(row.get("exact_code_match", False))
        if cid not in by_id:
            by_id[cid] = dict(row)
            by_id[cid].setdefault("vec_similarity", 0.0)
        by_id[cid]["fts_score"] = fts_score
        by_id[cid]["exact_code_match"] = exact
        if exact or fts_score >= min_fts_score:
            fts_ranks[cid] = rank

    fused: list[RetrievedChunk] = []
    for cid, data in by_id.items():
        if cid not in vec_ranks and cid not in fts_ranks:
            continue
        score = 0.0
        if cid in vec_ranks:
            score += w_vec / (k + vec_ranks[cid])
        if cid in fts_ranks:
            score += w_fts / (k + fts_ranks[cid])
        if data.get("exact_code_match"):
            score += 0.02

        fused.append(
            RetrievedChunk(
                chunk_id=cid,
                document_id=data["document_id"],
                doc_slug=str(data["doc_slug"]),
                title=str(data["title"]),
                category=str(data["category"]),
                section=data.get("section"),
                page_number=data.get("page_number"),
                content=str(data["content"]),
                vec_similarity=float(data.get("vec_similarity", 0.0)),
                fts_score=float(data.get("fts_score", 0.0)),
                exact_code_match=bool(data.get("exact_code_match", False)),
                rrf_score=score,
            )
        )

    fused.sort(key=lambda c: c.rrf_score, reverse=True)
    return fused[:top_k]


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.7f}" for v in vec) + "]"


class RetrievalService:
    def __init__(self, embedder: EmbeddingProvider) -> None:
        self._embedder = embedder

    async def search(
        self,
        session: AsyncSession,
        query: str,
        *,
        category: str | None = None,
        top_k: int = 5,
        candidate_limit: int = 20,
    ) -> list[RetrievedChunk]:
        if not query.strip():
            return []

        query_vec = await self._embedder.embed_query(query)
        vec_lit = _vector_literal(query_vec)

        params: dict[str, Any] = {
            "query_vec": vec_lit,
            "limit": candidate_limit,
        }
        cat_filter = ""
        if category:
            cat_filter = "AND d.category = :category"
            params["category"] = category

        vec_sql = text(
            f"""
            SELECT
                c.id AS chunk_id,
                c.document_id,
                d.slug AS doc_slug,
                d.title,
                d.category,
                c.section,
                c.page_number,
                c.content,
                (1 - (c.embedding <=> CAST(:query_vec AS vector))) AS vec_similarity
            FROM document_chunks c
            JOIN documents d ON d.id = c.document_id
            WHERE d.status = 'indexed' {cat_filter}
            ORDER BY c.embedding <=> CAST(:query_vec AS vector)
            LIMIT :limit
            """
        )
        vec_res = await session.execute(vec_sql, params)
        vec_rows = [dict(row._mapping) for row in vec_res.fetchall()]

        ru_terms, exact_codes = extract_query_terms(query)
        ru_tsq = _build_ru_tsquery(ru_terms)
        simple_tsq = _build_simple_tsquery(exact_codes, ru_terms)
        code_only_tsq = _build_simple_tsquery(exact_codes, [])

        fts_rows: list[dict[str, Any]] = []
        if ru_tsq or simple_tsq:
            fts_params: dict[str, Any] = {"limit": candidate_limit}
            if category:
                fts_params["category"] = category

            ru_match_expr = "FALSE"
            ru_rank_expr = "0.0"
            if ru_tsq:
                fts_params["ru_tsq"] = ru_tsq
                ru_match_expr = "c.search_tsv_ru @@ to_tsquery('russian', :ru_tsq)"
                ru_rank_expr = "ts_rank_cd(c.search_tsv_ru, to_tsquery('russian', :ru_tsq))"

            simple_match_expr = "FALSE"
            simple_rank_expr = "0.0"
            if simple_tsq:
                fts_params["simple_tsq"] = simple_tsq
                simple_match_expr = "c.search_tsv_simple @@ to_tsquery('simple', :simple_tsq)"
                simple_rank_expr = (
                    "ts_rank_cd(c.search_tsv_simple, to_tsquery('simple', :simple_tsq))"
                )

            exact_expr = "FALSE"
            if code_only_tsq:
                fts_params["code_tsq"] = code_only_tsq
                exact_expr = "c.search_tsv_simple @@ to_tsquery('simple', :code_tsq)"

            fts_sql = text(
                f"""
                SELECT
                    c.id AS chunk_id,
                    c.document_id,
                    d.slug AS doc_slug,
                    d.title,
                    d.category,
                    c.section,
                    c.page_number,
                    c.content,
                    GREATEST({ru_rank_expr}, {simple_rank_expr} * 1.3)
                        + CASE WHEN {exact_expr} THEN 1.0 ELSE 0.0 END AS fts_score,
                    ({exact_expr}) AS exact_code_match
                FROM document_chunks c
                JOIN documents d ON d.id = c.document_id
                WHERE d.status = 'indexed'
                    {cat_filter}
                    AND ({ru_match_expr} OR {simple_match_expr})
                ORDER BY fts_score DESC
                LIMIT :limit
                """
            )
            fts_res = await session.execute(fts_sql, fts_params)
            fts_rows = [dict(row._mapping) for row in fts_res.fetchall()]

        is_hash = self._embedder.mode == "local_hash"
        fused = rrf_fuse(
            vec_rows=vec_rows,
            fts_rows=fts_rows,
            w_vec=0.40 if is_hash else 0.55,
            w_fts=0.60 if is_hash else 0.45,
            top_k=top_k,
            min_vec_sim=0.22 if is_hash else 0.35,
            min_fts_score=0.02,
        )
        return fused
