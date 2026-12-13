"""C-03 / C-04 运行时。生产适配集成用例使用本地模型和 MCP 响应，不建立外部连接。"""
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock, call

import httpx
import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import StructuredTool

from travel_agent import config
from travel_agent.contracts import Itinerary, RunEvent, TripPatch, TripRequest
from travel_agent.graph import build_travel_graph
from travel_agent.tools import SourceRetryContext, build_travel_tools
from travel_agent.tools.mcp_client import ServerStatus
from travel_agent.tools.policy import SourceFailure
from travel_agent.tools.upstreams import SERVER, WEATHER
from travel_agent.web import AppRuntime, create_app, server
from travel_agent.web.runs import ChatStreamRequest, Registry

URL = "/api/chat/stream"
KEY = {"thread_id": "t", "run_id": "r"}
CREATE = dict(KEY, message=" 杭州 ", max_research_steps=4)


def evidence():
    weather = {
        "evidence_id": "w", "source": "weather", "transport": "mcp", "category": "weather",
        "target": {"city": "杭州"}, "target_date": "2026-12-13", "valid_date": None,
        "kind": "live", "queried_at": "2026-12-12T12:00:00+08:00", "status": "error",
        "error": {"code": "TIMEOUT", "retryable": True, "message": "超时"}, "data": None,
    }
    train = dict(weather, evidence_id="tr", category="transport", source="rail",
                 target={"origin": "上海", "destination": "杭州"}, valid_date="2026-12-12",
                 status="ok", kind="reference", error=None, data={"reference_train": "G1"})
    return {"items": [weather, train], "failed_ids": ["w"], "aggregate_status": "partial", "conflicts": []}


def success(item):
    return dict(item, valid_date=item["target_date"], data={"temperature_max_c": 12}, status="ok", error=None)


def manager(status="connected"):
    return Mock(initialize=AsyncMock(), aclose=AsyncMock(), get_statuses=Mock(return_value={
        "demo": ServerStatus("demo", "sse", status, ["lookup"] if status == "connected" else [])
    }))


@pytest.fixture
def rt(tmp_path):
    calls = []

    async def stream(graph, message, *, thread_id, max_research_steps):
        calls.append((thread_id, message, max_research_steps))
        yield "stage", {"stage": "planner"}
        planner = {"query_mode": "full", "trip_request": {
            "origin": "上海", "destinations": ["杭州"], "travel_days": 1, "travel_date": DAY,
        }}
        yield "planner", planner
        yield "tool_start", {"step": 1, "tools": [{"name": "weather"}]}
        yield "tool_result", {"traces": []}
        yield "done", {**planner, "final_answer": "杭州", "sources": evidence(),
                       "itinerary": {"day_count": 1, "day_count_source": "user",
                                     "days": [{"day_index": 1, "city": "杭州", "date": DAY,
                                               "evidence_ids": ["w", "tr"]}],
                                     "budget": {"estimated_total": 100}}}
        yield "error", {"code": "TIMEOUT"}

    settings = config.Settings(_env_file=None, openai_api_key="", openai_base_url="",
                               travel_docs_dir=str(tmp_path), embedding_model="", default_max_research_steps=31)
    runtime = AppRuntime(settings=settings, manager=manager(), graph=object(), event_stream=stream,
                         retry_source=AsyncMock(side_effect=lambda graph, item, deadline: success(item)))
    runtime.calls = calls
    return runtime


@pytest.fixture
async def client(rt):
    await rt.startup()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(rt)), base_url="http://test") as c:
        yield c
    await rt.shutdown()


def parse(response):
    assert response.status_code == 200
    result = []
    for frame in response.text.split("\n\n"):
        if frame.startswith("id:"):
            number, event, data = frame.split("\n")
            obj = json.loads(data.removeprefix("data: "))
            assert int(number[4:]) == obj["seq"]
            result.append((event[7:], obj))
    return result


async def check(client, payload, status, code):
    response = await client.post(URL, json=payload)
    assert response.status_code == status and response.json()["code"] == code


async def prepare(client):
    base = parse(await client.post(URL, json=CREATE))[-1][1]
    request = dict(KEY, run_id="retry", message="重查天气",
                   retry_source=dict(base_run_id="r", base_result_version=base["result_version"], evidence_id="w"))
    return base, request


DAY = "2026-12-13"
FORECAST = {"city": "杭州", "target_date": DAY}
WEATHER_REPLY = json.dumps({"city": "杭州", "valid_date": DAY, "temperature_max_c": 12})


def retry_request(base, item, rid="retry"):
    return dict(thread_id=base["thread_id"], run_id=rid, message="重查来源", retry_source={
        "base_run_id": base["run_id"], "base_result_version": base["result_version"],
        "evidence_id": item["evidence_id"],
    })


@asynccontextmanager
async def planned_client(tmp_path, monkeypatch, upstream, calls, *, weather=False, extra_tools=(), days=1):
    """走实际领域事件、SourceSession、工具装配和重查路径，仅控制模型输出和上游响应。"""
    monkeypatch.setattr("travel_agent.tools.travel_tools._railway_today", lambda: date(2026, 12, 12))
    cfg = tmp_path / "servers.json"
    cfg.write_text('{"mcp_servers":[]}', encoding="utf-8")
    settings = config.Settings(_env_file=None, openai_api_key="test", openai_model="test", embedding_model="",
                               mcp_config_path=str(cfg), travel_docs_dir=str(tmp_path))
    plans = []
    enabled = {name for name, _ in calls}
    if weather:
        enabled.add(WEATHER)
    if "train_query" in enabled:
        enabled.add("gaode_driving")

    class Chat:
        def with_structured_output(self, schema):
            async def generate(_):
                if schema in (TripRequest, TripPatch):
                    plans.append("request")
                    return schema(origin="上海", destinations=["杭州"], travel_days=days, travel_date=DAY)
                assert schema is Itinerary
                plans.append("itinerary")
                return Itinerary(
                    day_count=days, day_count_source="user",
                    days=[{"day_index": i + 1, "city": "杭州", "date": date.fromisoformat(DAY) + timedelta(days=i),
                           "activities": [{"title": "游西湖"}], "transport": [{"title": "高铁"}]}
                          for i in range(days)],
                    budget={"estimated_total": 200, "breakdown": {"交通": 200}, "traveler_count": 1},
                )
            return Mock(ainvoke=generate)

        def bind_tools(self, tools):
            async def research(messages):
                if any(isinstance(m, ToolMessage) for m in messages):
                    return AIMessage("完成")
                return AIMessage("", tool_calls=[
                    {"name": name, "id": f"call-{index}", "args": args}
                    for index, (name, args) in enumerate(calls)
                ])
            return Mock(ainvoke=research)

    def build(**kwargs):
        tools = build_travel_tools(kwargs["mcp_manager"], kwargs["rag"], include_web_search=True)
        selected = [tool for tool in tools if tool.name in enabled]
        return build_travel_graph(chat_model=Chat(), today=lambda: date(2026, 12, 12),
                                  tools=[*selected, *extra_tools], **kwargs)

    monkeypatch.setattr(server, "build_travel_graph", build)
    runtime = AppRuntime(settings=settings, manager=upstream)
    app = create_app(runtime)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        original = await client.post(URL, json=CREATE)
        frames = parse(original)
        assert frames[-1][0] == "done" and plans == ["request", "itinerary"]
        for name, payload in frames:
            RunEvent(event=name, data=payload)
        yield runtime, client, frames
        assert plans == ["request", "itinerary"]


@pytest.fixture
async def production(tmp_path, monkeypatch):
    async def initial_call(server_name, name, arguments, **kwargs):
        if name == WEATHER:
            raise TimeoutError
        if name == "get-stations-code-in-city":
            return "{}"
        assert name == "get-tickets"
        return "G1 上海 -> 杭州"

    upstream = manager()
    upstream.call_tool = AsyncMock(side_effect=initial_call)
    calls = [("train_query", {"origin": "上海", "destination": "杭州", "date": DAY, "include_driving": False})]
    async with planned_client(tmp_path, monkeypatch, upstream, calls, weather=True) as (runtime, client, frames):
        base = frames[-1][1]
        assert isinstance(runtime.registry.runs["t", "r"].retry_context, SourceRetryContext)
        weather, train = base["sources"]["items"]
        assert weather["error"]["code"] == "TIMEOUT" and train["status"] == "ok"
        assert weather["error"]["retryable"]
        assert weather["evidence_id"] in base["itinerary"]["days"][0]["evidence_ids"]
        assert upstream.call_tool.await_count == 4
        upstream.call_tool.reset_mock()
        for cursor in (0, 3, base["seq"]):
            assert parse(await client.post(URL, json=dict(KEY, after_seq=cursor))) == frames[cursor:]
        upstream.call_tool.assert_not_called()
        upstream.call_tool.side_effect = None
        upstream.call_tool.return_value = WEATHER_REPLY
        request = dict(retry_request(base, weather), message="重查天气")
        yield runtime, client, base, request
        upstream.call_tool.assert_awaited_once_with(SERVER, WEATHER, FORECAST)


async def test_retry_private_targets_after_reload_and_base_eviction(tmp_path, monkeypatch):
    address = "上海示例路123号4室"
    origin, destination = "121.471,31.233", "120.153,30.287"
    query = "杭州攻略 user@example.invalid"
    calls = [
        ("gaode_driving", {"origin": f" {address} ", "destination": destination}),
        ("web_search", {"query": f" {query} "}),
    ]
    geo = call("Gaode Server", "maps_geo", {"address": address})
    drive = call("Gaode Server", "maps_direction_driving", {"origin": origin, "destination": destination})
    search = call("biying Server", "bing_search", {"query": query})

    async def initial(server_name, name, args):
        if name == "maps_geo":
            return json.dumps({"location": origin})
        raise TimeoutError

    old = manager()
    old.call_tool = AsyncMock(side_effect=initial)
    async with planned_client(tmp_path, monkeypatch, old, calls) as (runtime, client, frames):
        old.call_tool.assert_has_awaits([geo, drive, search], any_order=True)
        assert old.call_tool.await_count == 3
        base = frames[-1][1]
        route, web = base["sources"]["items"]
        assert route["error"]["retryable"] and web["error"]["retryable"]
        assert all(value not in json.dumps(frames, ensure_ascii=False) for value in (address, destination, query))
        registry = runtime.registry
        first = registry.runs["t", "r"]
        assert first.retry_context is not None
        registry.max_completed = 1
        new = manager()
        new.call_tool = AsyncMock(side_effect=[
            json.dumps({"location": origin}), '{"paths":[{"distance":"190000","duration":"7800"}]}',
            '{"results":["西湖"]}',
        ])
        monkeypatch.setattr(config, "_current_settings", runtime.settings)
        monkeypatch.setattr(server, "read_settings", runtime.settings.model_copy)
        monkeypatch.setattr(server, "MCPManager", lambda settings: new)
        previous_graph = runtime.graph
        assert (await client.post("/api/reload")).status_code == 200
        assert runtime.manager is new and runtime.graph is not previous_graph
        old.aclose.assert_awaited_once()
        assert parse(await client.post(URL, json=dict(KEY, after_seq=0))) == frames
        new.call_tool.assert_not_awaited()

        request = retry_request(base, route)
        await check(client, dict(request, thread_id="other"), 410, "RESULT_EXPIRED")
        forged = dict(request["retry_source"], target={"origin": "南京"})
        assert (await client.post(URL, json=dict(request, retry_source=forged))).status_code == 422
        one, two = await asyncio.gather(*(client.post(URL, json=request) for _ in range(2)))
        assert one.content == two.content
        [(event, updated)] = parse(one)
        assert event == "done" and updated["updated_evidence_id"] == route["evidence_id"]
        RunEvent(event=event, data=updated)
        assert updated["sources"]["items"][1] == web
        assert updated["sources"]["failed_ids"] == [web["evidence_id"]]
        assert first.retry_context is None and ("t", "r") not in registry.runs
        assert registry.runs["t", "retry"].retry_context is not None
        assert new.call_tool.await_args_list == [geo, drive]
        await check(client, retry_request(base, web, "expired"), 410, "RESULT_EXPIRED")
        await check(client, retry_request(updated, route, "again"), 422, "SOURCE_NOT_RETRYABLE")
        follow = retry_request(updated, web, "second")
        [(event, final)] = parse(await client.post(URL, json=follow))
        assert event == "done" and final["base_result_version"] == updated["result_version"]
        RunEvent(event=event, data=final)
        assert final["sources"]["aggregate_status"] == "ok" and final["itinerary"] == base["itinerary"]
        assert final["sources"]["items"][0] == updated["sources"]["items"][0]
        assert registry.runs["t", "second"].retry_context is None
        assert new.call_tool.await_args_list == [geo, drive, search]
        assert old.call_tool.await_count == 3


async def test_local_retry_preserves_query_and_limit(tmp_path, monkeypatch):
    query = "杭州资料 示例小区9号"
    search = AsyncMock(side_effect=[TimeoutError, "杭州攻略"])
    monkeypatch.setattr(server.TravelRAG, "search", search)
    upstream = manager()
    upstream.call_tool = AsyncMock()
    calls = [("rag_search", {"query": f" {query} ", "k": 7})]
    async with planned_client(tmp_path, monkeypatch, upstream, calls) as (_, client, frames):
        assert query not in json.dumps(frames, ensure_ascii=False)
        base = frames[-1][1]
        item, = base["sources"]["items"]
        assert item["error"]["retryable"] and item["transport"] == "local"
        [(event, result)] = parse(await client.post(URL, json=retry_request(base, item)))
        assert event == "done" and result["sources"]["items"][0]["data"]["text"] == "杭州攻略"
        assert search.await_args_list == [call(query=query, k=7)] * 2
        upstream.call_tool.assert_not_awaited()


async def test_multiday_weather_cards_and_original_replay(tmp_path, monkeypatch):
    casts = [
        {"date": DAY, "dayweather": "晴", "daytemp": "16", "nighttemp": "6"},
        {"date": "2026-12-14", "dayweather": "雨", "daytemp": "12", "nighttemp": "4"},
    ]
    upstream = manager()
    upstream.call_tool = AsyncMock(return_value=json.dumps({"forecasts": [{"city": "杭州市", "casts": casts}]}))
    calls = [("gaode_weather", {"city": "杭州"})]
    async with planned_client(tmp_path, monkeypatch, upstream, calls, days=2) as (_, client, frames):
        assert [name for name, _ in frames if name in {"done", "error"}] == ["done"]
        done = frames[-1][1]
        [cards] = [data["cards"] for name, data in frames if name == "cards"]
        assert cards == done["cards"]
        [weather] = cards["weather"]
        assert weather["city"] == "杭州"
        assert [{k: day[k] for k in casts[0]} for day in weather["days"]] == casts
        items = done["sources"]["items"]
        assert len({item["evidence_id"] for item in items}) == 2
        for row, item, day in zip(casts, items, done["itinerary"]["days"], strict=True):
            assert item["target_date"] == item["valid_date"] == row["date"] == day["date"]
            assert item["data"]["forecasts"] == [row]
            assert day["evidence_ids"] == [item["evidence_id"]]
        assert parse(await client.post(URL, json=dict(KEY, after_seq=0))) == frames
        upstream.call_tool.assert_awaited_once_with("Gaode Server", "maps_weather", {"city": "杭州"})


async def test_retry_city_weather_restores_days_in_one_card(tmp_path, monkeypatch):
    rows = [{"date": DAY, "daytemp": "16"}, {"date": "2026-12-14", "daytemp": "12"}]
    upstream = manager()
    upstream.call_tool = AsyncMock(side_effect=[
        SourceFailure("TIMEOUT").json(), json.dumps({"city": "杭州", "forecasts": rows}),
    ])
    calls = [("gaode_weather", {"city": "杭州"})]
    async with planned_client(tmp_path, monkeypatch, upstream, calls, days=2) as (_, client, frames):
        base = frames[-1][1]
        [failed] = base["sources"]["items"]
        assert "weather" not in base["cards"]
        response = await client.post(URL, json=retry_request(base, failed))
        [(event, done)] = parse(response)
        assert event == "done" and done["itinerary"] == base["itinerary"]
        [weather] = done["cards"]["weather"]
        assert weather["city"] == "杭州"
        assert [{"date": row["date"], "daytemp": row["daytemp"]} for row in weather["days"]] == rows
        assert parse(await client.post(URL, json=dict(KEY, after_seq=0))) == frames
        assert (await client.post(URL, json=dict(KEY, run_id="retry", after_seq=0))).content == response.content
        assert upstream.call_tool.await_args_list == [call("Gaode Server", "maps_weather", {"city": "杭州"})] * 2


@pytest.mark.parametrize("driving", [
    SourceFailure("INVALID_RESPONSE").json(),
    '{"paths":[{"distance":"bad","duration":"7800"}]}',
    '{"route":{"paths":[{"distance":"190000","duration":"NaN"}]}}',
])
async def test_bad_driving_preserves_rail_evidence_and_card(tmp_path, monkeypatch, driving):
    rail = "G1 上海 -> 杭州 08:00 -> 09:00 历时：01:00"

    async def call_tool(server_name, name, args, **kwargs):
        if name == "maps_geo":
            return json.dumps({"location": {"上海": "121.47,31.23", "杭州": "120.15,30.28"}[args["address"]]})
        return {"get-stations-code-in-city": "{}", "get-tickets": rail, "maps_direction_driving": driving}[name]

    upstream = manager()
    upstream.call_tool = AsyncMock(side_effect=call_tool)
    calls = [("train_query", {"origin": "上海", "destination": "杭州", "date": DAY, "include_driving": True})]
    async with planned_client(tmp_path, monkeypatch, upstream, calls) as (_, client, frames):
        assert [name for name, _ in frames if name in {"done", "error"}] == ["done"]
        done = frames[-1][1]
        [cards] = [data["cards"] for name, data in frames if name == "cards"]
        assert cards == done["cards"]
        [transport] = cards["transport"]
        assert transport["trains"][0]["code"] == "G1" and transport["driving"] is None
        sources = done["sources"]
        train, drive = sources["items"]
        assert train["status"] == "ok" and train["source"] == "12306" and train["data"]["text"] == rail
        assert sources["aggregate_status"] == "partial" and sources["failed_ids"] == [drive["evidence_id"]]
        assert drive["source"] == "gaode" and drive["error"]["code"] == "INVALID_RESPONSE"
        assert drive["target"] == {"origin": "上海", "destination": "杭州"}
        assert parse(await client.post(URL, json=dict(KEY, after_seq=0))) == frames
        assert upstream.call_tool.await_count == 6


@pytest.mark.parametrize("failed", ["get-tickets", "maps_direction_driving"])
@pytest.mark.parametrize("recovers", [True, False])
async def test_combined_transport_retry_only_repeats_failed_branch(tmp_path, monkeypatch, failed, recovers):
    locations = {"上海": "121.47,31.23", "杭州": "120.15,30.28"}
    answers = {"get-tickets": "G1 上海 -> 杭州 08:00 -> 09:00 历时：01:00",
               "maps_direction_driving": '{"paths":[{"distance":"190000","duration":"7800"}]}'}
    recovering = False

    async def call_tool(server_name, name, args, **kwargs):
        if name == "maps_geo":
            return json.dumps({"location": locations[args["address"]]})
        if name == "get-stations-code-in-city":
            return "{}"
        if name == failed and not recovering:
            return SourceFailure("TIMEOUT").json()
        return answers[name]

    upstream = manager()
    upstream.call_tool = AsyncMock(side_effect=call_tool)
    calls = [("train_query", {"origin": "上海市", "destination": "杭州市", "date": DAY, "include_driving": True})]
    async with planned_client(tmp_path, monkeypatch, upstream, calls) as (runtime, client, frames):
        base = frames[-1][1]
        assert upstream.call_tool.await_count == 6
        train, driving = base["sources"]["items"]
        assert train["source"] == "12306" and driving["source"] == "gaode"
        slot = 0 if failed == "get-tickets" else 1
        target = base["sources"]["items"][slot]
        assert base["sources"]["failed_ids"] == [target["evidence_id"]]
        [original] = base["cards"]["transport"]
        assert [data["cards"] for name, data in frames if name == "cards"] == [base["cards"]]
        summary = {"distance_km": 190.0, "duration_min": 130, "tolls": ""}
        if slot == 0:
            assert original["trains"] == [] and original["driving"] == summary
        else:
            assert original["trains"][0]["code"] == "G1" and original["driving"] is None
        upstream.call_tool.reset_mock()
        recovering = recovers
        request = retry_request(base, target)
        response, duplicate = await asyncio.gather(*(client.post(URL, json=request) for _ in range(2)))
        assert duplicate.content == response.content == (await client.post(URL, json=request)).content
        [(event, data)] = parse(response)
        RunEvent(event=event, data=data)
        registry = runtime.registry
        retry = registry.runs["t", "retry"]
        assert retry.seq == 1 and retry.terminal == event
        if recovers:
            assert event == "done" and data["sources"]["aggregate_status"] == "ok"
            assert data["sources"]["items"][1 - slot] == base["sources"]["items"][1 - slot]
            refreshed = data["sources"]["items"][slot]
            assert data["updated_evidence_id"] == refreshed["evidence_id"] == target["evidence_id"]
            assert refreshed["status"] == "ok" and data["sources"]["failed_ids"] == []
            assert data["itinerary"] == base["itinerary"]
            assert data["base_result_version"] == base["result_version"] != data["result_version"]
            [updated] = data["cards"]["transport"]
            assert updated["trains"][0]["code"] == "G1" and updated["driving"] == summary
            changed = "trains" if slot == 0 else "driving"
            assert updated == {**original, changed: updated[changed]}
            await check(client, dict(request, run_id="stale"), 409, "STALE_RESULT")
            assert registry.versions["t"] == retry.version == data["result_version"]
        else:
            assert event == "error" and data["code"] == "TIMEOUT" and data["retryable"]
            assert data["evidence_id"] == target["evidence_id"]
            assert "result_version" not in data and retry.version is None
            assert registry.versions["t"] == base["result_version"]
        assert parse(await client.post(URL, json=dict(KEY, after_seq=0))) == frames
        assert (await client.post(URL, json=dict(KEY, run_id="retry", after_seq=0))).content == response.content
        assert parse(await client.post(URL, json=dict(KEY, run_id="retry", after_seq=1))) == []
        if slot == 0:
            expected = [call("12306 Server", "get-stations-code-in-city", {"city": city}) for city in locations]
            expected.append(call("12306 Server", "get-tickets", {
                "fromStation": "上海", "toStation": "杭州", "date": DAY,
            }, timeout=90.0))
        else:
            expected = [call("Gaode Server", "maps_geo", {"address": city}) for city in locations]
            expected.append(call("Gaode Server", "maps_direction_driving", {
                "origin": locations["上海"], "destination": locations["杭州"],
            }))
        upstream.call_tool.assert_has_awaits(expected, any_order=True)
        assert upstream.call_tool.await_count == len(expected)


async def test_transport_retries_create_one_card_without_changing_rail_only_date(tmp_path, monkeypatch):
    """同路线另一天只查铁路。首日两项均失败，分两次恢复时只补一张组合卡。"""
    other_day = "2026-12-14"
    recovering = False

    async def call_tool(server_name, name, args, **kwargs):
        if name == "maps_geo":
            return '{"location":"120,30"}'
        if name == "get-stations-code-in-city":
            return "{}"
        if name == "get-tickets" and args["date"] == other_day:
            return "G2 上海 -> 杭州 10:00 -> 11:00"
        if not recovering:
            return SourceFailure("TIMEOUT").json()
        return {"get-tickets": "G1 上海 -> 杭州 08:00 -> 09:00",
                "maps_direction_driving": '{"distance_km":190,"duration_min":130}'}[name]

    upstream = manager()
    upstream.call_tool = AsyncMock(side_effect=call_tool)
    route = {"origin": "上海", "destination": "杭州"}
    calls = [("train_query", dict(route, date=DAY, include_driving=True)),
             ("train_query", dict(route, date=other_day, include_driving=False))]
    async with planned_client(tmp_path, monkeypatch, upstream, calls, days=2) as (_, client, frames):
        base = frames[-1][1]
        [other] = base["cards"]["transport"]
        assert other["date"] == other_day and other["trains"][0]["code"] == "G2"
        rail, drive, unaffected = base["sources"]["items"]
        assert base["sources"]["failed_ids"] == [rail["evidence_id"], drive["evidence_id"]]
        recovering = True
        upstream.call_tool.reset_mock()
        first = await client.post(URL, json=retry_request(base, drive))
        [(event, partial)] = parse(first)
        assert event == "done" and partial["sources"]["failed_ids"] == [rail["evidence_id"]]
        preserved, added = partial["cards"]["transport"]
        assert preserved == other and added["date"] == DAY and not added["trains"]
        assert added["driving"] == {"distance_km": 190, "duration_min": 130, "tolls": ""}
        assert upstream.call_tool.await_count == 3
        second = await client.post(URL, json=retry_request(partial, rail, "second"))
        [(event, final)] = parse(second)
        assert event == "done" and final["sources"]["aggregate_status"] == "ok"
        preserved, combined = final["cards"]["transport"]
        assert preserved == other and combined["trains"][0]["code"] == "G1"
        assert combined["driving"] == added["driving"]
        assert final["sources"]["items"][2] == unaffected and final["itinerary"] == base["itinerary"]
        assert parse(await client.post(URL, json=dict(KEY, after_seq=0))) == frames
        assert (await client.post(URL, json=dict(KEY, run_id="retry", after_seq=0))).content == first.content
        assert upstream.call_tool.await_count == 6


async def test_injected_retry_preserves_reference_notice_and_unrelated_cards(rt, client):
    stream = rt.event_stream
    driving = {"distance_km": 190, "duration_min": 130, "tolls": ""}
    notice = "参考车次，不代表目标日余票。"

    async def with_cards(*args, **kwargs):
        async for name, data in stream(*args, **kwargs):
            if name == "done":
                sources = data["sources"]
                weather, rail = sources["items"]
                rail.update(source="12306", status="error", data=None, error=weather["error"], valid_date=None)
                sources["failed_ids"].append("tr")
                sources["aggregate_status"] = "unavailable"
                data["cards"] = {"pois": [{"name": "西湖"}], "transport": [{
                    "route": "上海 -> 杭州", "date": DAY, "is_reference": True, "presale_notice": notice,
                    "reference_date": "", "trains": [], "driving": driving,
                }]}
            yield name, data

    rt.event_stream = with_cards
    base = parse(await client.post(URL, json=CREATE))[-1][1]
    rail = base["sources"]["items"][1]
    rt.retry_source.side_effect = None
    rt.retry_source.return_value = dict(rail, status="ok", valid_date="2026-12-12", error=None,
                                         data={"text": "G1 上海 -> 杭州 08:00 -> 09:00", "presale_notice": notice})
    [(event, done)] = parse(await client.post(URL, json=retry_request(base, rail)))
    assert event == "done" and done["sources"]["failed_ids"] == ["w"]
    [card] = done["cards"]["transport"]
    assert card["is_reference"] and card["reference_date"] == "2026-12-12" and card["presale_notice"] == notice
    assert card["trains"][0]["code"] == "G1" and card["driving"] == driving
    assert done["cards"]["pois"] == base["cards"]["pois"]
    assert parse(await client.post(URL, json=dict(KEY, after_seq=0)))[-1] == ("done", base)
    rt.retry_source.assert_awaited_once()


async def test_external_evidence_without_saved_arguments_is_not_retryable(tmp_path, monkeypatch):
    async def external():
        """返回只有公开标签的自驾失败记录。"""
        return dict(evidence()["items"][0], category="transport", source="gaode", target_date=None,
                    target={"origin": "地点·脱敏标签", "destination": "杭州"})

    upstream = manager()
    upstream.call_tool = AsyncMock()
    tool = StructuredTool.from_function(coroutine=external)
    async with planned_client(tmp_path, monkeypatch, upstream, [("external", {})],
                              extra_tools=[tool]) as (runtime, client, frames):
        base = frames[-1][1]
        item, = base["sources"]["items"]
        assert item["error"]["code"] == "TIMEOUT" and item["error"]["retryable"] is False
        assert runtime.registry.runs["t", "r"].retry_context is None
        await check(client, retry_request(base, item), 422, "SOURCE_NOT_RETRYABLE")
        upstream.call_tool.assert_not_awaited()


async def test_missing_private_context_never_reconstructs_public_target(tmp_path, monkeypatch):
    upstream = manager()
    upstream.call_tool = AsyncMock(side_effect=TimeoutError)
    calls = [("gaode_driving", {"origin": "上海", "destination": "杭州"})]
    async with planned_client(tmp_path, monkeypatch, upstream, calls) as (runtime, client, frames):
        base = frames[-1][1]
        item, = base["sources"]["items"]
        assert item["error"]["retryable"] and item["target"] == calls[0][1]
        upstream.call_tool.reset_mock()
        runtime.registry.runs["t", "r"].retry_context = None
        await check(client, retry_request(base, item), 410, "RESULT_EXPIRED")
        assert parse(await client.post(URL, json=dict(KEY, after_seq=0))) == frames
        upstream.call_tool.assert_not_awaited()


@pytest.mark.parametrize("timeout", [False, True])
async def test_default_retry_and_pure_replay(production, timeout):
    runtime, client, base, request = production
    if timeout:
        runtime.manager.call_tool.side_effect = TimeoutError
    one, two = await asyncio.gather(*(client.post(URL, json=request) for _ in range(2)))
    assert one.content == two.content == (await client.post(URL, json=request)).content
    [(name, data)] = parse(one)
    RunEvent(event=name, data=data)
    eid = request["retry_source"]["evidence_id"]
    if timeout:
        assert name == "error" and data["code"] == "TIMEOUT" and data["retryable"]
        assert data["evidence_id"] == eid and "result_version" not in data
        assert runtime.registry.versions["t"] == base["result_version"]
        assert runtime.registry.runs["t", "r"].retry_context is not None
    else:
        assert name == "done" and data["updated_evidence_id"] == eid
        assert data["result_version"] != data["base_result_version"] == base["result_version"]
        assert data["itinerary"] == base["itinerary"] and data["cards"] == base["cards"]
        assert data["sources"]["items"][1] == base["sources"]["items"][1]
        assert data["sources"]["aggregate_status"] == "ok" and data["sources"]["failed_ids"] == []
        assert data["sources"]["items"][0]["data"]["temperature_max_c"] == 12
        assert data["final_answer"] != base["final_answer"]
        await check(client, dict(request, run_id="old"), 409, "STALE_RESULT")
    key = dict(KEY, run_id="retry")
    assert (await client.post(URL, json=dict(key, after_seq=0))).content == one.content
    assert parse(await client.post(URL, json=dict(key, after_seq=1))) == []
    assert parse(await client.post(URL, json=dict(KEY, after_seq=0)))[-1] == ("done", base)
    await check(client, dict(key, after_seq=2), 422, "INVALID_CURSOR")
    await check(client, dict(key, after_seq=0, thread_id="other"), 410, "RUN_EXPIRED")


@pytest.mark.parametrize("order", ["source_pending", "commit_pending", "done_first", "stale"])
async def test_default_retry_terminal_race(production, order, monkeypatch):
    runtime, client, base, request = production
    registry = runtime.registry
    original = registry.runs["t", "r"]
    waiting, release = asyncio.Event(), asyncio.Event()
    deleting, finish = asyncio.Event(), asyncio.Event()
    publish, delete = registry._publish, runtime.saver.adelete_thread

    async def pause():
        waiting.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            pass  # 模拟迟到返回，真正的提交仍由准入锁判定。

    async def pending_source(*args):
        await pause()
        return WEATHER_REPLY

    async def before_commit(run, name, data, **kwargs):
        if run.retry and name == "done" and order in ("commit_pending", "stale"):
            await pause()
        return await publish(run, name, data, **kwargs)

    async def before_delete(thread):
        deleting.set()
        await finish.wait()
        await delete(thread)

    if order == "source_pending":
        runtime.manager.call_tool.side_effect = pending_source
    monkeypatch.setattr(registry, "_publish", before_commit)
    monkeypatch.setattr(runtime.saver, "adelete_thread", before_delete)
    submitted = asyncio.create_task(client.post(URL, json=request))
    resume = dict(KEY, run_id="retry", after_seq=0)
    if order == "done_first":
        await asyncio.wait_for(submitted, 3)
    else:
        await asyncio.wait_for(waiting.wait(), 3)
    retry = registry.runs["t", "retry"]
    if order == "stale":
        async with registry.lock:
            registry.versions["t"] = "v3"
        release.set()
        [(event, data)] = parse(await asyncio.wait_for(submitted, 3))
        RunEvent(event=event, data=data)
        assert event == "error" and data["code"] == "STALE_RESULT"
        assert registry.versions["t"] == "v3" and retry.version is None and retry.seq == 1
        assert retry.retry_context is None
        assert parse(await client.post(URL, json=resume)) == [(event, data)]
        assert parse(await client.post(URL, json=dict(KEY, after_seq=0)))[-1] == ("done", base)
        return

    reset = asyncio.create_task(client.post("/api/threads/reset", json={"thread_id": "t"}))
    try:
        await asyncio.wait_for(deleting.wait(), 3)
        [(event, data)] = parse(await asyncio.wait_for(submitted, 3))
        RunEvent(event=event, data=data)
        if order == "done_first":
            assert event == "done" and retry.version == data["result_version"] != base["result_version"]
            assert registry.versions["t"] == retry.version
        else:
            assert event == "error" and data["code"] == "THREAD_RESET" and retry.version is None
            assert registry.versions["t"] == base["result_version"]
        for payload in (CREATE, request, resume):
            await check(client, payload, 409, "THREAD_RESETTING")
    finally:
        release.set()
        finish.set()
    assert (await reset).status_code == 200 and retry.seq == 1
    assert "t" not in registry.versions and not registry.runs
    assert original.retry_context is None and retry.retry_context is None
    await check(client, resume, 410, "RUN_EXPIRED")
    await check(client, request, 410, "RESULT_EXPIRED")


async def test_replay_and_conflicts(rt, client):
    first = await client.post(URL, json=CREATE)
    assert [e for e, _ in parse(first)] == ["stage", "planner", "tool_start", "tool_result", "done"]
    for name, payload in parse(first):
        RunEvent(event=name, data=payload)
    for cursor in (0, 3, 5):
        assert parse(await client.post(URL, json=dict(KEY, after_seq=cursor))) == parse(first)[cursor:]
    assert (await client.post(URL, json=dict(KEY, message="杭州"))).content == first.content
    for cursor in (6, -1, None, "3", True, 1.1):
        await check(client, dict(KEY, after_seq=cursor), 422, "INVALID_CURSOR")
    for missing in ({"thread_id": "t"}, {"run_id": "r"}, dict(KEY, thread_id=" ")):
        await check(client, dict(missing, after_seq=0), 422, "INVALID_RESUME")
    await check(client, dict(KEY, after_seq=0, retry_source=None), 422, "INVALID_RESUME")
    await check(client, dict(KEY, after_seq=1, max_research_steps=5), 409, "RUN_CONFLICT")
    await check(client, dict(KEY, after_seq=0, message="南京"), 409, "RUN_CONFLICT")
    await check(client, dict(CREATE, message="上海"), 409, "RUN_CONFLICT")
    await check(client, dict(KEY, after_seq=0, thread_id="other"), 410, "RUN_EXPIRED")
    for body in (KEY, dict(KEY, message=""), dict(CREATE, max_research_steps=21)):
        assert (await client.post(URL, json=body)).status_code == 422
    assert (await client.post(URL, json=dict(KEY, message=" "))).status_code == 400
    assert rt.calls == [("t", "杭州", 4)]
    rt.retry_source.assert_not_called()


async def test_disconnect_does_not_cancel_execution(rt, client):
    gate = asyncio.Event()
    original = rt.event_stream

    async def stream(*args, **kwargs):
        async for name, data in original(*args, **kwargs):
            yield name, data
            await gate.wait()

    rt.event_stream = stream
    sub = await rt.registry.open(ChatStreamRequest(**CREATE))
    assert b"id: 1" in await anext(sub)
    await sub.aclose()
    await check(client, dict(CREATE, run_id="other"), 409, "THREAD_BUSY")
    dup = asyncio.create_task(client.post(URL, json=CREATE))
    resume = asyncio.create_task(client.post(URL, json=dict(KEY, after_seq=1)))
    await asyncio.sleep(0)
    gate.set()
    assert parse(await resume) == parse(await dup)[1:]
    assert len(rt.calls) == 1


async def test_retry_once_and_replay(rt, client):
    base, request = await prepare(client)
    await check(client, dict(request, thread_id="other"), 410, "RESULT_EXPIRED")
    for evidence_id in ("tr", "absent"):
        await check(client, dict(request, retry_source=dict(request["retry_source"], evidence_id=evidence_id)),
                    422, "SOURCE_NOT_RETRYABLE")
    assert (await client.post(URL, json=dict(request, target="上海"))).status_code == 422
    one, two = await asyncio.gather(*(client.post(URL, json=request) for _ in range(2)))
    assert one.content == two.content == (await client.post(URL, json=request)).content
    [(name, data)] = parse(one)
    assert name == "done" and data["result_version"] != base["result_version"] == data["base_result_version"]
    assert data["updated_evidence_id"] == "w" and data["itinerary"] == base["itinerary"]
    assert data["sources"]["aggregate_status"] == "ok" and data["sources"]["failed_ids"] == []
    assert data["sources"]["items"][1] == base["sources"]["items"][1]
    assert data["sources"]["items"][0] == success(base["sources"]["items"][0])
    assert parse(await client.post(URL, json=dict(KEY, after_seq=4)))[0][1] == base
    assert (await client.post(URL, json=dict(KEY, run_id="retry", after_seq=0))).content == one.content
    await check(client, dict(request, run_id="late"), 409, "STALE_RESULT")
    rt.retry_source.assert_awaited_once()
    assert rt.retry_source.await_args.args[1] == base["sources"]["items"][0]
    assert len(rt.calls) == 1


@pytest.mark.parametrize("mode", ["timeout", "stale", "wrong_city", "wrong_date"])
async def test_retry_rejects_late_or_invalid_result(rt, client, mode):
    base, request = await prepare(client)
    ready, release = asyncio.Event(), asyncio.Event()

    async def source(graph, item, *, deadline):
        ready.set()
        await release.wait()
        if mode == "timeout":
            raise TimeoutError
        result = success(item)
        if mode == "wrong_city":
            result["target"]["city"] = "南京"
        elif mode == "wrong_date":
            result["target_date"] = "2025-01-01"
        return result

    rt.retry_source.side_effect = source
    task = asyncio.create_task(client.post(URL, json=request))
    await asyncio.wait_for(ready.wait(), 2)
    if mode == "stale":
        async with rt.registry.lock:
            rt.registry.versions["t"] = "v3"
    release.set()
    [(name, data)] = parse(await task)
    expected = {"stale": "STALE_RESULT", "timeout": "TIMEOUT"}.get(mode, "INVALID_RESPONSE")
    assert name == "error" and data["code"] == expected
    assert data["retryable"] == (mode == "timeout")
    assert rt.registry.versions["t"] == ("v3" if mode == "stale" else base["result_version"])
    assert len(rt.calls) == rt.retry_source.await_count == 1


@pytest.mark.parametrize("order", ["source_pending", "commit_pending", "done_first"])
async def test_reset_vs_commit(rt, client, order, monkeypatch):
    base, request = await prepare(client)
    waiting, cleaning, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def pause():
        waiting.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            pass  # 模拟已收到取消但仍返回的上游

    async def source(graph, item, *, deadline):
        if order == "source_pending":
            await pause()
        return success(item)

    original = rt.registry._publish

    async def publish(run, name, data, **kwargs):
        if run.retry and order == "commit_pending":
            await pause()
        return await original(run, name, data, **kwargs)

    async def delete(thread):
        assert thread == "t"
        cleaning.set()
        await finish.wait()

    monkeypatch.setattr(rt.registry, "_publish", publish)
    rt.retry_source.side_effect = source
    rt.saver.adelete_thread = delete
    sub = await rt.registry.open(ChatStreamRequest(**request))
    run = rt.registry.runs["t", "retry"]
    await asyncio.wait_for(run.updated.wait() if order == "done_first" else waiting.wait(), 2)
    reset = asyncio.create_task(client.post("/api/threads/reset", json={"thread_id": "t"}))
    await asyncio.wait_for(cleaning.wait(), 2)
    assert run.seq == 1
    [frame] = [x async for x in sub]
    if order == "done_first":
        assert b"event: done" in frame and run.version != base["result_version"]
        assert rt.registry.versions["t"] == run.version
    else:
        assert b"THREAD_RESET" in frame and run.version is None
        assert rt.registry.versions["t"] == base["result_version"]
    for body in (CREATE, request, dict(KEY, after_seq=0)):
        await check(client, body, 409, "THREAD_RESETTING")
    assert len(rt.calls) == rt.retry_source.await_count == 1
    assert parse(await client.post(URL, json=dict(CREATE, thread_id="other")))[-1][0] == "done"
    finish.set()
    assert (await reset).status_code == 200
    assert "t" not in rt.registry.versions
    await check(client, dict(KEY, run_id="retry", after_seq=0), 410, "RUN_EXPIRED")
    await check(client, request, 410, "RESULT_EXPIRED")
    assert parse(await client.post(URL, json=CREATE))[-1][0] == "done"
    assert run.seq == 1 and rt.retry_source.await_count == 1


async def test_failed_reset_stays_closed(rt, client):
    rt.saver.adelete_thread = AsyncMock(side_effect=[RuntimeError("secret"), None])
    response = await client.post("/api/threads/reset", json={"thread_id": "t"})
    assert response.status_code == 503 and "secret" not in response.text
    await check(client, CREATE, 409, "THREAD_RESETTING")
    assert (await client.post("/api/threads/reset", json={"thread_id": "t"})).status_code == 200
    assert (await client.post(URL, json=CREATE)).status_code == 200


async def test_stall_despite_heartbeats_duplicates_and_replay(rt, client):
    cancelled = asyncio.Event()

    async def hang(*args, **kwargs):
        try:
            while True:
                yield "stage", {"stage": "planner"}
                await asyncio.sleep(.005)
        except asyncio.CancelledError:
            cancelled.set()
            yield "done", {"final_answer": "too late"}

    rt.registry = Registry(rt, stall=.08, heartbeat=.01)
    rt.event_stream = hang
    response = await asyncio.wait_for(client.post(URL, json=CREATE), 2)
    assert ": keep-alive" in response.text
    first, last = parse(response)
    assert first[0] == "stage" and last[0] == "error" and last[1]["code"] == "RUN_STALLED"
    await asyncio.wait_for(cancelled.wait(), 1)
    assert parse(await client.post(URL, json=dict(KEY, after_seq=1))) == [last]
    assert not rt.registry.versions


async def test_retention_and_gap(rt, client):
    now = [0]
    rt.registry = Registry(rt, clock=lambda: now[0], max_completed=1)
    await client.post(URL, json=CREATE)
    await client.post(URL, json=dict(CREATE, run_id="next"))
    await check(client, dict(KEY, after_seq=0), 410, "RUN_EXPIRED")
    now[0] = 900
    await check(client, dict(KEY, run_id="next", after_seq=0), 410, "RUN_EXPIRED")
    assert not rt.registry.size
    rt.registry.max_bytes = 32
    gate = asyncio.Event()

    async def paused(*args, **kwargs):
        yield "stage", {"stage": "planner"}
        await gate.wait()

    rt.event_stream = paused
    await rt.registry.open(ChatStreamRequest(**CREATE))
    await asyncio.sleep(0)
    await check(client, dict(KEY, after_seq=0), 410, "RUN_EXPIRED")
    await check(client, CREATE, 410, "RUN_EXPIRED")
    assert len(rt.registry.active) == 1 and rt.registry.size <= 32
    gate.set()


@pytest.fixture
def candidate(rt, tmp_path, monkeypatch):
    path = tmp_path / "candidate.json"
    path.write_text('{"mcp_servers":[{"name":"demo","url":""}]}', encoding="utf-8")
    new = rt.settings.model_copy(update={"mcp_config_path": str(path), "default_max_research_steps": 8})
    replacement = manager()
    monkeypatch.setattr(config, "_current_settings", rt.settings)
    monkeypatch.setattr(server, "read_settings", lambda: new)
    monkeypatch.setattr(server, "MCPManager", lambda settings: replacement)
    return new, replacement


async def test_reload_during_execution(rt, client, candidate, monkeypatch):
    new, replacement = candidate
    old = rt.current
    saver = rt.saver
    pending, resume = asyncio.Event(), asyncio.Event()
    stream = rt.event_stream
    graphs = []

    async def blocked(graph, *args, **kwargs):
        graphs.append(graph)
        pending.set()
        if graph is old.graph:
            await resume.wait()
        async for event in stream(graph, *args, **kwargs):
            yield event

    rt.event_stream = blocked
    new_graph = object()
    monkeypatch.setattr(rt, "_build", lambda gen: new_graph)
    task = asyncio.create_task(client.post(URL, json=CREATE))
    await asyncio.wait_for(pending.wait(), 2)
    response = await client.post("/api/reload")
    assert response.status_code == 200 and response.json()["runtime_version"] == 2
    assert rt.rag is old.rag and config.get_settings() is new and rt.manager is replacement
    assert rt.graph is new_graph and rt.saver is saver
    old.manager.aclose.assert_not_called()
    resume.set()
    first = await task
    assert parse(first)[-1][0] == "done"
    assert (await client.post(URL, json=dict(KEY, after_seq=0))).content == first.content
    await client.post(URL, json=dict(KEY, run_id="next", message="压缩预算"))
    assert graphs == [old.graph, new_graph]
    assert rt.calls[-1] == ("t", "压缩预算", 8)
    old.manager.aclose.assert_awaited_once()


@pytest.mark.parametrize("reason", ["invalid", "duplicate", "init", "degraded", "lost_tool", "graph", "migration"])
async def test_reload_rolls_back(rt, client, candidate, reason, monkeypatch):
    new, replacement = candidate
    old = rt.current
    base, request = await prepare(client)
    if reason == "init":
        replacement.initialize.side_effect = RuntimeError("secret")
    elif reason == "degraded":
        replacement.get_statuses = manager("failed").get_statuses
    elif reason == "lost_tool":
        replacement.get_statuses()["demo"].tools.clear()
    elif reason == "graph":
        monkeypatch.setattr(rt, "_build", Mock(side_effect=ValueError("secret")))
    elif reason == "migration":
        await rt.upload([("doc.md", b"example")])
        new.embedding_model = "new"
        new.embedding_api_key = "secret"
    else:
        new.resolved_mcp_config_path.write_text(
            "{" if reason == "invalid" else '{"mcp_servers":[{"name":"demo"},{"name":" demo "}]}')
    response = await client.post("/api/reload")
    assert response.status_code == 503 and response.json()["code"] == "RELOAD_FAILED"
    assert "secret" not in response.text
    assert rt.current is old and config.get_settings() is old.settings
    old.manager.aclose.assert_not_called()
    if reason not in ("invalid", "duplicate"):
        replacement.aclose.assert_awaited_once()
    assert parse(await client.post(URL, json=dict(KEY, after_seq=4)))[0][1] == base
    assert parse(await client.post(URL, json=request))[-1][0] == "done"


async def test_reload_preserves_concurrent_upload_and_dedup(rt, client, candidate):
    new, replacement = candidate
    old = rt.rag
    new.rag_search_k = 5
    ready, release = asyncio.Event(), asyncio.Event()

    async def initialize():
        ready.set()
        await release.wait()

    replacement.initialize.side_effect = initialize
    replacement.get_statuses = manager("disabled").get_statuses
    first = [("杭州.md", "西湖游览攻略".encode())]
    await rt.upload(first)
    reload_task = asyncio.create_task(client.post("/api/reload"))
    await asyncio.wait_for(ready.wait(), 2)
    upload = asyncio.create_task(rt.upload([("南京.md", "南京博物院".encode())]))
    await asyncio.sleep(0)
    assert not upload.done()
    release.set()
    assert (await reload_task).status_code == 200
    assert (await upload)["result"]["files"] == 1
    assert rt.rag is not old and (await rt.upload(first))["result"]["files"] == 0
    assert {"杭州.md", "南京.md"}.issubset(rt.rag.get_stats()["sources"])
    assert "西湖" in await rt.rag.search("西湖")


async def test_late_checkpoint_is_rejected(rt, client):
    rejected = asyncio.Event()

    async def stream(*args, **kwargs):
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            with pytest.raises(asyncio.CancelledError):
                await rt.saver.aput_writes({"configurable": {"thread_id": "t"}}, [], "old")
            rejected.set()
            yield "done", {"final_answer": "late"}

    rt.event_stream = stream
    rt.registry = Registry(rt, stall=.04, heartbeat=.01)
    [(name, payload)] = parse(await asyncio.wait_for(client.post(URL, json=CREATE), 2))
    assert name == "error" and payload["code"] == "RUN_STALLED"
    await asyncio.wait_for(rejected.wait(), 1)


async def test_expiration_during_retry_does_not_invalidate_accepted_version(rt, client):
    now = [0]
    rt.registry = Registry(rt, clock=lambda: now[0], ttl=10)
    base, request = await prepare(client)
    now[0] = 9
    subscription = await rt.registry.open(ChatStreamRequest(**request))
    now[0] = 11
    await check(client, dict(KEY, after_seq=0), 410, "RUN_EXPIRED")
    [frame] = [x async for x in subscription]
    assert b"event: done" in frame and base["result_version"].encode() in frame
    assert len(rt.calls) == rt.retry_source.await_count == 1


async def test_retry_recomputes_conflict_without_losing_other_failures(rt, client):
    stream = rt.event_stream

    async def with_conflict(*args, **kwargs):
        async for name, data in stream(*args, **kwargs):
            if name == "done":
                sources = data["sources"]
                weather = sources["items"][0]
                sources["items"].extend([
                    dict(success(weather), evidence_id="a", source="other", data={"temperature_max_c": 18}),
                    dict(weather, evidence_id="b", target={"city": "南京"}),
                ])
                sources["failed_ids"].append("b")
            yield name, data

    rt.event_stream = with_conflict
    _, request = await prepare(client)
    [(name, data)] = parse(await client.post(URL, json=request))
    assert name == "done"
    sources = data["sources"]
    assert sources["aggregate_status"] == "conflict" and sources["failed_ids"] == ["b"]
    [conflict] = sources["conflicts"]
    assert conflict["verified_value"] is None and conflict["target"] == {"city": "杭州"}
    assert conflict["values"] == [{"evidence_id": "w", "value": 12}, {"evidence_id": "a", "value": 18}]
    rt.retry_source.assert_awaited_once()


async def test_invalid_domain_result_preserves_previous_version(rt, client):
    base, _ = await prepare(client)

    async def incomplete(*args, **kwargs):
        yield "done", {"query_mode": "full", "final_answer": "Day 1"}

    rt.event_stream = incomplete
    [(name, data)] = parse(await client.post(URL, json=dict(CREATE, run_id="invalid")))
    assert name == "error" and data["code"] == "INVALID_ITINERARY"
    assert rt.registry.versions["t"] == base["result_version"]


@pytest.mark.parametrize("broken_sequence", [False, True])
async def test_injected_nonempty_invalid_plan_cannot_replace_previous(rt, client, broken_sequence):
    base, retry = await prepare(client)
    days = [{"day_index": 1, "city": "杭州"}, {"day_index": 2, "city": "杭州"}]
    expected = {"day_count", "days"}
    if broken_sequence:
        days[1]["day_index"] = 3
        days[0]["evidence_ids"] = ["absent"]
        expected.update({"day_index", "evidence_ids"})

    async def invalid(*args, **kwargs):
        yield "done", {
            "query_mode": "full", "final_answer": "错误的两日方案",
            "trip_request": {"origin": "上海", "destinations": ["杭州"], "travel_days": 3},
            "itinerary": {"day_count": 2, "day_count_source": "user", "days": days},
            "sources": {"items": []},
        }
        yield "done", base

    rt.event_stream = invalid
    response = await client.post(URL, json=dict(CREATE, run_id="invalid"))
    [(name, payload)] = parse(response)
    error = RunEvent(event=name, data=payload).data
    assert name == "error" and error.code == "INVALID_ITINERARY" and set(error.fields) == expected
    assert "result_version" not in payload and rt.registry.runs["t", "invalid"].version is None
    assert rt.registry.versions["t"] == base["result_version"]
    assert (await client.post(URL, json=dict(KEY, run_id="invalid", after_seq=0))).content == response.content
    assert parse(await client.post(URL, json=dict(KEY, after_seq=4))) == [("done", base)]
    rt.retry_source.assert_not_awaited()
    [(name, updated)] = parse(await client.post(URL, json=retry))
    assert name == "done" and updated["base_result_version"] == base["result_version"]
    rt.retry_source.assert_awaited_once()
