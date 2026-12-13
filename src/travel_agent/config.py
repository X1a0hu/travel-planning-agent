"""全局配置与模型工厂：默认使用 OpenAI，原生支持任意 OpenAI 兼容第三方 API 与分模块混搭。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from threading import RLock
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _clean_optional_str(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _normalize_base_url(raw_url: str) -> Optional[str]:
    cleaned = _clean_optional_str(raw_url)
    return cleaned or None


@dataclass(frozen=True)
class ModelEndpoint:
    """单个 OpenAI 兼容模型端点的解析结果。"""

    api_key: str
    base_url: Optional[str]
    model: str
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def effective_api_key(self) -> str:
        """本地无鉴权兼容服务（如 Ollama / vLLM）传占位符，避免 OpenAI SDK 校验失败。"""
        return self.api_key or "not-needed"

    @property
    def provider_label(self) -> str:
        """用于界面展示的脱敏端点标签（不包含任何密钥）。"""
        if not self.base_url:
            return "OpenAI 官方"
        endpoint = urlparse(self.base_url)
        host = endpoint.hostname or "自定义端点"
        return f"{host}:{endpoint.port}" if endpoint.port else host


class Settings(BaseSettings):
    """集中管理所有环境变量与路径配置。

    设计约定：
    1. 默认走 OpenAI 官方接口（仅需 OPENAI_API_KEY）。
    2. 设置 OPENAI_BASE_URL 即可切换到任意 OpenAI 兼容第三方 API（中转站 / OpenRouter /
       DeepSeek / 阿里云百炼 / 硅基流动 / 本地 Ollama 等），未单独覆盖的 Embedding 与推理模型会自动继承。
    3. 如需混搭不同服务商，可分别通过 REASONING_* 与 EMBEDDING_* 独立覆盖。
    """

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # --- 主对话模型（默认 OpenAI 官方，也支持任意 OpenAI 兼容第三方 API） ---
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")
    openai_base_url: str = Field(default="", alias="OPENAI_BASE_URL")
    openai_model: str = Field(default="gpt-4o-mini", alias="OPENAI_MODEL")
    openai_temperature: Optional[float] = Field(default=None, alias="OPENAI_TEMPERATURE")
    openai_extra_headers: dict[str, str] = Field(
        default_factory=dict,
        alias="OPENAI_EXTRA_HEADERS",
    )
    llm_timeout: float = Field(default=60.0, alias="LLM_TIMEOUT")
    llm_max_retries: int = Field(default=2, alias="LLM_MAX_RETRIES")

    # --- 复杂推理模型（可选；留空则由主模型直接规划；支持 OpenAI o3-mini / DeepSeek R1 / 第三方） ---
    reasoning_model: str = Field(default="", alias="REASONING_MODEL")
    reasoning_api_key: str = Field(default="", alias="REASONING_API_KEY")
    reasoning_base_url: str = Field(default="", alias="REASONING_BASE_URL")
    reasoning_max_tokens: Optional[int] = Field(default=None, alias="REASONING_MAX_TOKENS")

    # --- 向量检索（RAG）与 Embedding 配置（默认继承主配置，也可单独指定服务商） ---
    embedding_model: str = Field(default="text-embedding-3-small", alias="EMBEDDING_MODEL")
    embedding_api_key: str = Field(default="", alias="EMBEDDING_API_KEY")
    embedding_base_url: str = Field(default="", alias="EMBEDDING_BASE_URL")
    embedding_check_ctx_length: Optional[bool] = Field(
        default=None,
        alias="EMBEDDING_CHECK_CTX_LENGTH",
    )
    chroma_persist_dir: str = Field(
        default="data/travel_vectordb",
        alias="CHROMA_PERSIST_DIR",
    )
    travel_docs_dir: str = Field(default="data/travel_docs", alias="TRAVEL_DOCS_DIR")
    rag_chunk_size: int = Field(default=500, alias="RAG_CHUNK_SIZE")
    rag_chunk_overlap: int = Field(default=80, alias="RAG_CHUNK_OVERLAP")
    rag_search_k: int = Field(default=4, alias="RAG_SEARCH_K")
    rag_batch_size: int = Field(default=10, alias="RAG_BATCH_SIZE")

    # --- MCP 服务器配置 ---
    mcp_config_path: str = Field(
        default="config/servers_config.json",
        alias="MCP_CONFIG_PATH",
    )
    mcp_tool_timeout: float = Field(default=60.0, alias="MCP_TOOL_TIMEOUT")
    mcp_max_retries: int = Field(default=2, alias="MCP_MAX_RETRIES")

    # --- Agent 执行上限 ---
    default_max_research_steps: int = Field(
        default=10,
        alias="DEFAULT_MAX_RESEARCH_STEPS",
    )

    # --- LangSmith 追踪（可选） ---
    langchain_tracing_v2: str = Field(default="false", alias="LANGCHAIN_TRACING_V2")
    langchain_api_key: str = Field(default="", alias="LANGCHAIN_API_KEY")

    @field_validator(
        "openai_temperature",
        "reasoning_max_tokens",
        "embedding_check_ctx_length",
        mode="before",
    )
    @classmethod
    def _empty_string_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("openai_extra_headers", mode="before")
    @classmethod
    def _parse_extra_headers(cls, value: Any) -> dict[str, str]:
        if value is None:
            return {}
        if isinstance(value, dict):
            return {str(k): str(v) for k, v in value.items()}
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return {}
            parsed = json.loads(text)
            if not isinstance(parsed, dict):
                raise ValueError("OPENAI_EXTRA_HEADERS 必须是 JSON 对象，例如 '{\"X-Title\":\"travel\"}'")
            return {str(k): str(v) for k, v in parsed.items()}
        raise ValueError("OPENAI_EXTRA_HEADERS 必须是字典或 JSON 对象字符串")

    def resolve_path(self, raw_path: str) -> Path:
        path = Path(raw_path)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def resolved_chroma_dir(self) -> Path:
        return self.resolve_path(self.chroma_persist_dir)

    @property
    def resolved_docs_dir(self) -> Path:
        return self.resolve_path(self.travel_docs_dir)

    @property
    def resolved_mcp_config_path(self) -> Path:
        return self.resolve_path(self.mcp_config_path)

    def _resolve_sub_endpoint(
        self,
        *,
        model: str,
        own_api_key: str,
        own_base_url: str,
    ) -> Optional[ModelEndpoint]:
        clean_model = _clean_optional_str(model)
        if not clean_model:
            return None

        clean_own_key = _clean_optional_str(own_api_key)
        clean_own_url = _normalize_base_url(own_base_url)

        api_key = clean_own_key or _clean_optional_str(self.openai_api_key)
        if clean_own_url is not None:
            base_url = clean_own_url
        elif clean_own_key:
            # 单独指定了另一套密钥但未指定 URL 时，默认走 OpenAI 官方而非误连主配置的第三方 URL
            base_url = None
        else:
            base_url = _normalize_base_url(self.openai_base_url)

        if not api_key and not base_url:
            return None

        inherited_headers = (
            dict(self.openai_extra_headers)
            if base_url == _normalize_base_url(self.openai_base_url)
            else {}
        )
        return ModelEndpoint(
            api_key=api_key,
            base_url=base_url,
            model=clean_model,
            headers=inherited_headers,
        )

    @property
    def has_chat_model(self) -> bool:
        return bool(
            _clean_optional_str(self.openai_model)
            and (_clean_optional_str(self.openai_api_key) or _normalize_base_url(self.openai_base_url))
        )

    def get_chat_endpoint(self) -> ModelEndpoint:
        if not self.has_chat_model:
            raise ValueError(
                "未配置模型密钥或第三方端点，请在 .env 中填写 OPENAI_API_KEY"
                "（使用无鉴权本地服务如 Ollama 时可仅填写 OPENAI_BASE_URL）。"
            )
        return ModelEndpoint(
            api_key=_clean_optional_str(self.openai_api_key),
            base_url=_normalize_base_url(self.openai_base_url),
            model=_clean_optional_str(self.openai_model),
            headers=dict(self.openai_extra_headers),
        )

    def get_reasoning_endpoint(self) -> Optional[ModelEndpoint]:
        return self._resolve_sub_endpoint(
            model=self.reasoning_model,
            own_api_key=self.reasoning_api_key,
            own_base_url=self.reasoning_base_url,
        )

    @property
    def has_reasoning_model(self) -> bool:
        return self.get_reasoning_endpoint() is not None

    def get_embedding_endpoint(self) -> Optional[ModelEndpoint]:
        return self._resolve_sub_endpoint(
            model=self.embedding_model,
            own_api_key=self.embedding_api_key,
            own_base_url=self.embedding_base_url,
        )

    @property
    def has_embedding_model(self) -> bool:
        return self.get_embedding_endpoint() is not None


_settings_lock = RLock()
_current_settings: Settings | None = None


def get_settings() -> Settings:
    """读取已发布配置。"""
    global _current_settings
    with _settings_lock:
        if _current_settings is None:
            _current_settings = Settings()
        return _current_settings


def read_settings() -> Settings:
    """独立读取候选，失败时不影响运行中实例。"""
    return Settings()


def publish_settings(settings: Settings) -> Settings:
    global _current_settings
    with _settings_lock:
        _current_settings = settings
        return settings


def reload_settings() -> Settings:
    return publish_settings(read_settings())


def validate_candidate(settings: Settings) -> None:
    """在建立连接之前拒绝无效的超时、端点和歧义的服务配置。"""
    import math

    for value in (settings.llm_timeout, settings.mcp_tool_timeout):
        if not math.isfinite(value) or value <= 0:
            raise ValueError("超时配置无效")
    if min(settings.llm_max_retries, settings.mcp_max_retries, settings.rag_chunk_overlap) < 0:
        raise ValueError("重试次数或分块重叠无效")
    if min(settings.default_max_research_steps, settings.rag_search_k, settings.rag_batch_size,
           settings.rag_chunk_size - settings.rag_chunk_overlap) < 1:
        raise ValueError("调研轮数或检索配置无效")

    def check_url(value: str) -> None:
        url = urlparse(value)
        if url.scheme not in {"http", "https"} or not url.hostname or url.port == 0:
            raise ValueError("服务地址无效")

    for value in (settings.openai_base_url, settings.embedding_base_url, settings.reasoning_base_url):
        if value.strip():
            check_url(value.strip())

    path = settings.resolved_mcp_config_path
    if not path.exists() and settings.mcp_config_path == Settings.model_fields["mcp_config_path"].default:
        return
    servers = json.loads(path.read_text(encoding="utf-8"))["mcp_servers"]
    if not isinstance(servers, list):
        raise ValueError("mcp_servers 必须是数组")
    names = set()
    for server in servers:
        name = server["name"].strip()
        if not name or name in names:
            raise ValueError("服务名为空或重复")
        names.add(name)
        if not isinstance(server.get("enabled", True), bool):
            raise ValueError("enabled 必须是布尔值")
        transport = server.get("transport") or ("stdio" if server.get("command") else "sse")
        if transport not in {"sse", "streamable_http", "stdio"}:
            raise ValueError("不支持的传输协议")
        if transport != "stdio" and server.get("url") and server.get("enabled", True):
            check_url(server["url"].strip())
        args = server.get("args") or []
        if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
            raise ValueError("启动参数无效")
        for field_name in ("headers", "env"):
            mapping = server.get(field_name) or {}
            if not isinstance(mapping, dict) or not all(isinstance(v, str) for v in mapping.values()):
                raise ValueError("服务配置无效")


def build_chat_model(
    settings: Optional[Settings] = None,
    *,
    temperature: Optional[float] = None,
):
    """构建主对话/工具调用模型（默认 OpenAI，支持任意 OpenAI 兼容第三方 API）。"""
    from langchain_openai import ChatOpenAI

    cfg = settings or get_settings()
    endpoint = cfg.get_chat_endpoint()

    kwargs: dict[str, Any] = {
        "model": endpoint.model,
        "api_key": endpoint.effective_api_key,
        "timeout": cfg.llm_timeout,
        "max_retries": cfg.llm_max_retries,
    }
    if endpoint.base_url:
        kwargs["base_url"] = endpoint.base_url
    if endpoint.headers:
        kwargs["default_headers"] = endpoint.headers

    effective_temp = cfg.openai_temperature if temperature is None else temperature
    if effective_temp is not None:
        kwargs["temperature"] = effective_temp

    return ChatOpenAI(**kwargs)


def build_embeddings(settings: Optional[Settings] = None):
    """构建向量模型（默认 OpenAIEmbeddings，支持第三方兼容接口并自动关闭 token ID 预分词）。"""
    from langchain_openai import OpenAIEmbeddings

    cfg = settings or get_settings()
    endpoint = cfg.get_embedding_endpoint()
    if endpoint is None:
        raise ValueError(
            "未配置 Embedding 模型，请填写 OPENAI_API_KEY（或 EMBEDDING_API_KEY / EMBEDDING_BASE_URL）并设置 EMBEDDING_MODEL。"
        )

    # 第三方兼容网关多数只接受纯文本 input，不接受 tiktoken 分词后的整数数组
    check_ctx = (
        cfg.embedding_check_ctx_length
        if cfg.embedding_check_ctx_length is not None
        else (endpoint.base_url is None)
    )

    kwargs: dict[str, Any] = {
        "model": endpoint.model,
        "api_key": endpoint.effective_api_key,
        "timeout": cfg.llm_timeout,
        "max_retries": cfg.llm_max_retries,
        "check_embedding_ctx_length": check_ctx,
    }
    if endpoint.base_url:
        kwargs["base_url"] = endpoint.base_url
    if endpoint.headers:
        kwargs["default_headers"] = endpoint.headers

    return OpenAIEmbeddings(**kwargs)
