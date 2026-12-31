from rag_ops.config import Settings


def test_default_settings_use_mock_mode() -> None:
    settings = Settings(_env_file=None)
    assert settings.llm_mode == "mock"
    assert settings.embedding_mode == "local_hash"
    assert settings.embedding_dim == 768
    assert settings.active_llm_model == "mock-copilot-v1"
    assert settings.active_embedding_model == "local-hash-768"


def test_active_models_switch_for_ollama_and_openrouter() -> None:
    ollama = Settings(_env_file=None, llm_mode="ollama", embedding_mode="ollama")
    assert ollama.active_llm_model == "qwen2.5:7b-instruct"
    assert ollama.active_embedding_model == "nomic-embed-text"

    openrouter = Settings(
        _env_file=None,
        llm_mode="openrouter",
        llm_model="openai/gpt-4o-mini",
        embedding_mode="openrouter",
        embedding_model="openai/text-embedding-3-small",
    )
    assert openrouter.active_llm_model == "openai/gpt-4o-mini"
    assert openrouter.active_embedding_model == "openai/text-embedding-3-small"
