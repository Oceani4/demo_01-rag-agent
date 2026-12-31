from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_CITATION_TAG_RE = re.compile(r"\[(C\d+)\]")


@dataclass(slots=True)
class CitationVerification:
    valid_citations: list[dict[str, Any]] = field(default_factory=list)
    stripped_ids: list[str] = field(default_factory=list)


def verify_citations(
    answer: str,
    retrieved_pool: dict[str, dict[str, Any]],
) -> CitationVerification:
    """Keep only citations actually retrieved during this agent run."""
    referenced = list(dict.fromkeys(_CITATION_TAG_RE.findall(answer)))
    valid: list[dict[str, Any]] = []
    stripped: list[str] = []

    for cid in referenced:
        if cid in retrieved_pool:
            valid.append(retrieved_pool[cid])
        else:
            stripped.append(cid)

    return CitationVerification(valid_citations=valid, stripped_ids=stripped)


def filter_citation_ids(
    requested_ids: list[str],
    retrieved_pool: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    resolved: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_id in requested_ids:
        cid = raw_id.strip().upper().strip("[]")
        if cid in retrieved_pool and cid not in seen:
            seen.add(cid)
            resolved.append(retrieved_pool[cid])
    return resolved
