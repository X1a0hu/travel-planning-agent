import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from travel_agent.config import Settings
from travel_agent.graph import TripRequest, build_travel_graph, invoke_travel_graph
from travel_agent.tools import R1Strategy


def tool_call(name, args, call_id):
    return {"name": name, "args": args, "id": call_id, "type": "tool_call"}


class FakeChat:
    """按轮返回需求与工具请求，记录每个模型实际收到的消息。"""

    def __init__(self, requests, calls=(), *, repeat=False):
        self.requests = iter(requests)
        self.calls = list(calls)
        self.repeat = repeat
        self.bindings = []
        self.extractions = []
        self.summaries = []

    def with_structured_output(self, schema):
        assert schema is TripRequest

        async def extract(messages):
            self.extractions.append(messages)
            return schema.model_validate(next(self.requests))

        return Mock(ainvoke=extract)

    def bind_tools(self, tools):
        self.bindings.append({tool.name for tool in tools})

        async def research(messages):
            if self.repeat or not any(isinstance(m, ToolMessage) for m in messages):
                if self.calls:
                    return AIMessage("", tool_calls=self.calls)
            return AIMessage("调研小结：西湖适合步行。")

        return Mock(ainvoke=research)

    async def ainvoke(self, messages):
        if isinstance(messages[0], SystemMessage):
            self.extractions.append(messages)
            return AIMessage("```json\n" + json.dumps(next(self.requests)) + "\n```")
        self.summaries.append(messages[-1].content)
        return AIMessage("推荐西湖" if "西湖" in messages[-1].content else "已生成行程")


def make_graph(chat, *, r1=None, mcp=None, rag=None, **kwargs):
    return build_travel_graph(
        chat_model=chat,
        r1_planner=r1 or Mock(plan=AsyncMock(return_value=(None, None))),
        mcp_manager=mcp or Mock(call_tool=AsyncMock(return_value="高德实时景点：西湖")),
        rag=rag or Mock(search=AsyncMock(return_value="本地攻略：西湖")),
        **kwargs,
    )


async def test_quick_research():
    calls = [
        tool_call("rag_search", {"query": "杭州"}, "a"),
        tool_call("gaode_poi_search", {"keywords": "景点", "city": "杭州"}, "b"),
    ]
    chat = FakeChat([{"destinations": ["杭州市", "杭州"]}], calls)
    result = await invoke_travel_graph(make_graph(chat), "杭州有什么好玩的？", thread_id="quick")
    assert result["query_mode"] == "simple" and result["final_answer"] == "推荐西湖"
    assert all(names == {"rag_search", "gaode_poi_search"} for names in chat.bindings)
    assert result["trip_request"]["destinations"] == ["杭州"]
    assert [t["tool"] for t in result["tool_trace"]] == ["rag_search", "gaode_poi_search"]
    assert "[rag_search] 本地攻略：西湖" in chat.summaries[0]
    assert "[gaode_poi_search] 高德实时景点：西湖" in chat.summaries[0]
    assert [type(m) for m in result["messages"]] == [HumanMessage, AIMessage]


@pytest.mark.parametrize("reply", [{"origin": "上海"}, {"destinations": ["上海"]}])
async def test_clarify_follow_up_and_fresh_trip(reply):
    chat = FakeChat(
        [
            {"destinations": ["杭州"], "travel_days": 3, "budget": 2000, "is_round_trip": False},
            reply,
            {"destinations": ["成都"], "is_new_trip": True},
        ]
    )
    graph = make_graph(chat)
    first = await invoke_travel_graph(graph, "去杭州三天，两千元，单程", thread_id="same")
    assert first["missing_fields"] == ["出发地"] and "出发" in first["final_answer"]
    assert first["tool_trace"] == [] and not chat.bindings
    second = await invoke_travel_graph(graph, "上海", thread_id="same")
    assert second["query_mode"] == "full"
    assert (
        second["trip_request"]
        == TripRequest(
            origin="上海", destinations=["杭州"], travel_days=3, budget=2000, is_round_trip=False
        ).model_dump()
    )
    assert [type(m) for m in second["messages"]] == [HumanMessage, AIMessage, HumanMessage, AIMessage]
    assert chat.extractions[1][-2].content == first["final_answer"]
    third = await invoke_travel_graph(graph, "换个行程，想了解成都", thread_id="same")
    assert third["trip_request"] == TripRequest(destinations=["成都"], is_new_trip=True).model_dump()
    assert third["research_steps"] == 1 and len(third["research_messages"]) == 1


async def test_complex_parallel_calls_and_r1():
    chat = FakeChat(
        [{"origin": "上海市", "destinations": "青岛和大连，上海", "has_special_needs": True}],
        [
            tool_call("gaode_weather", {"city": "青岛"}, "a"),
            tool_call("gaode_weather", {"city": "大连"}, "b"),
        ],
    )
    gate = asyncio.Event()
    started = []

    async def concurrent_call(server, tool, args):
        started.append(args["city"])
        if len(started) == 2:
            gate.set()
        await asyncio.wait_for(gate.wait(), 2)
        return args["city"] + "天气数据"

    r1 = Mock(plan=AsyncMock(return_value=(R1Strategy(strategy_summary="分两段游览"), None)))
    graph = make_graph(chat, mcp=Mock(call_tool=concurrent_call), r1=r1)
    state = await invoke_travel_graph(graph, "从上海出发去青岛和大连后返程，带老人", thread_id="multi")
    r1.plan.assert_awaited_once()
    assert state["scenario_type"] == "multi_destination"
    assert state["research_steps"] == 2 and len(state["tool_trace"]) == 2
    assert state["r1_strategy"]["strategy_summary"] == "分两段游览"
    assert "分两段游览" in chat.summaries[0]
    assert "青岛天气数据" in chat.summaries[0] and "大连天气数据" in chat.summaries[0]
    assert all(t["ok"] and t["duration_ms"] >= 0 for t in state["tool_trace"])


@pytest.mark.parametrize("failure", [False, True])
async def test_r1_unavailable(failure):
    r1 = Mock(
        plan=AsyncMock(
            side_effect=ConnectionError("离线") if failure else None, return_value=(None, "未配置 R1")
        )
    )
    chat = FakeChat([{"origin": "上海", "destinations": ["南京"], "has_special_needs": True}])
    result = await invoke_travel_graph(make_graph(chat, r1=r1), "带老人去南京", thread_id="degraded")
    assert result["r1_warning"] in chat.summaries[0] and result["r1_strategy"] is None
    assert "调研小结" in chat.summaries[0] and result["final_answer"]


@pytest.mark.parametrize("limit", [1, 3, 31])
async def test_step_cap_with_endless_tool_calls(limit):
    chat = FakeChat(
        [{"destinations": ["杭州"]}], [tool_call("rag_search", {"query": "杭州"}, "a")], repeat=True
    )
    graph = make_graph(chat, settings=Settings(default_max_research_steps=31))
    result = await invoke_travel_graph(
        graph, "杭州攻略", thread_id="loop", max_research_steps=None if limit == 31 else limit
    )
    assert result["research_steps"] == limit
    assert len(result["tool_trace"]) == limit - 1 and result["final_answer"]


async def test_unavailable_forbidden_and_timeout_tools_are_isolated(monkeypatch):
    async def stalled_search(**kwargs):
        await asyncio.Event().wait()

    chat = FakeChat(
        [{"destinations": ["南京"]}],
        [
            tool_call("gaode_weather", {"city": "南京"}, "w"),
            tool_call("rag_search", {"query": "南京"}, "r"),
            tool_call("gaode_poi_search", {"keywords": "景点"}, "p"),
        ],
    )
    mcp = Mock(call_tool=AsyncMock(return_value='{"ok":false,"error":"未配置"}'))
    monkeypatch.setattr("travel_agent.graph.nodes.TOOL_TIMEOUT", 0.1)
    state = await invoke_travel_graph(
        make_graph(chat, mcp=mcp, rag=Mock(search=stalled_search)), "南京", thread_id="errors"
    )
    assert all(not t["ok"] for t in state["tool_trace"])
    assert all(s in chat.summaries[0] for s in ("当前模式未启用", "TimeoutError", "未配置"))
    mcp.call_tool.assert_awaited_once()


async def test_fallback_extraction_and_thread_isolation():
    chat = FakeChat([{"destinations": ["杭州"], "travel_days": 3}, {}])
    chat.with_structured_output = Mock(side_effect=NotImplementedError)
    graph = make_graph(chat)
    await invoke_travel_graph(graph, "去杭州三天", thread_id="a")
    fresh = await invoke_travel_graph(graph, "你好", thread_id="b")
    assert fresh["missing_fields"] == ["目的地"] and len(fresh["messages"]) == 2
    assert len(chat.extractions[1]) == 2 and fresh["trip_request"] == TripRequest().model_dump()


async def test_train_trace_when_both_sources_fail():
    chat = FakeChat(
        [{"origin": "上海", "destinations": ["南京"]}],
        [
            tool_call(
                "train_query", {"origin": "上海", "destination": "南京", "date": "2027-01-01"}, "t"
            ),
        ],
    )
    mcp = Mock(call_tool=AsyncMock(return_value='{"ok":false,"error":"未配置"}'))
    state = await invoke_travel_graph(make_graph(chat, mcp=mcp), "上海出发去南京", thread_id="train")
    assert not state["tool_trace"][0]["ok"] and "未配置" in chat.summaries[0]
