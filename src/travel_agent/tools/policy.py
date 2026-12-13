"""One monotonic budget per logical tool invocation, inherited by concurrent subqueries."""

from __future__ import annotations

import asyncio
import json
import math
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import wraps

import httpx2

MAX_SECONDS = 95.0
_deadline = ContextVar("source_deadline", default=math.inf)
MESSAGES = {
    "INVALID_ARGUMENT": "查询参数无效",
    "NOT_CONFIGURED": "来源未配置",
    "DISABLED": "来源已禁用",
    "AUTH_FAILED": "来源鉴权失败",
    "EMPTY_RESULT": "没有匹配的结果",
    "INVALID_RESPONSE": "来源返回格式异常",
    "DATE_OUT_OF_RANGE": "日期超出查询范围",
    "TIMEOUT": "来源查询超时",
    "NETWORK_ERROR": "网络连接失败",
    "RATE_LIMITED": "来源请求受限",
    "UNAVAILABLE": "来源暂不可用",
}
TRANSIENT = {"TIMEOUT", "NETWORK_ERROR", "RATE_LIMITED", "UNAVAILABLE"}


class SourceFailure(Exception):
    def __init__(self, code, *, retryable=True, retry_after=None):
        self.code = code if isinstance(code, str) and code in MESSAGES else "INVALID_RESPONSE"
        self.retryable = self.code in TRANSIENT and retryable is True
        self.retry_after = retry_after
        super().__init__(MESSAGES[self.code])

    def detail(self):
        return dict(code=self.code, message=str(self), retryable=self.retryable)

    def json(self, **extra):
        return json.dumps(dict(ok=False, error=str(self), code=self.code, retryable=self.retryable,
                               retry_after=self.retry_after, **extra), ensure_ascii=False)


def retry_seconds(value):
    if value is None:
        return None
    try:
        seconds = float(value)
        return seconds if math.isfinite(seconds) and seconds >= 0 else None
    except (TypeError, ValueError):
        try:
            until = parsedate_to_datetime(str(value))
            return max(0.0, (until - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def classify(exc: Exception) -> SourceFailure:
    if isinstance(exc, SourceFailure):
        return exc
    if isinstance(exc, ExceptionGroup):
        return classify(exc.exceptions[0])
    response = getattr(exc, "response", None)
    if response is not None:
        status = response.status_code
        code = {401: "AUTH_FAILED", 403: "AUTH_FAILED", 408: "TIMEOUT", 429: "RATE_LIMITED",
                500: "UNAVAILABLE", 502: "UNAVAILABLE", 503: "UNAVAILABLE", 504: "TIMEOUT"}
        return SourceFailure(code.get(status, "INVALID_ARGUMENT" if 400 <= status < 500 else "INVALID_RESPONSE"),
                             retry_after=retry_seconds(response.headers.get("Retry-After")))
    if isinstance(exc, (TimeoutError, httpx2.TimeoutException)):
        return SourceFailure("TIMEOUT")
    if isinstance(exc, (OSError, httpx2.TransportError)):
        return SourceFailure("NETWORK_ERROR")
    return SourceFailure("INVALID_RESPONSE")


def remaining() -> float:
    task = asyncio.current_task()
    if task and task.cancelling():
        raise asyncio.CancelledError
    left = _deadline.get() - time.monotonic()
    if left <= 0:
        raise SourceFailure("TIMEOUT")
    return min(left, MAX_SECONDS)


def _consume(task):
    if not task.cancelled():
        task.exception()


async def bounded(operation, seconds=MAX_SECONDS):
    """Pass a factory to avoid starting work after expiry. Discard any late return."""
    end = min(_deadline.get(), time.monotonic() + min(seconds, MAX_SECONDS))
    token = _deadline.set(end)
    try:
        remaining()
        task = asyncio.create_task(operation())
        try:
            done, _ = await asyncio.wait([task], timeout=remaining())
            if not done:
                raise SourceFailure("TIMEOUT")
            remaining()
            return task.result()
        finally:
            if not task.done():
                task.cancel()
            task.add_done_callback(_consume)
    finally:
        _deadline.reset(token)


async def retry(operation, retries):
    for attempt in range(max(0, retries) + 1):
        remaining()
        try:
            return await operation()
        except Exception as exc:
            failure = classify(exc)
            delay = failure.retry_after if failure.retry_after is not None else min(2 ** min(attempt, 4), 10)
            if not failure.retryable or attempt >= retries or delay >= remaining():
                raise failure from None
            await asyncio.sleep(delay)


def timed_tool(operation):
    @wraps(operation)
    async def wrapper(*args, **kwargs):
        try:
            for key, value in kwargs.items():
                if isinstance(value, str) and not value.strip():
                    if key == "city" and operation.__name__ == "gaode_poi_search":
                        continue
                    raise SourceFailure("INVALID_ARGUMENT")
            return await bounded(lambda: operation(*args, **kwargs))
        except Exception as exc:
            return classify(exc).json()
    return wrapper
