"""进程内执行登记和 SSE 回放。准入锁内只做内存操作，外部 I/O 一律在锁外等待。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import OrderedDict, deque
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel, ConfigDict, Field

from travel_agent.graph import SourceSession
from travel_agent.tools import SourceRetryContext
from travel_agent.tools.policy import MAX_SECONDS
from travel_agent.web import events
from travel_agent.web.cards import TransportLink


class RequestError(Exception):
    def __init__(self, status, code, detail, **extra):
        self.status = status
        self.body = {"code": code, "detail": detail, **extra}
        super().__init__(detail)


class RetrySource(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_min_length=1, frozen=True)
    base_run_id: str
    base_result_version: str
    evidence_id: str


class ChatStreamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str | None = None
    thread_id: str | None = None
    run_id: str | None = None
    max_research_steps: int | None = Field(default=None, ge=1, le=20)
    after_seq: Any = None  # 必须区分字段缺席、null 和严格整数
    retry_source: RetrySource | None = None


@dataclass
class Run:
    key: tuple[str, str]
    message: str
    steps: int
    retry: RetrySource | None
    generation: int
    progress: float
    seq: int = 0
    frames: deque[bytes] = field(default_factory=deque)
    seen: set[bytes] = field(default_factory=set)
    updated: asyncio.Event = field(default_factory=asyncio.Event)
    terminal: str | None = None
    version: str | None = None
    retry_context: SourceRetryContext | None = field(default=None, repr=False)
    transport_links: tuple[TransportLink, ...] = field(default=(), repr=False)
    comparison: dict = field(default_factory=dict)
    task: asyncio.Task | None = None
    watchdog: asyncio.Task | None = None

    @property
    def floor(self):
        return self.seq - len(self.frames)

    async def subscribe(self, cursor, heartbeat):
        while True:
            if cursor < self.floor:
                return  # 慢订阅存在缺口，结束流，恢复请求明确返回 410
            if cursor < self.seq:
                frame = self.frames[cursor - self.floor]
                cursor += 1
                yield frame
            elif self.terminal:
                return
            else:
                self.updated.clear()
                try:
                    await asyncio.wait_for(self.updated.wait(), heartbeat)
                except TimeoutError:
                    yield b": keep-alive\n\n"


_writer: ContextVar[Run | None] = ContextVar("travel_writer", default=None)


class RuntimeSaver(MemorySaver):
    """图的子任务继承执行上下文。终态后即使忽略取消也不能再写检查点。"""

    @staticmethod
    def _check(config):
        run = _writer.get()
        if run and (run.terminal or run.retry or config["configurable"]["thread_id"] != run.key[0]):
            raise asyncio.CancelledError

    def put(self, config, *args, **kwargs):
        self._check(config)
        return super().put(config, *args, **kwargs)

    def put_writes(self, config, *args, **kwargs):
        self._check(config)
        return super().put_writes(config, *args, **kwargs)


class Registry:
    def __init__(self, runtime, *, clock=time.monotonic, stall=120, heartbeat=15,
                 ttl=900, max_completed=64, max_bytes=16 * 1024 * 1024):
        self.runtime = runtime
        self.clock, self.stall, self.heartbeat = clock, stall, heartbeat
        self.ttl, self.max_completed, self.max_bytes = ttl, max_completed, max_bytes
        self.lock = asyncio.Lock()
        self.runs: dict[tuple[str, str], Run] = {}
        self.completed = OrderedDict()
        self.size = 0
        self.active: dict[str, Run] = {}
        self.versions: dict[str, str] = {}
        self.generations: dict[str, int] = {}
        self.resetting = set()
        self.cleaning = set()
        self.workers = {}

    def _drop(self, key):
        run = self.runs.pop(key)
        run.retry_context = None
        run.transport_links = ()
        self.size -= sum(map(len, run.frames))
        self.completed.pop(key, None)
        # 已准入的重查持有独立副本。淘汰历史帧不改变其版本比较结果。
        active = self.active.get(key[0])
        if (run.version and self.versions.get(key[0]) == run.version
                and not (active and active.retry)):
            self.versions.pop(key[0])

    def _trim(self):
        while self.completed:
            key, stamp = next(iter(self.completed.items()))
            if (len(self.completed) <= self.max_completed and self.size <= self.max_bytes
                    and self.clock() - stamp < self.ttl):
                break
            self._drop(key)
        # 活跃记录即使被截断也保留执行身份和最高序号。
        if self.size > self.max_bytes:
            for run in self.active.values():
                while run.frames and self.size > self.max_bytes:
                    self.size -= len(run.frames.popleft())

    def _target(self, thread, request):
        base = self.runs.get((thread, request.base_run_id))
        if not base or base.terminal != "done":
            raise RequestError(410, "RESULT_EXPIRED", "原结果已失效")
        if base.version != request.base_result_version or self.versions.get(thread) != base.version:
            raise RequestError(409, "STALE_RESULT", "行程已更新，请使用当前结果")
        # 反序列化创建独立工作副本，历史帧不可变。
        data = json.loads(base.frames[-1].split(b"data: ", 1)[1])
        data.update(base.comparison)
        target = next((i for i in data["sources"]["items"] if i["evidence_id"] == request.evidence_id), None)
        if not target or not events.retryable(target):
            raise RequestError(422, "SOURCE_NOT_RETRYABLE", "该来源不可重查")
        if self.runtime.retry_source is None and base.retry_context is None:
            raise RequestError(410, "RESULT_EXPIRED", "原查询上下文已失效")
        return data, target, base.retry_context, list(base.transport_links)

    async def open(self, body: ChatStreamRequest):
        async with self.lock:
            thread = (body.thread_id or "").strip()
            if thread in self.resetting:
                raise RequestError(409, "THREAD_RESETTING", "会话正在重置")
            rid = (body.run_id or "").strip()
            fields = body.model_fields_set
            resume = "after_seq" in fields
            cursor = body.after_seq if resume else 0
            message = (body.message or "").strip()
            if resume:
                if not thread or not rid or "retry_source" in fields:
                    raise RequestError(422, "INVALID_RESUME", "恢复须提供原会话和执行编号，不能同时重查")
                if type(cursor) is not int or cursor < 0:
                    raise RequestError(422, "INVALID_CURSOR", "游标必须是非负整数")
            else:
                if not body.message:
                    raise RequestError(422, "INVALID_MESSAGE", "缺少消息")
                if not message:
                    raise RequestError(400, "INVALID_MESSAGE", "输入内容不能为空。")
                if "retry_source" in fields and (not thread or not rid or not body.retry_source):
                    raise RequestError(422, "INVALID_RETRY", "重查须提供会话、执行编号和原证据")
                if ("thread_id" in fields and not thread) or ("run_id" in fields and not rid):
                    raise RequestError(422, "INVALID_ID", "编号不能为空")
                thread, rid = thread or str(uuid4()), rid or str(uuid4())
            key = thread, rid
            self._trim()
            run = self.runs.get(key)
            if run:
                if cursor > run.seq:
                    raise RequestError(422, "INVALID_CURSOR", "游标超过最新事件")
                if (("message" in fields and message != run.message)
                        or (body.max_research_steps is not None and body.max_research_steps != run.steps)
                        or (not resume and body.retry_source != run.retry)):
                    raise RequestError(409, "RUN_CONFLICT", "执行编号已绑定其他输入")
                if cursor < run.floor:
                    raise RequestError(410, "RUN_EXPIRED", "所需事件已过期")
                return run.subscribe(cursor, self.heartbeat)
            if resume:
                raise RequestError(410, "RUN_EXPIRED", "执行记录已过期")
            if thread in self.active:
                raise RequestError(409, "THREAD_BUSY", "该会话已有任务在执行")
            context = self._target(thread, body.retry_source) if body.retry_source else None
            rt = self.runtime
            if rt.graph is None:
                raise RequestError(503, "MODEL_NOT_CONFIGURED", "模型尚未配置，请检查设置并重载配置。",
                                   action="open_settings")
            steps = body.max_research_steps or rt.settings.default_max_research_steps
            run = Run(key, message, steps, body.retry_source, self.generations.get(thread, 0), self.clock())
            self.runs[key] = self.active[thread] = run
            lease = rt.acquire()
            deadline = asyncio.get_running_loop().time() + MAX_SECONDS if context else None
            run.task = asyncio.create_task(self._execute(run, lease, context, deadline))
            self.workers[run.task] = thread

            def release(task):
                self.workers.pop(task, None)
                rt.release(lease)

            run.task.add_done_callback(release)
            run.watchdog = asyncio.create_task(self._watch(run))
            return run.subscribe(0, self.heartbeat)

    def _live(self, run):
        thread = run.key[0]
        return (not run.terminal and thread not in self.resetting
                and run.generation == self.generations.get(thread, 0)
                and self.active.get(thread) is run)

    def _record(self, run, event, data, *, retry_context=None, transport_links=()):
        """调用者须持有准入锁。先序列化，再一次性发布版本、帧和终态。"""
        if run.terminal:
            return
        thread, rid = run.key
        payload = dict(data, thread_id=thread, run_id=rid, seq=run.seq + 1)
        if event == "done":
            # 公开 DoneData 不含引擎内部的费用比较参数，随原执行一起淘汰。
            comparison = {k: payload.pop(k) for k in ("savings", "savings_items") if k in payload}
            payload["result_version"] = uuid4().hex
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        frame = f"id: {run.seq + 1}\nevent: {event}\ndata: {encoded}\n\n".encode()
        run.frames.append(frame)
        self.size += len(frame)
        run.seq += 1
        run.progress = self.clock()
        if event in ("done", "error"):
            if event == "done":
                run.comparison = comparison
                # 私有快照和此 (thread_id, run_id) 的唯一结果版本同时发布，永不写入帧。
                run.retry_context = retry_context
                run.transport_links = tuple(transport_links)
                self.versions[thread] = run.version = payload["result_version"]
            elif run.retry and (thread, run.retry.base_run_id) not in self.runs:
                if self.versions.get(thread) == run.retry.base_result_version:
                    self.versions.pop(thread)
            run.terminal = event
            self.completed[run.key] = run.progress
            self.active.pop(thread, None)
            run.seen.clear()
            if run.watchdog is not asyncio.current_task():
                run.watchdog.cancel()
        run.updated.set()
        self._trim()

    def _error(self, run, code, retryable=False, fields=None, message=None):
        messages = {"THREAD_RESET": "会话已重置", "RUN_STALLED": "执行长时间没有进展",
                    "STALE_RESULT": "行程已更新", "TIMEOUT": "来源查询超时",
                    "INVALID_ITINERARY": "生成的行程未通过校验",
                    "BUDGET_UNPROVEN": "无法按原费用范围证明预算降低，未保存本次调整。"}
        data = {"code": code, "error": messages.get(code, "来源重查失败" if run.retry else "行程规划失败")}
        if isinstance(message, str) and message.strip():
            # 引擎的校验提示后可能附有未核实的模型原文。
            data["error"] = message.strip().splitlines()[0]
        if isinstance(fields, list) and all(isinstance(f, str) and f.strip() for f in fields):
            data["fields"] = fields
        if run.retry:
            data.update(evidence_id=run.retry.evidence_id, retryable=retryable and code in events.TRANSIENT)
        self._record(run, "error", data)

    async def _publish(self, run, name, data, *, retry_context=None, session=None, transport_links=()):
        if name == "done":
            name, data = events.validate_done(data, retry=run.retry is not None)
            if name == "done" and session is not None and self.runtime.retry_source is None:
                retry_context = events.capture_context(session, data)
            elif name == "done" and retry_context and not any(map(events.retryable, data["sources"]["items"])):
                # 其他失败项仍可沿用原快照，已成功的槽位由 _target 拒绝。
                retry_context = None
        async with self.lock:
            if not self._live(run):
                return False
            if self.clock() - run.progress >= self.stall:
                self._error(run, "RUN_STALLED")
            elif run.retry and self.versions.get(run.key[0]) != run.retry.base_result_version:
                self._error(run, "STALE_RESULT")
            elif name == "done":
                self._record(run, name, data, retry_context=retry_context, transport_links=transport_links)
            elif name == "error":
                code = data.get("code")
                allowed = events.SOURCE_ERRORS | {"INVALID_ITINERARY", "INCOMPLETE_RESULT", "BUDGET_UNPROVEN"}
                if not isinstance(code, str) or code not in allowed:
                    code = "PLANNING_FAILED"
                self._error(run, code, data.get("retryable") is True, data.get("fields"),
                            data.get("error") if not run.retry else None)
            elif name in events.PROGRESS:
                clean = {k: v for k, v in data.items() if k not in ("seq", "run_id", "thread_id")}
                token = hashlib.sha256(json.dumps([name, clean], sort_keys=True).encode()).digest()
                if token not in run.seen:
                    self._record(run, name, clean)
                    run.seen.add(token)
            return not run.terminal

    async def _execute(self, run, lease, context, deadline):
        token = _writer.set(run)
        try:
            session = None
            retry_context = None
            if context:
                base, target, retry_context, transport_links = context
                stream = events.retry(lease, self.runtime.retry_source, base, target, retry_context,
                                      outer_deadline=deadline, transport_links=transport_links)
            else:
                session = SourceSession()
                transport_links = []
                stream = events.plan(
                    lease.graph, run.message, run.key[0], run.steps, self.runtime.event_stream,
                    source_session=session, transport_links=transport_links,
                )
            async for name, data in stream:
                if name == "done":
                    await self._publish(run, name, data, retry_context=retry_context, session=session,
                                        transport_links=transport_links)
                    return
                if not await self._publish(run, name, data):
                    return
            await self._publish(run, "error", {"code": "INCOMPLETE_RESULT"})
        except asyncio.CancelledError:
            await self._publish(run, "error", {"code": "CANCELLED"})
            raise
        except TimeoutError:
            await self._publish(run, "error", {"code": "TIMEOUT", "retryable": True})
        except Exception as exc:
            await self._publish(run, "error", {"code": getattr(exc, "code", "INVALID_RESPONSE")})
        finally:
            _writer.reset(token)

    async def _watch(self, run):
        while True:
            async with self.lock:
                if not self._live(run):
                    return
                left = self.stall - (self.clock() - run.progress)
                if left <= 0:
                    self._error(run, "RUN_STALLED")
                    run.task.cancel()
                    return
            await asyncio.sleep(left)

    async def reset(self, thread):
        async with self.lock:
            if thread in self.cleaning:
                raise RequestError(409, "THREAD_RESETTING", "会话正在重置")
            self.cleaning.add(thread)
            self.resetting.add(thread)
            self.generations[thread] = self.generations.get(thread, 0) + 1
            if run := self.active.get(thread):
                self._error(run, "THREAD_RESET")
            workers = [task for task, owner in self.workers.items() if owner == thread]
            for task in workers:
                task.cancel()
        try:
            await asyncio.gather(*workers, return_exceptions=True)
            await self.runtime.saver.adelete_thread(thread)
            async with self.lock:
                for key in list(self.runs):
                    if key[0] == thread:
                        self._drop(key)
                self.versions.pop(thread, None)
                self.resetting.remove(thread)
        except Exception as exc:
            raise RequestError(503, "RESET_FAILED", "清理失败，请重新重置会话") from exc
        finally:
            self.cleaning.discard(thread)

    async def shutdown(self):
        async with self.lock:
            for run in list(self.active.values()):
                self._error(run, "SERVER_SHUTDOWN")
            tasks = list(self.workers)
            for task in tasks:
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
