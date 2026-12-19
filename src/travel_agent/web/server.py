"""FastAPI Web 服务：托管定制极简工作台前端，并通过 SSE 实时推送 LangGraph 执行轨迹。"""

from __future__ import annotations

import argparse
import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from travel_agent.config import Settings, get_settings, read_settings, publish_settings, validate_candidate
from travel_agent.graph import build_travel_graph
from travel_agent.tools import MCPManager, TravelRAG
from travel_agent.tools.mcp_client import STATUS_LABELS
from travel_agent.web.runs import ChatStreamRequest, Registry, RequestError, RuntimeSaver

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"


class ResetThreadRequest(BaseModel):
    thread_id: str = Field(min_length=1, pattern=r"\S")


@dataclass
class Generation:
    settings: Settings
    manager: MCPManager
    rag: TravelRAG
    graph: Any
    version: int
    users: int = 0


def _kb_identity(settings):
    return (settings.resolved_docs_dir, settings.resolved_chroma_dir,
            settings.get_embedding_endpoint(), settings.embedding_check_ctx_length,
            settings.rag_chunk_size, settings.rag_chunk_overlap,
            settings.rag_search_k, settings.rag_batch_size)


def _candidate_rag(old, settings):
    if _kb_identity(old.settings) == _kb_identity(settings):
        return old.rag
    new = TravelRAG(settings=settings)
    # TravelRAG 目前没有导出接口。只复制可证明兼容的上传索引和只读本地文档。
    # 不向新端点重新发送用户文件，也不在发布前重写原向量库。
    if not hasattr(old.rag, "_uploaded_files"):
        raise ValueError("无法确认上传记录")
    if old.rag._uploaded_files:
        previous = old.settings
        if previous.get_embedding_endpoint() != settings.get_embedding_endpoint():
            raise ValueError("无法迁移至不同的向量模型")
        if settings.has_embedding_model:
            if previous.resolved_chroma_dir != settings.resolved_chroma_dir:
                raise ValueError("无法迁移至不同的向量库")
            if not set(old.rag.get_stats()["sources"]).issubset(new.get_stats()["sources"]):
                raise ValueError("向量库内容不完整")
        else:
            new._uploaded_fallback_docs = list(old.rag._uploaded_fallback_docs)
        new._uploaded_files = set(old.rag._uploaded_files)
    return new


async def _close(manager):
    try:
        await manager.aclose()
    except Exception:
        logger.warning("MCP 连接释放失败")


class AppRuntime:
    """每个执行只使用准入时取得的实例。上传和候选构建串行，读取和规划可继续。"""

    def __init__(self, *, settings=None, manager=None, rag=None, saver=None, graph=None,
                 auto_build=True, event_stream=None, retry_source=None):
        self._injected_graph = graph
        self._auto_build = auto_build
        settings = settings or get_settings()
        self.current = Generation(settings, manager or MCPManager(settings=settings),
                                  rag or TravelRAG(settings=settings), graph, 1)
        self.saver = saver if saver is not None else getattr(graph, "checkpointer", None) or RuntimeSaver()
        self._lock = asyncio.Lock()
        self._started = False
        self._closing = set()
        self.event_stream = event_stream
        self.retry_source = retry_source
        self.registry = Registry(self)

    @property
    def settings(self):
        return self.current.settings

    @property
    def manager(self):
        return self.current.manager

    @property
    def rag(self):
        return self.current.rag

    @property
    def graph(self):
        return self.current.graph

    def acquire(self):
        self.current.users += 1
        return self.current

    def release(self, gen):
        gen.users -= 1
        if not gen.users and gen is not self.current:
            task = asyncio.create_task(_close(gen.manager))
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)

    def _build(self, gen):
        if self._injected_graph is not None:
            return self._injected_graph
        if self._auto_build and gen.settings.has_chat_model:
            return build_travel_graph(mcp_manager=gen.manager, rag=gen.rag,
                                      checkpointer=self.saver, settings=gen.settings)
        return None

    async def startup(self):
        async with self._lock:
            if self._started:
                return
            try:
                await self.manager.initialize()
                self.current.graph = self._build(self.current)
                self._started = True
            except BaseException:
                await _close(self.manager)
                raise

    async def shutdown(self):
        async with self._lock:
            await self.registry.shutdown()
            await asyncio.gather(*self._closing)
            await _close(self.manager)
            self._started = False

    async def upload(self, payload):
        async with self._lock:
            rag = self.rag
            work = asyncio.create_task(asyncio.to_thread(rag.ingest_uploaded_files, payload))
            try:
                result = await asyncio.shield(work)
            except asyncio.CancelledError:
                await work
                raise
            return {"ok": True, "result": result, "kb": await asyncio.to_thread(rag.get_stats)}

    async def reload(self):
        async with self._lock:
            old = self.current
            manager = None
            try:
                settings = await asyncio.to_thread(read_settings)
                await asyncio.to_thread(validate_candidate, settings)
                if old.settings.has_chat_model and not settings.has_chat_model:
                    raise ValueError("模型配置缺失")
                manager = MCPManager(settings=settings)
                await manager.initialize()
                rag = await asyncio.to_thread(_candidate_rag, old, settings)
                new = Generation(settings, manager, rag, None, old.version + 1)
                new.graph = await asyncio.to_thread(self._build, new)
                if old.graph is not None and new.graph is None:
                    raise ValueError("图初始化失败")
                kb = await asyncio.to_thread(rag.get_stats)
                statuses = manager.get_statuses()
                for name, before in old.manager.get_statuses().items():
                    if before.status != "connected":
                        continue
                    after = statuses.get(name)
                    if after and after.status == "disabled":
                        continue
                    if (not after or after.status != "connected"
                            or not set(before.tools).issubset(after.tools)):
                        raise ValueError("原连接已退化")
                payload = self._status(new, kb)
            except BaseException as exc:
                if manager is not None and manager is not old.manager:
                    await _close(manager)
                if not isinstance(exc, Exception):
                    raise
                raise RequestError(503, "RELOAD_FAILED", "配置重载失败，已保留原运行实例。") from exc

            # 无 await 的发布区间，执行登记和检查点始终归进程持有。
            publish_settings(settings)
            self.current = new
            self._started = True
            if old.users == 0:
                await _close(old.manager)
            return payload

    def get_status_payload(self):
        gen = self.current
        return self._status(gen, gen.rag.get_stats())

    @staticmethod
    def _status(gen, kb):
        chat_ep = gen.settings.get_chat_endpoint() if gen.settings.has_chat_model else None
        reasoning_ep = gen.settings.get_reasoning_endpoint()
        emb_ep = gen.settings.get_embedding_endpoint()
        statuses = list(gen.manager.get_statuses().values())

        mcp_list = [
            {
                "name": s.name,
                "transport": s.transport,
                "status": s.status,
                "status_label": STATUS_LABELS.get(s.status, s.status),
                "tools_count": len(s.tools),
                "sample_tools": s.tools[:6],
                "error": STATUS_LABELS.get(s.status) if s.error else None,
            }
            for s in statuses
        ]
        connected_servers = sum(1 for s in statuses if s.status == "connected")
        total_tools = sum(len(s.tools) for s in statuses if s.status == "connected")

        return {
            "ready": gen.graph is not None,
            "model": {
                "configured": chat_ep is not None,
                "chat_model": chat_ep.model if chat_ep else None,
                "chat_provider": chat_ep.provider_label if chat_ep else None,
                "reasoning_model": reasoning_ep.model if reasoning_ep else None,
                "reasoning_provider": reasoning_ep.provider_label if reasoning_ep else None,
                "embedding_model": emb_ep.model if emb_ep else None,
                "embedding_provider": emb_ep.provider_label if emb_ep else None,
            },
            "mcp": {
                "connected_servers": connected_servers,
                "total_tools": total_tools,
                "servers": mcp_list,
            },
            "kb": kb,
            "runtime_version": gen.version,
            "defaults": {
                "max_research_steps": gen.settings.default_max_research_steps,
            },
        }


def create_app(runtime: Optional[AppRuntime] = None) -> FastAPI:
    rt = runtime or AppRuntime()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await rt.startup()
        try:
            yield
        finally:
            await rt.shutdown()

    app = FastAPI(
        title="旅行规划助手",
        version="0.3.0",
        lifespan=lifespan,
    )
    app.state.runtime = rt

    @app.exception_handler(RequestError)
    async def request_error(_request, exc):
        return JSONResponse(exc.body, status_code=exc.status)

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/status")
    async def api_status() -> dict[str, Any]:
        gen = rt.acquire()
        try:
            kb = await asyncio.to_thread(gen.rag.get_stats)
            payload = rt._status(gen, kb)
            async with rt.registry.lock:
                payload["active_runs"] = len(rt.registry.active)
            return payload
        finally:
            rt.release(gen)

    @app.post("/api/reload")
    async def api_reload() -> dict[str, Any]:
        return await rt.reload()

    @app.post("/api/threads/reset")
    async def api_reset_thread(body: ResetThreadRequest) -> dict[str, Any]:
        await rt.registry.reset(body.thread_id.strip())
        return {"ok": True, "thread_id": body.thread_id}

    @app.post("/api/kb/upload")
    async def api_kb_upload(files: list[UploadFile] = File(...)) -> dict[str, Any]:
        if not files:
            raise HTTPException(status_code=400, detail="请至少选择一个文件。")
        payload: list[tuple[str, bytes]] = []
        for item in files:
            content = await item.read()
            payload.append((item.filename or "untitled.txt", content))
        try:
            return await rt.upload(payload)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="攻略导入失败，请检查文件格式和知识库配置。") from exc

    @app.post("/api/chat/stream")
    async def api_chat_stream(body: ChatStreamRequest) -> StreamingResponse:
        subscription = await rt.registry.open(body)
        return StreamingResponse(
            subscription,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return app


app = create_app()


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="智能旅行规划助手 Web 工作台")
    parser.add_argument("--host", default="127.0.0.1", help="监听主机（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    parser.add_argument("--reload", action="store_true", help="开发模式代码热重载")
    args = parser.parse_args()

    print(f"旅行规划助手已启动：http://{args.host}:{args.port}")
    uvicorn.run(
        "travel_agent.web.server:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
    )


if __name__ == "__main__":
    main()
