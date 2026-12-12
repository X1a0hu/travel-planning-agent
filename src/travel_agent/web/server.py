"""FastAPI Web 服务：托管定制极简工作台前端，并通过 SSE 实时推送 LangGraph 执行轨迹。"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Optional
from uuid import uuid4

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel, Field

from travel_agent.config import Settings, get_settings, reload_settings
from travel_agent.graph import build_travel_graph
from travel_agent.tools import MCPManager, TravelRAG
from travel_agent.tools.mcp_client import STATUS_LABELS
from travel_agent.web.cards import merge_tool_card

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"


class ChatStreamRequest(BaseModel):
    message: str = Field(min_length=1, description="用户输入")
    thread_id: str = Field(default_factory=lambda: str(uuid4()))
    max_research_steps: Optional[int] = Field(default=None, ge=1, le=20)


class ResetThreadRequest(BaseModel):
    thread_id: str = Field(min_length=1)


def _sse_frame(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


class AppRuntime:
    """进程级共享运行时，统一管理配置、MCP 连接池、知识库与 LangGraph 实例。"""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        manager: Optional[MCPManager] = None,
        rag: Optional[TravelRAG] = None,
        saver: Optional[MemorySaver] = None,
        graph: Any = None,
        auto_build: bool = True,
    ) -> None:
        self._injected_graph = graph
        self._auto_build = auto_build
        self.settings = settings or get_settings()
        self.manager = manager or MCPManager(settings=self.settings)
        self.rag = rag or TravelRAG(settings=self.settings)
        self.saver = saver or MemorySaver()
        self.graph = graph
        self._lock = asyncio.Lock()
        self._started = False

    async def startup(self) -> None:
        async with self._lock:
            if self._started:
                return
            await self.manager.initialize()
            if self._injected_graph is not None:
                self.graph = self._injected_graph
            elif self._auto_build and self.settings.has_chat_model:
                self.graph = build_travel_graph(
                    mcp_manager=self.manager,
                    rag=self.rag,
                    checkpointer=self.saver,
                    settings=self.settings,
                )
            else:
                self.graph = None
            self._started = True

    async def shutdown(self) -> None:
        async with self._lock:
            await self.manager.aclose()
            self._started = False

    async def reload(self) -> dict[str, Any]:
        """热重载 .env 与 servers_config.json，重连 MCP 并重建图实例。"""
        async with self._lock:
            await self.manager.aclose()
            self.settings = reload_settings()
            self.manager = MCPManager(settings=self.settings)
            self.rag = TravelRAG(settings=self.settings)
            self.saver = MemorySaver()
            await self.manager.initialize()
            if self._injected_graph is not None:
                self.graph = self._injected_graph
            elif self._auto_build and self.settings.has_chat_model:
                self.graph = build_travel_graph(
                    mcp_manager=self.manager,
                    rag=self.rag,
                    checkpointer=self.saver,
                    settings=self.settings,
                )
            else:
                self.graph = None
            self._started = True
            return self.get_status_payload()

    def get_status_payload(self) -> dict[str, Any]:
        chat_ep = self.settings.get_chat_endpoint() if self.settings.has_chat_model else None
        reasoning_ep = self.settings.get_reasoning_endpoint()
        emb_ep = self.settings.get_embedding_endpoint()
        statuses = list(self.manager.get_statuses().values())

        mcp_list = [
            {
                "name": s.name,
                "transport": s.transport,
                "status": s.status,
                "status_label": STATUS_LABELS.get(s.status, s.status),
                "tools_count": len(s.tools),
                "sample_tools": s.tools[:6],
                "error": s.error,
            }
            for s in statuses
        ]
        connected_servers = sum(1 for s in statuses if s.status == "connected")
        total_tools = sum(len(s.tools) for s in statuses if s.status == "connected")

        return {
            "ready": self.graph is not None,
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
            "kb": self.rag.get_stats(),
            "defaults": {
                "max_research_steps": self.settings.default_max_research_steps,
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

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/status")
    async def api_status() -> dict[str, Any]:
        return rt.get_status_payload()

    @app.post("/api/reload")
    async def api_reload() -> dict[str, Any]:
        return await rt.reload()

    @app.post("/api/threads/reset")
    async def api_reset_thread(body: ResetThreadRequest) -> dict[str, Any]:
        await rt.saver.adelete_thread(body.thread_id)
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
            result = await asyncio.to_thread(rt.rag.ingest_uploaded_files, payload)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"攻略导入失败：{exc}") from exc
        return {"ok": True, "result": result, "kb": rt.rag.get_stats()}

    @app.post("/api/chat/stream")
    async def api_chat_stream(body: ChatStreamRequest) -> StreamingResponse:
        if rt.graph is None:
            raise HTTPException(
                status_code=503,
                detail="模型尚未配置：请在项目根目录 .env 中填写 OPENAI_API_KEY（或第三方 OPENAI_BASE_URL），然后点击侧边抽屉的「重载配置」。",
            )

        steps = body.max_research_steps or rt.settings.default_max_research_steps
        query = body.message.strip()
        if not query:
            raise HTTPException(status_code=400, detail="输入内容不能为空。")

        async def event_generator() -> AsyncIterator[str]:
            yield _sse_frame("stage", {"stage": "planner", "label": "正在理解出行需求与约束…"})

            merged: dict[str, Any] = {
                "query_mode": "full",
                "scenario_type": "simple",
                "missing_fields": [],
                "trip_request": {},
                "r1_strategy": None,
                "r1_warning": None,
                "research_steps": 0,
                "tool_trace": [],
                "final_answer": "",
            }
            seen_trace_count = 0
            seen_tool_msg_count = 0
            live_cards: dict[str, Any] = {}

            try:
                config = {
                    "configurable": {"thread_id": body.thread_id},
                    "recursion_limit": max(50, steps * 2 + 15),
                }
                inputs = {
                    "messages": [HumanMessage(query)],
                    "max_research_steps": steps,
                }
                async for chunk in rt.graph.astream(inputs, config=config, stream_mode="updates"):
                    for node_name, update in chunk.items():
                        if not isinstance(update, dict):
                            continue
                        for key in merged:
                            if key in update:
                                merged[key] = update[key]

                        if node_name == "planner":
                            mode = merged["query_mode"]
                            scenario = merged["scenario_type"]
                            yield _sse_frame(
                                "planner",
                                {
                                    "query_mode": mode,
                                    "scenario_type": scenario,
                                    "trip_request": merged["trip_request"],
                                    "missing_fields": merged["missing_fields"],
                                },
                            )
                            if mode == "clarify":
                                yield _sse_frame("stage", {"stage": "clarify", "label": "信息尚不完整，正在整理追问…"})
                            elif mode == "full" and scenario != "simple":
                                yield _sse_frame("stage", {"stage": "r1_strategy", "label": "正在规划多段路线与预算策略…"})
                            else:
                                yield _sse_frame("stage", {"stage": "research", "label": "正在调度实时旅行服务…"})

                        elif node_name == "r1_strategy":
                            yield _sse_frame(
                                "strategy",
                                {
                                    "r1_strategy": merged["r1_strategy"],
                                    "r1_warning": merged["r1_warning"],
                                },
                            )
                            yield _sse_frame("stage", {"stage": "research", "label": "正在按策略并发查询实时数据…"})

                        elif node_name == "research_agent":
                            research_msgs = update.get("research_messages") or []
                            last_msg = research_msgs[-1] if research_msgs else None
                            tool_calls = getattr(last_msg, "tool_calls", None) or []
                            if tool_calls and merged["research_steps"] < steps:
                                yield _sse_frame(
                                    "tool_start",
                                    {
                                        "step": merged["research_steps"],
                                        "tools": [
                                            {"name": tc.get("name", ""), "args": tc.get("args", {})}
                                            for tc in tool_calls
                                        ],
                                    },
                                )
                            else:
                                yield _sse_frame("stage", {"stage": "synthesizer", "label": "已收集完成，正在整理行程方案…"})

                        elif node_name == "execute_tools":
                            all_traces = merged["tool_trace"] or []
                            new_traces = all_traces[seen_trace_count:]
                            seen_trace_count = len(all_traces)
                            if new_traces:
                                yield _sse_frame("tool_result", {"traces": new_traces})

                            tool_msgs = [
                                m
                                for m in (update.get("research_messages") or [])
                                if isinstance(m, ToolMessage)
                            ]
                            new_tool_msgs = tool_msgs[seen_tool_msg_count:]
                            seen_tool_msg_count = len(tool_msgs)
                            card_delta: dict[str, Any] = {}
                            for tm in new_tool_msgs:
                                raw_text = tm.content if isinstance(tm.content, str) else json.dumps(tm.content, ensure_ascii=False)
                                card_delta.update(merge_tool_card(live_cards, tm.name or "", raw_text))
                            if card_delta:
                                yield _sse_frame("cards", {"cards": live_cards})

                            yield _sse_frame("stage", {"stage": "research", "label": "正在核对数据完整性…"})

                yield _sse_frame(
                    "done",
                    {
                        "thread_id": body.thread_id,
                        "final_answer": merged["final_answer"],
                        "query_mode": merged["query_mode"],
                        "scenario_type": merged["scenario_type"],
                        "trip_request": merged["trip_request"],
                        "research_steps": merged["research_steps"],
                        "r1_strategy": merged["r1_strategy"],
                        "r1_warning": merged["r1_warning"],
                        "tool_trace": merged["tool_trace"],
                        "cards": live_cards,
                    },
                )
            except Exception as exc:
                logger.exception("SSE 行程规划失败")
                yield _sse_frame("error", {"error": str(exc)})

        return StreamingResponse(
            event_generator(),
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
