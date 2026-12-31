from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

from openai import AsyncOpenAI

_TOKEN_RE = re.compile(r"[a-zа-яё0-9]+(?:-[a-zа-яё0-9]+)*", re.IGNORECASE)
_CODE_RE = re.compile(r"^[a-z]{2,}-\d+$|^\d+-[a-zа-яё]{2,}$", re.IGNORECASE)


def _extract_features(text: str) -> list[tuple[str, float]]:
    lowered = text.lower().replace("ё", "е")
    features: list[tuple[str, float]] = []
    for token in _TOKEN_RE.findall(lowered):
        if len(token) < 2:
            continue
        is_code = bool(_CODE_RE.match(token))
        weight = 3.0 if is_code else 1.5
        features.append((f"w:{token}", weight))
        # Lightweight stemming approximation for Russian/English inflections
        if not is_code and len(token) >= 5:
            features.append((f"s:{token[:5]}", 1.1))
        if not is_code and len(token) >= 4:
            for i in range(len(token) - 3):
                features.append((f"g4:{token[i : i + 4]}", 0.35))
    return features


def compute_hash_embedding(text: str, dim: int = 768) -> list[float]:
    """Deterministic feature-hashing embedding requiring no network or PyTorch."""
    vec = [0.0] * dim
    features = _extract_features(text)
    if not features:
        return vec

    counts: Counter[tuple[str, float]] = Counter(features)
    for (feat, weight), count in counts.items():
        digest = hashlib.sha256(feat.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign * weight * (1.0 + math.log1p(count - 1))

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        inv = 1.0 / norm
        vec = [v * inv for v in vec]
    return vec


class DeterministicHashEmbedding:
    def __init__(self, dim: int = 768) -> None:
        self.mode = "local_hash"
        self.dim = dim
        self.model = f"local-hash-{dim}"

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [compute_hash_embedding(text, self.dim) for text in texts]

    async def embed_query(self, text: str) -> list[float]:
        return compute_hash_embedding(text, self.dim)


class OpenAICompatEmbedding:
    """OpenAI-compatible embedding provider (OpenRouter, OpenAI, Ollama)."""

    def __init__(
        self,
        *,
        mode: str,
        model: str,
        base_url: str,
        api_key: str,
        dim: int = 768,
        timeout: float = 30.0,
        max_retries: int = 2,
    ) -> None:
        self.mode = mode
        self.model = model
        self.dim = dim
        self._client = AsyncOpenAI(
            base_url=base_url,
            api_key=api_key or "ollama",
            timeout=timeout,
            max_retries=max_retries,
        )

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        kwargs: dict[str, object] = {"model": self.model, "input": texts}
        if "text-embedding-3" in self.model:
            kwargs["dimensions"] = self.dim
        response = await self._client.embeddings.create(**kwargs)  # type: ignore[arg-type]
        vectors: list[list[float]] = []
        for item in sorted(response.data, key=lambda d: d.index):
            vec = list(item.embedding)
            if len(vec) != self.dim:
                raise ValueError(
                    f"Embedding dimension mismatch for model {self.model}: "
                    f"expected {self.dim}, got {len(vec)}"
                )
            vectors.append(vec)
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        vectors = await self.embed_texts([text])
        return vectors[0]
