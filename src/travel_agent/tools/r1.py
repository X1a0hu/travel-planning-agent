"""复杂行程推理规划器（支持 OpenAI 推理模型与任意 OpenAI 兼容第三方推理端点，失败优雅降级）。"""

from __future__ import annotations

import json
import logging
from datetime import date
from typing import Any, Optional

from pydantic import BaseModel, Field

from travel_agent.config import ModelEndpoint, Settings, get_settings
from travel_agent.prompts import R1_STRATEGY_PROMPT

logger = logging.getLogger(__name__)


class TravelSegment(BaseModel):
    origin: str = Field(default="", description="出发城市")
    destination: str = Field(default="", description="目的地城市")
    days: int = Field(default=0, ge=0, description="停留天数（返程段为 0）")
    date_start: str = Field(default="", description="出发日期 YYYY-MM-DD")
    is_return: bool = Field(default=False, description="是否为返程段")


class R1Strategy(BaseModel):
    travel_segments: list[TravelSegment] = Field(default_factory=list)
    budget_allocation: dict[str, float] = Field(default_factory=dict)
    research_tasks: list[str] = Field(default_factory=list)
    risk_warnings: list[str] = Field(default_factory=list)
    optimization_tips: list[str] = Field(default_factory=list)
    strategy_summary: str = Field(default="")


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """容错提取模型返回的第一个完整 JSON 对象。"""
    text = (raw_text or "").strip()
    if "```json" in text:
        start = text.find("```json") + 7
        end = text.find("```", start)
        if end != -1:
            text = text[start:end].strip()
    elif "```" in text:
        start = text.find("```") + 3
        end = text.find("```", start)
        if end != -1:
            text = text[start:end].strip()

    first_brace = text.find("{")
    if first_brace == -1:
        raise ValueError("模型输出中未找到 JSON 对象")

    depth = 0
    in_string = False
    escape = False
    for idx in range(first_brace, len(text)):
        ch = text[idx]
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[first_brace : idx + 1])

    raise ValueError("JSON 对象括号不匹配")


class ReasoningPlanner:
    """调用可选推理模型（如 OpenAI o3-mini、DeepSeek R1 或第三方兼容模型）生成多段行程战略规划。"""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        self._client = None

    def _get_client(self, endpoint: ModelEndpoint):
        if self._client is None:
            from openai import AsyncOpenAI

            kwargs: dict[str, Any] = {
                "api_key": endpoint.effective_api_key,
                "timeout": self._settings.llm_timeout,
                "max_retries": self._settings.llm_max_retries,
            }
            if endpoint.base_url:
                kwargs["base_url"] = endpoint.base_url
            if endpoint.headers:
                kwargs["default_headers"] = endpoint.headers
            self._client = AsyncOpenAI(**kwargs)
        return self._client

    async def plan(
        self,
        user_query: str,
        trip_request: dict[str, Any],
        *,
        today: Optional[date] = None,
    ) -> tuple[Optional[R1Strategy], Optional[str]]:
        """返回 (R1Strategy, warning)。未配置推理模型或调用失败时返回 (None, 原因) 以便降级。"""
        endpoint = self._settings.get_reasoning_endpoint()
        if endpoint is None:
            return None, "未启用独立推理模型（REASONING_MODEL），已由主模型直接规划。"

        current_day = (today or date.today()).isoformat()
        prompt = R1_STRATEGY_PROMPT.format(
            today=current_day,
            user_query=user_query,
            trip_request_json=json.dumps(trip_request, ensure_ascii=False, indent=2),
        )

        try:
            client = self._get_client(endpoint)
            request_kwargs: dict[str, Any] = {
                "model": endpoint.model,
                "messages": [{"role": "user", "content": prompt}],
            }
            if self._settings.reasoning_max_tokens is not None:
                request_kwargs["max_completion_tokens"] = self._settings.reasoning_max_tokens
            response = await client.chat.completions.create(**request_kwargs)
            content = response.choices[0].message.content or ""
            parsed = extract_json_object(content)
            return R1Strategy.model_validate(parsed), None
        except Exception as exc:
            logger.warning("推理模型策略规划失败，自动降级 [%s]: %s", endpoint.model, exc)
            return None, f"推理模型 {endpoint.model} 暂不可用（{type(exc).__name__}: {exc}），已降级为标准规划。"


# 保留旧类名别名，兼容既有引用
DeepSeekR1Planner = ReasoningPlanner
