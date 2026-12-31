from __future__ import annotations

from dataclasses import dataclass

from rag_ops.config import Settings
from rag_ops.providers.base import EmbeddingProvider, LLMProvider
from rag_ops.providers.embeddings import DeterministicHashEmbedding, OpenAICompatEmbedding
from rag_ops.providers.mock_llm import MockLLMProvider
from rag_ops.providers.openai_compat import OpenAICompatLLMProvider


@dataclass(slots=True)
class BYOKOverride:
    """Ephemeral per-request credentials passed via headers; never persisted or logged."""

    api_key: str
    base_url: str | None = None
    model: str | None = None


def create_embedding_provider(settings: Settings) -> EmbeddingProvider:
    if settings.embedding_mode == "local_hash":
        return DeterministicHashEmbedding(dim=settings.embedding_dim)
    if settings.embedding_mode == "ollama":
        return OpenAICompatEmbedding(
            mode="ollama",
            model=settings.ollama_embedding_model,
            base_url=settings.ollama_base_url,
            api_key="ollama",
            dim=settings.embedding_dim,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )
    return OpenAICompatEmbedding(
        mode=settings.embedding_mode,
        model=settings.embedding_model,
        base_url=settings.embedding_base_url or settings.llm_base_url,
        api_key=settings.embedding_api_key or settings.llm_api_key,
        dim=settings.embedding_dim,
        timeout=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )


def create_llm_provider(
    settings: Settings,
    *,
    byok: BYOKOverride | None = None,
) -> LLMProvider:
    if byok is not None and settings.allow_byok_headers:
        return OpenAICompatLLMProvider(
            mode="byok",
            model=byok.model or settings.llm_model,
            base_url=byok.base_url or settings.llm_base_url,
            api_key=byok.api_key,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )

    if settings.llm_mode == "mock":
        return MockLLMProvider(model="mock-copilot-v1")

    if settings.llm_mode == "ollama":
        return OpenAICompatLLMProvider(
            mode="ollama",
            model=settings.ollama_llm_model,
            base_url=settings.ollama_base_url,
            api_key="ollama",
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )

    if not settings.llm_api_key:
        raise ValueError(f"LLM_MODE={settings.llm_mode!r} requires LLM_API_KEY (or BYOK header).")

    return OpenAICompatLLMProvider(
        mode=settings.llm_mode,
        model=settings.llm_model,
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )
