from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

LLMMode = Literal["mock", "ollama", "openrouter", "openai_compatible"]
EmbeddingMode = Literal["local_hash", "ollama", "openrouter", "openai_compatible"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Database
    database_url: str = "postgresql+psycopg://rag_ops:rag_ops_dev@localhost:5433/rag_ops"

    # LLM & Embeddings
    llm_mode: LLMMode = "mock"
    embedding_mode: EmbeddingMode = "local_hash"
    embedding_dim: int = Field(default=768, ge=1)

    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_api_key: str = ""
    llm_model: str = "google/gemini-2.5-flash"

    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = "openai/text-embedding-3-small"

    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_llm_model: str = "qwen2.5:7b-instruct"
    ollama_embedding_model: str = "nomic-embed-text"

    # Agent limits & safety
    max_agent_steps: int = Field(default=6, ge=1, le=20)
    max_tokens_per_run: int = Field(default=16000, ge=256)
    daily_cost_budget_usd: float = Field(default=0.50, ge=0.0)
    llm_timeout_seconds: float = Field(default=30.0, gt=0.0)
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    allow_byok_headers: bool = True
    allow_demo_reset: bool = True

    # App
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "INFO"

    @property
    def active_llm_model(self) -> str:
        if self.llm_mode == "mock":
            return "mock-copilot-v1"
        if self.llm_mode == "ollama":
            return self.ollama_llm_model
        return self.llm_model

    @property
    def active_embedding_model(self) -> str:
        if self.embedding_mode == "local_hash":
            return f"local-hash-{self.embedding_dim}"
        if self.embedding_mode == "ollama":
            return self.ollama_embedding_model
        return self.embedding_model


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
