import pytest

from travel_agent.config import Settings, build_chat_model, build_embeddings
from travel_agent.tools import ReasoningPlanner


def test_default_openai_configuration():
    settings = Settings(openai_api_key="sk-openai-test", _env_file=None)

    assert settings.has_chat_model is True
    assert settings.has_embedding_model is True
    assert settings.has_reasoning_model is False

    chat_ep = settings.get_chat_endpoint()
    assert chat_ep.api_key == "sk-openai-test"
    assert chat_ep.base_url is None
    assert chat_ep.model == "gpt-4o-mini"
    assert chat_ep.provider_label == "OpenAI 官方"

    emb_ep = settings.get_embedding_endpoint()
    assert emb_ep is not None
    assert emb_ep.api_key == "sk-openai-test"
    assert emb_ep.base_url is None
    assert emb_ep.model == "text-embedding-3-small"


def test_third_party_openai_compatible_inheritance():
    settings = Settings(
        openai_api_key="sk-relay",
        openai_base_url="https://relay.example.com/v1",
        openai_model="qwen-plus",
        openai_extra_headers='{"HTTP-Referer":"https://travel.local","X-Title":"travel"}',
        reasoning_model="deepseek-reasoner",
        embedding_model="bge-m3",
        _env_file=None,
    )

    chat_ep = settings.get_chat_endpoint()
    assert chat_ep.base_url == "https://relay.example.com/v1"
    assert chat_ep.provider_label == "relay.example.com"
    assert chat_ep.headers == {"HTTP-Referer": "https://travel.local", "X-Title": "travel"}

    reasoning_ep = settings.get_reasoning_endpoint()
    assert reasoning_ep is not None
    assert reasoning_ep.api_key == "sk-relay"
    assert reasoning_ep.base_url == "https://relay.example.com/v1"
    assert reasoning_ep.model == "deepseek-reasoner"
    assert reasoning_ep.headers == chat_ep.headers

    emb_ep = settings.get_embedding_endpoint()
    assert emb_ep is not None
    assert emb_ep.api_key == "sk-relay"
    assert emb_ep.base_url == "https://relay.example.com/v1"
    assert emb_ep.model == "bge-m3"


def test_mixed_providers_override_cleanly():
    settings = Settings(
        openai_api_key="sk-openai",
        openai_base_url="https://relay-a.example.com/v1",
        reasoning_model="deepseek-reasoner",
        reasoning_api_key="sk-ds",
        reasoning_base_url="https://api.deepseek.com/v1",
        embedding_model="text-embedding-3-small",
        embedding_api_key="sk-emb-openai",
        _env_file=None,
    )

    reasoning_ep = settings.get_reasoning_endpoint()
    assert reasoning_ep is not None
    assert reasoning_ep.api_key == "sk-ds"
    assert reasoning_ep.base_url == "https://api.deepseek.com/v1"
    assert reasoning_ep.headers == {}

    # 单独给 EMBEDDING_API_KEY 但不填 EMBEDDING_BASE_URL 时，应走 OpenAI 官方而非误继承第三方 URL
    emb_ep = settings.get_embedding_endpoint()
    assert emb_ep is not None
    assert emb_ep.api_key == "sk-emb-openai"
    assert emb_ep.base_url is None


def test_local_keyless_endpoint_and_disabled_embedding():
    settings = Settings(
        openai_api_key="",
        openai_base_url="http://localhost:11434/v1",
        openai_model="qwen2.5:14b",
        openai_temperature="",
        embedding_model="",
        reasoning_max_tokens="",
        _env_file=None,
    )

    assert settings.has_chat_model is True
    assert settings.openai_temperature is None
    assert settings.reasoning_max_tokens is None
    assert settings.has_embedding_model is False

    chat_ep = settings.get_chat_endpoint()
    assert chat_ep.effective_api_key == "not-needed"
    assert chat_ep.provider_label == "localhost:11434"


def test_build_factories_respect_openai_and_third_party_settings():
    official = Settings(openai_api_key="sk-official", _env_file=None)
    chat = build_chat_model(official)
    emb = build_embeddings(official)
    assert chat.model_name == "gpt-4o-mini"
    assert chat.openai_api_base is None
    assert emb.model == "text-embedding-3-small"
    assert emb.check_embedding_ctx_length is True

    third_party = Settings(
        openai_base_url="http://localhost:11434/v1",
        openai_model="llama3.2",
        openai_temperature="",
        embedding_model="nomic-embed-text",
        _env_file=None,
    )
    tp_chat = build_chat_model(third_party)
    tp_emb = build_embeddings(third_party)
    assert tp_chat.model_name == "llama3.2"
    assert tp_chat.openai_api_base == "http://localhost:11434/v1"
    assert tp_emb.model == "nomic-embed-text"
    assert tp_emb.openai_api_base == "http://localhost:11434/v1"
    # 第三方 URL 自动关闭 tiktoken 预分词，避免网关拒收整数 token 数组
    assert tp_emb.check_embedding_ctx_length is False


def test_unconfigured_chat_raises_clear_error():
    settings = Settings(openai_api_key="", openai_base_url="", _env_file=None)
    assert settings.has_chat_model is False
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        build_chat_model(settings)


async def test_reasoning_planner_skips_cleanly_when_unset():
    settings = Settings(openai_api_key="sk-openai", reasoning_model="", _env_file=None)
    planner = ReasoningPlanner(settings)
    strategy, warning = await planner.plan("去青岛和大连", {"destinations": ["青岛", "大连"]})
    assert strategy is None
    assert warning is not None and "REASONING_MODEL" in warning


def test_candidate_read_isolated_and_status_redacted(monkeypatch):
    from travel_agent import config

    old = config.get_settings()
    monkeypatch.setattr(config, "_current_settings", old)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://demo:private@relay.example.com:9090/v1?key=private")
    new = config.read_settings()
    assert config.get_settings() is old
    assert new.get_chat_endpoint().provider_label == "relay.example.com:9090"
    config.publish_settings(new)
    assert config.get_settings() is new


@pytest.mark.parametrize("update", [
    {"default_max_research_steps": 0}, {"mcp_tool_timeout": float("inf")},
    {"rag_chunk_overlap": 500}, {"openai_base_url": "bad address"},
])
def test_invalid_candidate_settings(update):
    from travel_agent.config import validate_candidate

    with pytest.raises(ValueError):
        validate_candidate(Settings(_env_file=None, **update))
