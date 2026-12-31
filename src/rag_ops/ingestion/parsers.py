from __future__ import annotations

import io
import re
from dataclasses import dataclass

from pypdf import PdfReader

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")


@dataclass(slots=True)
class ParsedBlock:
    text: str
    section: str | None = None
    page_number: int | None = None


def infer_title(content: bytes, source_type: str, fallback: str) -> str:
    if source_type in {"md", "txt"}:
        decoded = content.decode("utf-8", errors="replace")
        for line in decoded.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            match = _HEADING_RE.match(stripped)
            if match:
                return match.group(2).strip()[:280]
            return stripped[:120]
    elif source_type == "pdf":
        reader = PdfReader(io.BytesIO(content))
        meta_title = reader.metadata.title if reader.metadata else None
        if meta_title and str(meta_title).strip():
            return str(meta_title).strip()[:280]
        if reader.pages:
            first_text = (reader.pages[0].extract_text() or "").strip()
            for line in first_text.splitlines():
                line = line.strip()
                if line and not line.startswith("NordFlow ·"):
                    return line[:200]
    return fallback


def parse_markdown(text: str) -> list[ParsedBlock]:
    blocks: list[ParsedBlock] = []
    headings: list[tuple[int, str]] = []
    buffer: list[str] = []

    def flush() -> None:
        raw = "\n".join(buffer).strip()
        buffer.clear()
        if not raw:
            return
        section = " > ".join(title for _, title in headings) if headings else None
        blocks.append(ParsedBlock(text=raw, section=section, page_number=None))

    for line in text.splitlines():
        match = _HEADING_RE.match(line.strip())
        if match:
            flush()
            level = len(match.group(1))
            title = match.group(2).strip()
            headings = [(lvl, t) for lvl, t in headings if lvl < level]
            headings.append((level, title))
        else:
            buffer.append(line)

    flush()
    return blocks


def parse_plain_text(text: str) -> list[ParsedBlock]:
    cleaned = text.strip()
    if not cleaned:
        return []
    return [ParsedBlock(text=cleaned, section=None, page_number=None)]


def parse_pdf(data: bytes) -> list[ParsedBlock]:
    reader = PdfReader(io.BytesIO(data))
    blocks: list[ParsedBlock] = []
    for idx, page in enumerate(reader.pages, start=1):
        raw = (page.extract_text() or "").strip()
        if not raw:
            continue
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines() if line.strip()]
        # Strip repetitive header/footer added by our PDF generator
        filtered = [
            line
            for line in lines
            if not line.startswith("NordFlow ·") and not re.match(r"^Страница \d+$", line)
        ]
        if not filtered:
            continue
        section: str | None = None
        for line in filtered:
            if re.match(r"^\d+\.\s+\S", line) or (len(line) < 90 and not line.endswith(".")):
                section = line[:200]
                break
        blocks.append(
            ParsedBlock(
                text="\n".join(filtered),
                section=section,
                page_number=idx,
            )
        )
    return blocks


def parse_document(data: bytes, source_type: str) -> list[ParsedBlock]:
    kind = source_type.lower().lstrip(".")
    if kind == "md":
        return parse_markdown(data.decode("utf-8", errors="replace"))
    if kind == "txt":
        return parse_plain_text(data.decode("utf-8", errors="replace"))
    if kind == "pdf":
        return parse_pdf(data)
    raise ValueError(f"Unsupported document source_type: {source_type!r}")
