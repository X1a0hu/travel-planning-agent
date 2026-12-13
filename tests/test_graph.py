import asyncio
import json
from copy import deepcopy
from datetime import date
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from travel_agent.config import Settings
from travel_agent.contracts import Itinerary, TripPatch
from travel_agent.graph import (
    SourceSession, TripRequest, build_travel_graph, invoke_travel_graph, project_result,
    retry_source, stream_travel_graph,
)
from travel_agent.tools import build_travel_tools
from travel_agent.tools import R1Strategy
from travel_agent.tools.upstreams import DESTINATION
from travel_agent.web.cards import merge_tool_card


def tool_call(name, args, call_id):
    return {"name": name, "args": args, "id": call_id, "type": "tool_call"}


class FakeChat:
    """按轮返回需求与工具请求，记录每个模型实际收到的消息。"""

    def __init__(self, requests, calls=(), *, repeat=False, itinerary=None):
        self.requests = iter(requests)
        self.calls = list(calls)
        self.repeat = repeat
        self.bindings = []
        self.extractions = []
        self.summaries = []
        self.itinerary = itinerary

    def with_structured_output(self, schema):
        if schema is Itinerary:
            if self.itinerary is None:
                raise NotImplementedError

            async def summarize(messages):
                self.summaries.append(messages[-1].content)
                return Itinerary.model_validate(self.itinerary)

            return Mock(ainvoke=summarize)
        assert schema is TripPatch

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
        ],
        itinerary={"day_count": 3, "day_count_source": "user", "budget": {"limit": 2000},
                   "days": [{"day_index": i, "city": "杭州"} for i in range(1, 4)]},
    )
    graph = make_graph(chat)
    first = await invoke_travel_graph(graph, "去杭州三天，两千元，单程", thread_id="same")
    assert first["missing_fields"] == ["出发地"] and "出发" in first["final_answer"]
    assert first["tool_trace"] == [] and not chat.bindings
    second = await invoke_travel_graph(graph, "上海", thread_id="same")
    assert second["query_mode"] == "full" and second["error"] is None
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
        itinerary={"day_count": 2, "day_count_source": "suggested",
                   "days": [{"city": "青岛", "day_index": 1}, {"city": "大连", "day_index": 2}]},
    )
    gate = asyncio.Event()
    started = []

    async def concurrent_call(server, tool, args):
        if tool == DESTINATION:
            return json.dumps({"city": args["city"], "entity_id": "Q123"})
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
    assert state["research_steps"] == 2 and len(state["tool_trace"]) == 4
    assert sorted(started) == sorted(["青岛", "大连"]) and gate.is_set()
    assert [t["tool"] for t in state["tool_trace"]] == [DESTINATION] * 2 + ["gaode_weather"] * 2
    assert state["error"] is None and len(state["sources"]["items"]) == 4
    assert state["r1_strategy"]["strategy_summary"] == "分两段游览"
    assert "分两段游览" in chat.summaries[0]
    assert "青岛天气数据" in chat.summaries[0] and "大连天气数据" in chat.summaries[0]
    assert all(t["ok"] and t["duration_ms"] >= 0 for t in state["tool_trace"])


@pytest.mark.parametrize("invalid_first", [False, True])
async def test_gaode_weather_message_and_cards_keep_daily_evidence(invalid_first):
    rows = [
        {"date": "2026-12-13", "dayweather": "晴", "daytemp": "18"},
        {"date": "2026-12-14", "dayweather": "阴", "daytemp": "12"},
    ]
    if invalid_first:
        rows[0]["daytemp"] = "异常"
    body = {"forecasts": [{"city": "杭州市", "casts": rows[::-1]}]}
    call = AsyncMock(return_value=json.dumps(body))
    tools = [t for t in build_travel_tools(Mock(call_tool=call), Mock()) if t.name == "gaode_weather"]
    chat = FakeChat(
        [{"origin": "上海", "destinations": "杭州", "travel_days": 2, "travel_date": rows[0]["date"]}],
        [tool_call("gaode_weather", {"city": "杭州"}, "forecast")],
        itinerary={"day_count": 2, "day_count_source": "user", "days": [
            {"day_index": i, "city": "杭州", "date": row["date"]} for i, row in enumerate(rows, 1)
        ]},
    )
    graph = make_graph(chat, tools=tools, today=lambda: date(2026, 12, 12))
    events = [event async for event in stream_travel_graph(
        graph, "上海去杭州两天", thread_id="weather", max_research_steps=2, merge_card=merge_tool_card,
    )]
    call.assert_awaited_once_with("Gaode Server", "maps_weather", {"city": "杭州"})
    assert events[-1][0] == "done"
    done = events[-1][1]
    saved = await graph.aget_state({"configurable": {"thread_id": "weather"}})
    message, = [m for m in saved.values["research_messages"] if isinstance(m, ToolMessage)]
    expected = rows[1:] if invalid_first else rows
    assert json.loads(message.content) == {"city": "杭州", "forecasts": expected}
    cards, = [data["cards"] for name, data in events if name == "cards"]
    assert cards == done["cards"]
    weather, = cards["weather"]
    assert weather["city"] == "杭州"
    assert [(d["date"], d["daytemp"]) for d in weather["days"]] == [
        (row["date"], row["daytemp"]) for row in expected
    ]
    sources = done["sources"]
    first, second = sources["items"]
    assert first["evidence_id"] != second["evidence_id"]
    assert sources["failed_ids"] == ([first["evidence_id"]] if invalid_first else [])
    for day, item, row in zip(done["itinerary"]["days"], sources["items"], rows, strict=True):
        assert day["date"] == item["target_date"] == row["date"]
        assert day["evidence_ids"] == [item["evidence_id"]]
        if row in expected:
            assert item["valid_date"] == day["date"] and item["data"]["forecasts"] == [row]
        else:
            assert item["data"] is None and item["error"]["code"] == "INVALID_RESPONSE"


@pytest.mark.parametrize("failure", [False, True])
async def test_r1_unavailable(failure):
    r1 = Mock(
        plan=AsyncMock(
            side_effect=ConnectionError("离线") if failure else None, return_value=(None, "未配置 R1")
        )
    )
    chat = FakeChat(
        [{"origin": "上海", "destinations": ["南京"], "has_special_needs": True}],
        itinerary={"day_count": 1, "day_count_source": "suggested", "days": [{"day_index": 1, "city": "南京"}]},
    )
    result = await invoke_travel_graph(make_graph(chat, r1=r1), "带老人去南京", thread_id="degraded")
    assert result["r1_warning"] in chat.summaries[0] and result["r1_strategy"] is None
    assert "调研小结" in chat.summaries[0] and result["final_answer"]
    assert result["error"] is None and result["itinerary"]["day_count_source"] == "suggested"


@pytest.mark.parametrize("limit", [1, 3, 31])
async def test_step_cap_with_endless_tool_calls(limit):
    chat = FakeChat(
        [{"destinations": ["杭州"]}], [tool_call("rag_search", {"query": "杭州"}, "a")], repeat=True
    )
    rag = Mock(search=AsyncMock(return_value="本地攻略：西湖"))
    graph = make_graph(chat, settings=Settings(default_max_research_steps=31), rag=rag)
    result = await invoke_travel_graph(
        graph, "杭州攻略", thread_id="loop", max_research_steps=None if limit == 31 else limit
    )
    assert result["research_steps"] == limit
    assert len(result["tool_trace"]) == limit - 1 and result["final_answer"]
    assert rag.search.await_count == len(result["sources"]["items"]) == int(limit > 1)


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
    mcp = Mock(call_tool=AsyncMock(return_value='{"ok":false,"error":"未配置","code":"NOT_CONFIGURED"}'))
    monkeypatch.setattr("travel_agent.graph.nodes.TOOL_TIMEOUT", 0.1)
    state = await invoke_travel_graph(
        make_graph(chat, mcp=mcp, rag=Mock(search=stalled_search)), "南京", thread_id="errors"
    )
    assert all(not t["ok"] for t in state["tool_trace"])
    assert all(s in chat.summaries[0] for s in ("当前模式未启用", "TIMEOUT", "未配置"))
    assert [i["error"]["code"] for i in state["sources"]["items"]] == ["TIMEOUT", "NOT_CONFIGURED"]
    mcp.call_tool.assert_awaited_once()


async def test_fallback_extraction_and_thread_isolation():
    chat = FakeChat([{"destinations": ["杭州"], "travel_days": 3}, {}])
    chat.with_structured_output = Mock(side_effect=NotImplementedError)
    graph = make_graph(chat)
    await invoke_travel_graph(graph, "去杭州三天", thread_id="a")
    fresh = await invoke_travel_graph(graph, "你好", thread_id="b")
    assert fresh["missing_fields"] == ["目的地"] and len(fresh["messages"]) == 2
    assert len(chat.extractions[1]) == 2 and fresh["trip_request"] == TripRequest().model_dump()


async def test_json_patch_preserves_null_and_explicit_defaults():
    chat = FakeChat([
        {"destinations": "杭州", "travel_days": 3, "travel_date": "2027-01-02", "budget": 2000,
         "preferences": ["素食"], "has_special_needs": True, "is_round_trip": False},
        {"travel_date": None, "budget": 0, "has_special_needs": False, "is_round_trip": True},
    ])
    chat.with_structured_output = Mock(side_effect=NotImplementedError)
    graph = make_graph(chat)
    first = await invoke_travel_graph(graph, "杭州三日单程，预算两千", thread_id="fallback")
    assert first["trip_request"]["budget"] == 2000
    second = await invoke_travel_graph(graph, "花费没上限，时间另选，不用照顾，两程都安排", thread_id="fallback")
    assert second["trip_request"] == TripRequest(
        destinations="杭州", travel_days=3, preferences=["素食"]
    ).model_dump()
    assert second["missing_fields"] == ["出发地"]


@pytest.mark.parametrize("driving_response", [
    pytest.param({"paths": [{"distance": "12000", "duration": "1200"}]}, id="paths"),
    pytest.param({"route": {"paths": [{"distance": 12000, "duration": 1200}]}}, id="route-paths"),
    pytest.param({"distance_km": 12, "duration_min": 20}, id="summary"),
])
async def test_public_events_hide_private_tool_inputs_and_retry_uses_original_arguments(driving_response):
    address = "示例路88号12室"
    route = {"origin": "120.155,30.274", "destination": "121.474,31.230"}
    query = "私有检索词"
    calls = [
        tool_call("gaode_geo", {"address": address}, "geo"),
        tool_call("gaode_driving", route, "drive"),
        tool_call("web_search", {"query": query}, "web"),
        tool_call("gaode_poi_search", {"city": "杭州", "keywords": address}, "poi"),
        tool_call("rag_search", {"query": query, "extra": {"token": "private-token"}}, "invalid"),
    ]
    chat = FakeChat(
        [{"origin": "上海", "destinations": "杭州", "travel_days": 1}], calls,
        itinerary={"day_count": 1, "day_count_source": "user", "days": [{"day_index": 1, "city": "杭州"}]},
    )
    upstream = Mock(call_tool=AsyncMock(side_effect=TimeoutError))
    session = SourceSession()
    graph = make_graph(chat, mcp=upstream)
    events = [event async for event in stream_travel_graph(
        graph, "上海去杭州一天", thread_id="private", source_session=session, max_research_steps=2,
    )]
    assert events[-1][0] == "done"
    done = events[-1][1]
    started = [tool for name, data in events if name == "tool_start" for tool in data["tools"]]
    traces = [trace for name, data in events if name == "tool_result" for trace in data["traces"]]
    assert [tool["name"] for tool in started] == [DESTINATION, *(c["name"] for c in calls)]
    assert [tool["args"] for tool in started] == [{"city": "杭州"}, {}, {}, {}, {"city": "杭州"}, {}]
    assert traces == done["tool_trace"]
    assert [trace["args"] for trace in traces] == [tool["args"] for tool in started]
    assert all(set(t) == {"tool", "args", "ok", "duration_ms", "preview"} for t in traces)
    saved = await graph.aget_state({"configurable": {"thread_id": "private"}})
    assert saved.values["tool_trace"] == traces
    wire = json.dumps(events, ensure_ascii=False)
    for secret in (address, *route.values(), query, "private-token"):
        assert secret not in wire
    upstream.call_tool.assert_any_await("Gaode Server", "maps_geo", {"address": address})
    upstream.call_tool.assert_any_await("Gaode Server", "maps_direction_driving", route)
    upstream.call_tool.assert_any_await("biying Server", "bing_search", {"query": query})
    context = session.run.retry_context()
    refreshed = Mock(call_tool=AsyncMock(return_value=json.dumps(driving_response)))
    original = deepcopy(done)
    driving = next(item for item in done["sources"]["items"] if item["category"] == "transport")
    updated = await retry_source(
        done, driving["evidence_id"], lookup=context.bind(build_travel_tools(refreshed, Mock())),
    )
    refreshed.call_tool.assert_awaited_once_with("Gaode Server", "maps_direction_driving", route)
    assert updated["updated_evidence_id"] == driving["evidence_id"]
    fresh, = [item for item in updated["sources"]["items"] if item["evidence_id"] == driving["evidence_id"]]
    assert fresh["status"] == "ok" and fresh["error"] is None
    assert fresh["data"] == driving_response
    assert driving["evidence_id"] not in updated["sources"]["failed_ids"]
    assert done == original
    assert updated["itinerary"] == done["itinerary"] and driving["status"] == "error"


def test_projection_drops_raw_legacy_preview_and_nested_parameters():
    raw = {"tool": "rag_search", "args": {"query": "private", "city": "private", "extra": ["private"]},
           "preview": "echo: private", "duration_ms": 2, "ok": True}
    result = project_result({"tool_trace": [raw]})
    assert "private" not in str(result)
    assert result["tool_trace"][0]["args"] == {}
    assert raw["args"]["query"] == "private"


async def test_train_trace_when_both_sources_fail():
    chat = FakeChat(
        [{"origin": "上海", "destinations": ["南京"]}],
        [
            tool_call(
                "train_query", {"origin": "上海", "destination": "南京", "date": "2027-01-01"}, "t"
            ),
        ],
        itinerary={"day_count": 1, "day_count_source": "suggested", "days": [{"day_index": 1, "city": "南京"}]},
    )
    mcp = Mock(call_tool=AsyncMock(return_value='{"ok":false,"error":"未配置","code":"NOT_CONFIGURED"}'))
    state = await invoke_travel_graph(make_graph(chat, mcp=mcp), "上海出发去南京", thread_id="train")
    train, = [trace for trace in state["tool_trace"] if trace["tool"] == "train_query"]
    assert not train["ok"] and "未配置" in chat.summaries[0]
    assert state["error"] is None and state["sources"]["aggregate_status"] == "unavailable"
    assert {s["source"] for s in state["sources"]["items"]} == {"12306", "gaode", "wikidata"}


@pytest.mark.parametrize("steps", [0, -1])
async def test_invalid_steps_fail_before_model_or_graph(steps):
    graph = Mock(ainvoke=AsyncMock())
    with pytest.raises(ValueError):
        await invoke_travel_graph(graph, "杭州", thread_id="steps", max_research_steps=steps)
    graph.ainvoke.assert_not_awaited()


async def test_stateless_graph_does_not_share_history():
    chat = FakeChat([{"destinations": "杭州", "travel_days": 3}, {}])
    graph = make_graph(chat, checkpointer=False)
    await invoke_travel_graph(graph, "杭州三天", thread_id="a")
    second = await invoke_travel_graph(graph, "你好", thread_id="a")
    assert second["missing_field_codes"] == ["destinations"] and len(second["messages"]) == 2


async def test_markdown_is_never_used_as_itinerary():
    chat = FakeChat([{"origin": "上海", "destinations": "杭州", "travel_days": 3}])
    chat.ainvoke = AsyncMock(return_value=AIMessage("### Day 1\n杭州\n### Day 2\n杭州\n### Day 3\n杭州"))
    state = await invoke_travel_graph(make_graph(chat), "上海到杭州三天", thread_id="a")
    assert state["itinerary"] is None and state["error"]["code"] == "INVALID_ITINERARY"
