from __future__ import annotations

import re
from dataclasses import dataclass

from rag_ops.ingestion.parsers import ParsedBlock

_PARA_SPLIT_RE = re.compile(r"\n\s*\n+")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


@dataclass(slots=True)
class TextChunk:
    chunk_index: int
    content: str
    section: str | None
    page_number: int | None
    token_count: int


def estimate_tokens(text: str) -> int:
    # Conservative approximation for mixed Russian/English text
    return max(1, len(text.split()) + len(text) // 16)


def _split_long_unit(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    sentences = _SENT_SPLIT_RE.split(text)
    parts: list[str] = []
    current = ""
    for sent in sentences:
        sent = sent.strip()
        if not sent:
            continue
        if not current:
            current = sent
        elif len(current) + 1 + len(sent) <= max_chars:
            current = f"{current} {sent}"
        else:
            parts.append(current)
            current = sent
        # Hard wrap if a single sentence still exceeds max_chars
        while len(current) > max_chars:
            parts.append(current[:max_chars].rstrip())
            current = current[max_chars:].lstrip()
    if current:
        parts.append(current)
    return parts


def chunk_blocks(
    blocks: list[ParsedBlock],
    *,
    target_chars: int = 600,
    max_chars: int = 850,
    overlap_chars: int = 100,
) -> list[TextChunk]:
    chunks: list[TextChunk] = []
    chunk_index = 0

    for block in blocks:
        paragraphs = [p.strip() for p in _PARA_SPLIT_RE.split(block.text) if p.strip()]
        if not paragraphs:
            continue

        units: list[str] = []
        for para in paragraphs:
            units.extend(_split_long_unit(para, max_chars))

        current = ""
        for unit in units:
            if not current:
                current = unit
                continue
            candidate_len = len(current) + 2 + len(unit)
            if candidate_len <= target_chars or (
                len(current) < target_chars // 2 and candidate_len <= max_chars
            ):
                current = f"{current}\n\n{unit}"
            else:
                chunks.append(
                    TextChunk(
                        chunk_index=chunk_index,
                        content=current,
                        section=block.section,
                        page_number=block.page_number,
                        token_count=estimate_tokens(current),
                    )
                )
                chunk_index += 1
                overlap = current[-overlap_chars:].lstrip() if overlap_chars > 0 else ""
                if overlap and len(overlap) + 2 + len(unit) <= max_chars:
                    # Trim to word boundary to avoid splitting words awkwardly
                    space_idx = overlap.find(" ")
                    if space_idx != -1 and space_idx < len(overlap) - 10:
                        overlap = overlap[space_idx + 1 :]
                    current = f"{overlap}\n\n{unit}"
                else:
                    current = unit

        if current:
            chunks.append(
                TextChunk(
                    chunk_index=chunk_index,
                    content=current,
                    section=block.section,
                    page_number=block.page_number,
                    token_count=estimate_tokens(current),
                )
            )
            chunk_index += 1

    return chunks
