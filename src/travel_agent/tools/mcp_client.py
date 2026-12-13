"""基于官方 MCP Python SDK 的异步客户端管理器。

特性：
- 支持 sse、streamable_http、stdio 三种传输方式
- 完整记录每台服务器连接状态（connected / unconfigured / disabled / failed），不再静默吞错
- 内置并发安全初始化、单次调用超时保护与瞬态网络错误指数退避重试
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional

from travel_agent.config import Settings, get_settings
from travel_agent.tools.policy import MAX_SECONDS, SourceFailure, bounded, classify, remaining, retry, retry_seconds

logger = logging.getLogger(__name__)
STATUS_LABELS = {"connected": "已连接", "unconfigured": "未配置", "disabled": "已禁用", "failed": "连接失败"}

# 避免本地 VPN 代理干扰常见托管 MCP SSE 服务
_NO_PROXY_DOMAINS = (
    "modelscope.net",
    ".modelscope.net",
    "api-inference.modelscope.net",
    "mcp.amap.com",
)


@dataclass
class ServerConfig:
    name: str
    transport: Literal["sse", "streamable_http", "stdio"] = "sse"
    url: str = ""
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    description: str = ""


@dataclass
class ServerStatus:
    name: str
    transport: str
    status: Literal["connected", "unconfigured", "disabled", "failed"]
    tools: list[str] = field(default_factory=list)
    error: Optional[str] = None
    code: Optional[str] = None


def _ensure_no_proxy() -> None:
    current = os.environ.get("NO_PROXY", "")
    parts = [p.strip() for p in current.split(",") if p.strip()]
    changed = False
    for domain in _NO_PROXY_DOMAINS:
        if domain not in parts:
            parts.append(domain)
            changed = True
    if changed:
        os.environ["NO_PROXY"] = ",".join(parts)


def _extract_tool_result_text(result: Any) -> str:
    """将 MCP CallToolResult 统一转换为可读字符串。"""
    if hasattr(result, "content"):
        content = result.content
        if isinstance(content, list):
            chunks: list[str] = []
            for item in content:
                if hasattr(item, "text") and item.text is not None:
                    chunks.append(str(item.text))
                elif isinstance(item, dict) and "text" in item:
                    chunks.append(str(item["text"]))
                else:
                    chunks.append(str(item))
            return "\n".join(chunks)
        if isinstance(content, str):
            return content
        return json.dumps(content, ensure_ascii=False, default=str)

    if isinstance(result, str):
        return result
    return json.dumps(result, ensure_ascii=False, default=str)


class MCPManager:
    """统一管理全部 MCP 服务器会话生命周期与工具调用。"""

    def __init__(
        self,
        config_path: Optional[str | Path] = None,
        settings: Optional[Settings] = None,
    ) -> None:
        self._settings = settings or get_settings()
        self.config_path = Path(config_path) if config_path else self._settings.resolved_mcp_config_path
        self._sessions: dict[str, Any] = {}
        self._statuses: dict[str, ServerStatus] = {}
        self._owners: list[asyncio.Task] = []
        self._stop = asyncio.Event()
        self._initialized = False
        self._init_lock = asyncio.Lock()

    def load_configs(self) -> list[ServerConfig]:
        """读取 servers_config.json 配置列表。"""
        if not self.config_path.exists():
            logger.warning("MCP 配置文件不存在: %s", self.config_path)
            return []

        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        configs: list[ServerConfig] = []
        if not isinstance(raw, dict) or not isinstance(raw.get("mcp_servers"), list):
            raise ValueError("mcp_servers 必须为数组")
        seen = set()
        for item in raw["mcp_servers"]:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                raise ValueError("MCP 服务必须命名")
            name = str(item.get("name", "")).strip()
            if not name or name in seen:
                raise ValueError("MCP 服务名为空或重复")
            seen.add(name)
            if not isinstance(item.get("enabled", True), bool):
                raise ValueError("MCP enabled 必须为布尔值")
            for key, kind in (("url", str), ("command", str), ("args", list), ("env", dict), ("headers", dict)):
                value = item.get(key)
                if value is not None and not isinstance(value, kind):
                    raise ValueError(f"MCP {key} 类型错误")
                strings = value.values() if isinstance(value, dict) else value
                if isinstance(value, (list, dict)) and not all(isinstance(v, str) for v in strings):
                    raise ValueError(f"MCP {key} 必须使用字符串")
            transport = item.get("transport") or ("stdio" if item.get("command") else "sse")
            if transport not in ("sse", "streamable_http", "stdio"):
                raise ValueError("未知 MCP 传输类型")
            configs.append(
                ServerConfig(
                    name=name,
                    transport=transport,
                    url=str(item.get("url", "") or "").strip(),
                    command=str(item.get("command", "") or "").strip(),
                    args=list(item.get("args", []) or []),
                    env=dict(item.get("env", {}) or {}),
                    headers=dict(item.get("headers", {}) or {}),
                    enabled=bool(item.get("enabled", True)),
                    description=str(item.get("description", "") or ""),
                )
            )
        return configs

    async def initialize(self) -> dict[str, ServerStatus]:
        """幂等地初始化全部已配置的 MCP 服务器连接。"""
        async with self._init_lock:
            if self._initialized:
                return dict(self._statuses)

            _ensure_no_proxy()
            configs = self.load_configs()
            ready_events = []

            for cfg in configs:
                if not cfg.enabled:
                    self._statuses[cfg.name] = ServerStatus(
                        name=cfg.name,
                        transport=cfg.transport,
                        status="disabled",
                        error="已在 servers_config.json 中禁用",
                    )
                    continue

                if cfg.transport in ("sse", "streamable_http") and not cfg.url:
                    self._statuses[cfg.name] = ServerStatus(
                        name=cfg.name,
                        transport=cfg.transport,
                        status="unconfigured",
                        error="未配置服务器 URL",
                    )
                    continue

                if cfg.transport == "stdio" and not cfg.command:
                    self._statuses[cfg.name] = ServerStatus(
                        name=cfg.name,
                        transport=cfg.transport,
                        status="unconfigured",
                        error="未配置 stdio 启动命令",
                    )
                    continue

                ready = asyncio.Event()
                ready_events.append(ready)
                self._owners.append(asyncio.create_task(self._serve_connection(cfg, ready)))

            try:
                await asyncio.gather(*(event.wait() for event in ready_events))
            except asyncio.CancelledError:
                for owner in self._owners:
                    owner.cancel()
                await asyncio.gather(*self._owners, return_exceptions=True)
                self._owners.clear()
                self._statuses.clear()
                raise
            self._initialized = True
            return dict(self._statuses)

    async def _serve_connection(self, cfg: ServerConfig, ready: asyncio.Event) -> None:
        """AnyIO 传输必须在同一个任务内进入和退出。每台服务独占一个生命周期任务。"""
        try:
            async with AsyncExitStack() as stack:
                async with asyncio.timeout(min(MAX_SECONDS, self._settings.mcp_tool_timeout)):
                    client = await self._open_client(cfg, stack)
                    names = await self._tool_names(client)
                remaining()
                self._sessions[cfg.name] = client
                self._statuses[cfg.name] = ServerStatus(cfg.name, cfg.transport, "connected", names)
                ready.set()
                await self._stop.wait()
        except Exception as exc:
            failure = classify(exc)
            logger.warning("MCP 服务器连接失败 [%s]: %s", cfg.name, failure.code)
            self._statuses[cfg.name] = ServerStatus(cfg.name, cfg.transport, "failed",
                                                    error=str(failure), code=failure.code)
        finally:
            self._sessions.pop(cfg.name, None)
            ready.set()

    async def _open_client(self, cfg, stack):
        from mcp import Client, StdioServerParameters

        timeout = self._settings.mcp_tool_timeout
        if cfg.transport == "sse":
            from mcp.client.sse import sse_client

            transport = sse_client(cfg.url, headers=cfg.headers, timeout=timeout)
        elif cfg.transport == "streamable_http":
            import httpx2
            from mcp.client.streamable_http import streamable_http_client

            http = await stack.enter_async_context(httpx2.AsyncClient(headers=cfg.headers, timeout=timeout))
            transport = streamable_http_client(cfg.url, http_client=http)
        elif cfg.transport == "stdio":
            transport = StdioServerParameters(command=cfg.command, args=cfg.args, env=cfg.env or None)
        else:
            raise ValueError(f"不支持的 MCP 传输协议: {cfg.transport}")
        return await stack.enter_async_context(Client(transport, read_timeout_seconds=timeout))

    @staticmethod
    async def _tool_names(client):
        names = []
        cursors = set()
        cursor = None
        while True:
            page = await client.list_tools(cursor=cursor)
            names.extend(tool.name for tool in page.tools)
            cursor = page.next_cursor
            if not cursor:
                return names
            if cursor in cursors:
                raise SourceFailure("INVALID_RESPONSE")
            cursors.add(cursor)

    def get_statuses(self) -> dict[str, ServerStatus]:
        return dict(self._statuses)

    def is_connected(self, server_name: str) -> bool:
        return server_name in self._sessions

    async def list_tools(self, server_name: str) -> list[str]:
        """返回指定服务器的工具名称列表（统一返回 list[str]）。"""
        if not self._initialized:
            await self.initialize()

        session = self._sessions.get(server_name)
        if session is None:
            return []

        try:
            tool_names = await asyncio.wait_for(
                self._tool_names(session),
                timeout=min(20.0, self._settings.mcp_tool_timeout),
            )
            if server_name in self._statuses:
                self._statuses[server_name].tools = tool_names
            return tool_names
        except Exception as exc:
            logger.warning("获取工具列表失败 [%s]: %s", server_name, classify(exc).code)
            return []

    async def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: Optional[dict[str, Any]] = None,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
    ) -> str:
        """调用指定 MCP 服务器工具，内置超时保护、重试与结构化错误返回。"""
        seconds = self._settings.mcp_tool_timeout if timeout is None else timeout
        retries = self._settings.mcp_max_retries if max_retries is None else max_retries
        if (
            not isinstance(server_name, str) or not server_name.strip()
            or not isinstance(tool_name, str) or not tool_name.strip()
            or (arguments is not None and not isinstance(arguments, dict))
            or type(retries) is not int or retries < 0
            or type(seconds) not in (int, float) or not math.isfinite(seconds)
        ):
            return SourceFailure("INVALID_ARGUMENT").json()
        payload = {k: v for k, v in (arguments or {}).items() if v is not None}

        try:
            json.dumps(payload, allow_nan=False)
        except (TypeError, ValueError):
            return SourceFailure("INVALID_ARGUMENT").json()

        async def invoke():
            if not self._initialized:
                await self.initialize()
            remaining()
            session = self._sessions.get(server_name)
            if session is None:
                state = self._statuses.get(server_name)
                status = state.status if state else "unconfigured"
                code = {"unconfigured": "NOT_CONFIGURED", "disabled": "DISABLED"}.get(status)
                failure = SourceFailure(code or (state and state.code) or "UNAVAILABLE")
                return failure.json(status=status, server=server_name, tool=tool_name)

            async def attempt():
                result = await session.call_tool(tool_name, arguments=payload)
                text = _extract_tool_result_text(result)
                try:
                    body = json.loads(text)
                except ValueError:
                    body = None
                if isinstance(body, dict) and (body.get("ok") is False or body.get("error")):
                    raise SourceFailure(body.get("code"), retryable=body.get("retryable", True),
                                        retry_after=retry_seconds(body.get("retry_after")))
                if getattr(result, "is_error", False) or getattr(result, "isError", False):
                    raise SourceFailure("INVALID_RESPONSE")
                if text.lstrip().startswith("{") and body is None:
                    raise SourceFailure("INVALID_RESPONSE")
                if text.strip() in ("", "[]", "{}", "null") or body == [] or body == {}:
                    raise SourceFailure("EMPTY_RESULT")
                return text

            return await retry(attempt, retries)

        try:
            return await bounded(invoke, seconds)
        except Exception as exc:
            return classify(exc).json(server=server_name, tool=tool_name)

    async def aclose(self) -> None:
        """安全释放所有 MCP 连接资源。"""
        async with self._init_lock:
            self._stop.set()
            await asyncio.gather(*self._owners, return_exceptions=True)
            self._owners.clear()
            self._stop = asyncio.Event()
            self._sessions.clear()
            self._statuses.clear()
            self._initialized = False

    async def __aenter__(self) -> MCPManager:
        await self.initialize()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()
