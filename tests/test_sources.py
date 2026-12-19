"""Offline module tests. These are not evidence of upstream availability or authorization."""

import asyncio
import json
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest

from travel_agent.config import Settings
from travel_agent.contracts import SourceCollection, SourceResult, TripRequest
from travel_agent.tools import MCPManager, SourceRun, TravelRAG, aggregate_sources, build_travel_tools
from travel_agent.tools import policy, upstreams
from travel_agent.tools.policy import SourceFailure
from travel_agent.tools.travel_tools import tool_result_ok
from travel_agent.tools.upstreams import (
    DESTINATION, FORECAST_URL, GEO_URL, SERVER, WEATHER, WIKI_URL, destination, weather,
)

TODAY = date(2026, 12, 12)
DAY = "2026-12-13"


@pytest.fixture(autouse=True)
def fixed_date(monkeypatch):
    monkeypatch.setattr("travel_agent.tools.travel_tools._railway_today", lambda: TODAY)


def run_for(call):
    return SourceRun(build_travel_tools(Mock(call_tool=call), Mock()))


def test_aggregation():
    def success(eid, value, city="杭州", day=DAY, category="weather", field="temperature_max_c"):
        target = {"origin": "上海", "destination": city} if category == "transport" else {"city": city}
        return SourceResult(evidence_id=eid, target=target, valid_date=day, target_date=day, category=category,
                            source=eid, transport="mcp", kind="live", queried_at="2026-12-12T12:00:00+08:00",
                            status="ok", data={field: value}, error=None).model_dump(mode="json")
    failed = dict(success("e2", 12), status="error", data=None, valid_date=None,
                  error=SourceFailure("TIMEOUT").detail())
    empty = dict(failed, evidence_id="e0", status="empty", error=SourceFailure("EMPTY_RESULT").detail())
    assert aggregate_sources([])["aggregate_status"] == "not_queried"
    assert aggregate_sources([failed, empty])["aggregate_status"] == "unavailable"
    items = [success("e1", 12), failed, success("e3", 20, category="transport"),
             success("e5", 14, "南京"), success("e6", 18, day="2026-12-14"),
             success("e7", 23, field="temperature_max_f")]
    assert aggregate_sources(items)["aggregate_status"] == "partial"
    items.append(success("e4", 18))
    result = aggregate_sources(items)
    assert result["aggregate_status"] == "conflict" and result["failed_ids"] == ["e2"]
    assert result["items"] == items
    assert result["conflicts"] == [dict(
        category="weather", target={"city": "杭州"}, valid_date=DAY, field="temperature_max_c",
        values=[{"evidence_id": "e1", "value": 12}, {"evidence_id": "e4", "value": 18}],
        verified_value=None)]
    with pytest.raises(ValueError):
        aggregate_sources([failed, failed])
    reference = dict(success("e8", 16), kind="reference", target_date="2026-12-31")
    assert aggregate_sources([items[0], reference])["aggregate_status"] == "ok"


async def test_required_sources_dedup_and_targeted_retry():
    calls = []

    async def call(server, name, args):
        assert server == SERVER
        city = args["city"]
        calls.append((name, city))
        if name == DESTINATION:
            return json.dumps(dict(city=city, entity_id="Q123"))
        assert args["target_date"] == DAY
        if city == "南京" and calls.count((WEATHER, city)) == 1:
            raise TimeoutError("token=secret")
        return json.dumps(dict(city=city, valid_date=DAY, temperature_max_c=12))

    run = run_for(call)
    trip = {"destinations": ["杭州", "南京"]}
    assert (await run.collect_required(trip, query_mode="clarify"))["items"] == []
    assert (await run.collect_required(trip))["aggregate_status"] == "ok"
    assert len(calls) == 2 and all(name == DESTINATION for name, _ in calls)
    days = [{"date": DAY, "city": "杭州", "activities": [{"city": "南京"}, {"city": "杭州市"}]}]
    result = await run.collect_required(trip, days=days)
    assert result["aggregate_status"] == "partial" and len(calls) == 4
    assert "secret" not in str(result)
    failed, = [i for i in result["items"] if i["status"] == "error"]
    assert failed["target"] == {"city": "南京"} and failed["target_date"] == DAY
    assert failed["data"] is None and failed["valid_date"] is None
    assert failed["error"]["code"] == "TIMEOUT" and failed["error"]["retryable"]
    assert datetime.fromisoformat(failed["queried_at"]).tzinfo
    updated = await run.retry_source(failed["evidence_id"])
    assert updated["status"] == "ok" and updated["evidence_id"] == failed["evidence_id"]
    assert run.sources == result
    assert calls[-1] == (WEATHER, "南京") and len(calls) == 5
    with pytest.raises(ValueError, match="SOURCE_NOT_RETRYABLE"):
        await run.retry_source("absent")
    assert len(calls) == 5


@pytest.mark.parametrize("body", [
    dict(dep="SHA", arr="PEK", date=DAY, flights=[{"flightNo": "MU5101"}, {"flight_no": "CA1502"}]),
    {"flights": [dict(flightNumber="9C1234", departure="上海市", arrival="北京", departureDate=DAY)]},
    dict(flightDate=DAY, flights=[dict(flight_number="CA 1502", depAirportCode="sha", arrAirportCode="PEK")]),
    dict(origin="上海", destination="PEK", flights=[dict(number="CA1502", dep_date=DAY)]),
    dict(date=DAY, flights=[{"flight": "CA1502", "from": "SHA", "to": "PEK"}]),
    dict(dep="SHA", flights=[dict(flightNo="MU5101", flight_no="mu 5101", departureCode="SHA",
                                 arrivalCode="PEK", date=DAY)]),
])
async def test_flight_live_evidence_matches_query(body):
    call = AsyncMock(return_value=json.dumps(body))
    run = run_for(call)
    route = {"origin": "上海", "destination": "北京"}
    item, = await run.query("flight_query", dict(route, date=DAY))
    call.assert_awaited_once_with("flight Server", "searchFlightsByDepArr", dict(dep="SHA", arr="PEK", date=DAY))
    assert item["status"] == "ok" and item["kind"] == "live" and item["source"] == "flight"
    assert item["target"] == route and item["valid_date"] == item["target_date"] == DAY
    assert item["data"] == body and run.sources["failed_ids"] == []


@pytest.mark.parametrize("body", [
    "upstream exception: private",
    {"ok": False, "error": "private"},
    {"message": "private"},
    [{"flightNo": "MU5101"}],
    {"flights": "private"},
    {"flights": []},
    {"flights": [None]},
    {"flights": [{"flightNo": "MU5101"}]},
    dict(dep="SHA", date=DAY, flights=[{"flightNo": "MU5101"}]),
    dict(dep="SHA", arr="PEK", flights=[{"flightNo": "MU5101"}]),
    dict(dep="SHA", arr="PEK", flights=[dict(flightNo="MU5101", date=DAY), dict(flightNo="CA1502")]),
    dict(dep="PEK", arr="SHA", date=DAY, flights=[{"flightNo": "MU5101"}]),
    dict(dep="SHA", arr="PEK", date="2026-12-14", flights=[{"flightNo": "MU5101"}]),
    dict(dep="SHA", arr="PEK", date="2026-02-30", flights=[{"flightNo": "MU5101"}]),
    dict(dep="PVG", arr="PEK", date=DAY, flights=[dict(flightNo="MU5101", origin="上海")]),
    dict(dep="SHA", arr="PEK", date=DAY, flights=[dict(flightNo="MU5101", destination="杭州")]),
    dict(dep="SHA", arr="PEK", date=DAY, flights=[dict(flightNo="MU5101", flight_date="2026-12-14")]),
    dict(dep="SHA", arr="PEK", date=DAY, flights=[dict(flightNo="MU5101", departureCode="PVG")]),
    dict(dep="SHA", arr="PEK", date=DAY, flights=[dict(flightNo="MU5101", flight_number="CA1502")]),
    dict(dep="SHA", arr="PEK", date=DAY, flightNo="CA1502", flights=[dict(flightNo="MU5101")]),
    dict(dep="SHA", arr="PEK", date=DAY, flightNo="MU5101", flights=[{}]),
    dict(dep="SHA", arr="PEK", date=DAY, flights=[{"flightNo": "MU5101", "dep": "上海 private"}]),
    dict(dep="SHA", arr="PEK", date=DAY, status="ERROR", message="private", flights=[{"flightNo": "MU5101"}]),
    dict(dep="SHA", arr="PEK", date=DAY, flights=[{"flightNo": "MU5101"}, {"flightNo": "CA1502", "arr": None}]),
    dict(dep="SHA", arr="PEK", date=DAY, flights=[{"flightNo": "MU5101", "error": "private"}]),
    dict(dep="SHA", arr="PEK", date=DAY, flights=[{}]),
    *(dict(dep="SHA", arr="PEK", date=DAY, flights=[{"flightNo": value}])
      for value in (None, False, 1234, " ", "1234", "MU0000", "unknown", "MU5101 private")),
])
async def test_bad_flight_does_not_discard_other_evidence(body):
    raw = body if isinstance(body, str) else json.dumps(body)
    call = AsyncMock(side_effect=[raw, json.dumps(dict(city="北京", entity_id="Q956"))])
    run = run_for(call)
    item, = await run.query("flight_query", dict(origin="上海", destination="北京", date=DAY))
    call.assert_awaited_once_with("flight Server", "searchFlightsByDepArr", dict(dep="SHA", arr="PEK", date=DAY))
    empty = body == {"flights": []}
    assert item["status"] == ("empty" if empty else "error")
    assert item["error"] == SourceFailure("EMPTY_RESULT" if empty else "INVALID_RESPONSE").detail()
    assert item["data"] is item["valid_date"] is None and item["target_date"] == DAY
    peer, = await run.query(DESTINATION, {"city": "北京"})
    assert peer["status"] == "ok" and peer["data"]["entity_id"] == "Q956"
    result = run.sources
    assert result["aggregate_status"] == "partial" and result["failed_ids"] == [item["evidence_id"]]
    assert result["items"] == [item, peer] and "private" not in str(result)


async def test_reference_keeps_route_and_date():
    async def call(server, name, args, **kwargs):
        if name == "get-stations-code-in-city":
            return "{}"
        assert name == "get-tickets" and args["date"] != "2026-12-31"
        return "G1 二等座 100 元"

    result, = await run_for(call).query("train_query", {
        "origin": "上海市", "destination": "杭州", "date": "2026-12-31", "include_driving": False})
    assert result["target"] == {"origin": "上海", "destination": "杭州"}
    assert result["kind"] == "reference" and result["valid_date"] != result["target_date"]
    assert result["data"]["availability_verified"] is False and "参考" in result["data"]["presale_notice"]


async def test_empty_is_not_success(tmp_path):
    rag = TravelRAG(tmp_path / "db", tmp_path, Settings(openai_api_key="", _env_file=None))
    assert not tool_result_ok(await rag.search("杭州"))
    run = SourceRun(build_travel_tools(Mock(), rag))
    result, = await run.query("rag_search", {"query": "杭州"})
    assert result["status"] == "empty" and result["error"]["code"] == "EMPTY_RESULT"
    assert run.sources["aggregate_status"] == "unavailable"
    assert result["kind"] == "reference" and result["transport"] == "local"


@pytest.mark.parametrize("code", ["INVALID_ARGUMENT", "NOT_CONFIGURED", "DISABLED", "AUTH_FAILED",
                                 "EMPTY_RESULT", "INVALID_RESPONSE", "DATE_OUT_OF_RANGE"])
async def test_permanent_errors_do_not_retry(code):
    call = AsyncMock(return_value=json.dumps({"ok": False, "error": "token=secret", "code": code,
                                            "retryable": True}))
    run = run_for(call)
    item, = await run.query(WEATHER, {"city": "杭州", "target_date": DAY})
    assert not item["error"]["retryable"] and item["error"]["code"] == code
    assert "secret" not in str(item)
    with pytest.raises(ValueError, match="SOURCE_NOT_RETRYABLE"):
        await run.retry_source(item["evidence_id"])
    assert call.await_count == 1


def manager_with(call):
    manager = MCPManager(settings=Settings(_env_file=None, mcp_max_retries=3))
    manager._initialized = True
    manager._sessions["test"] = SimpleNamespace(call_tool=call)
    return manager


@pytest.mark.parametrize(("status", "code"), [(401, "AUTH_FAILED"), (429, "RATE_LIMITED"), (503, "UNAVAILABLE")])
async def test_retry_after_outside_deadline(status, code):
    request = httpx2.Request("GET", "https://example.invalid/?token=secret")
    response = httpx2.Response(status, request=request, headers={"Retry-After": "96"})
    call = AsyncMock(side_effect=httpx2.HTTPStatusError("secret", request=request, response=response))
    result = await manager_with(call).call_tool("test", "query", timeout=200)
    assert json.loads(result)["code"] == code and "secret" not in result and call.await_count == 1


@pytest.mark.parametrize("code", ["maxlag", "ratelimited"])
async def test_wikidata_http_200_retry_after_exceeds_logical_deadline(monkeypatch, code):
    response = httpx2.Response(
        200, request=httpx2.Request("GET", WIKI_URL), headers={"Retry-After": "120"},
        json={"error": {"code": code, "info": "private details"}},
    )
    get = AsyncMock(return_value=response)
    client = AsyncMock()
    client.__aenter__.return_value = SimpleNamespace(get=get)
    monkeypatch.setenv("WIKIDATA_USER_AGENT", "OfflineTest/1.0 (test@example.invalid)")
    monkeypatch.setattr(httpx2, "AsyncClient", Mock(return_value=client))
    sleep = AsyncMock()
    monkeypatch.setattr(policy, "asyncio", Mock(wraps=asyncio, sleep=sleep))

    async def bridge(name, *, arguments):
        return await upstreams._call(destination, arguments["city"])

    call = AsyncMock(side_effect=bridge)
    raw = await manager_with(call).call_tool("test", DESTINATION, {"city": "杭州"}, timeout=200)
    result = json.loads(raw)
    assert result["code"] == "RATE_LIMITED" and result["retryable"] is True
    assert result["retry_after"] == 120 and "private details" not in raw
    call.assert_awaited_once_with(DESTINATION, arguments={"city": "杭州"})
    assert get.await_count == 1 and get.await_args.args == (WIKI_URL,)
    sleep.assert_not_awaited()


@pytest.mark.parametrize(("header", "expected"), [("0", 0), ("7", 7), ("bad", 5), (None, 5)])
async def test_wikidata_business_limit_delay(header, expected):
    response = httpx2.Response(
        200, request=httpx2.Request("GET", WIKI_URL),
        headers={} if header is None else {"Retry-After": header},
        json={"error": {"code": "maxlag"}},
    )
    with pytest.raises(SourceFailure) as failure:
        await destination(SimpleNamespace(get=AsyncMock(return_value=response)), "杭州")
    assert failure.value.code == "RATE_LIMITED" and failure.value.retry_after == expected


async def test_single_monotonic_budget(monkeypatch):
    now = 40.0
    delays = []

    async def sleep(seconds):
        nonlocal now
        delays.append(seconds)
        now += seconds

    async def initialize():
        nonlocal now
        now += 50
        manager._initialized = True

    async def call(*args, **kwargs):
        nonlocal now
        now += 20
        return SourceFailure("RATE_LIMITED", retry_after=3).json()

    monkeypatch.setattr(policy, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(policy, "asyncio", Mock(wraps=asyncio, sleep=sleep))
    manager = manager_with(call)
    manager._initialized = False
    manager.initialize = initialize
    result = await manager.call_tool("test", "query", timeout=150)
    assert json.loads(result)["code"] == "RATE_LIMITED"
    assert now == 133 and delays == [3]


async def test_deadline_and_cancellation_do_not_publish_late():
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def call(*args, **kwargs):
        calls.append(args)
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()
        return '{"temperature_max_c":10}'

    run = run_for(call)
    result, = await run.query("gaode_weather", {"city": "杭州"}, timeout=0.04)
    assert result["error"]["code"] == "TIMEOUT"
    started.clear()
    task = asyncio.create_task(run.query("gaode_weather", {"city": "南京"}))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    await asyncio.sleep(0.02)
    assert run.sources["items"] == [result] and len(calls) == 2


async def test_http_mapping_and_city_disambiguation():
    place = dict(name="杭州", id=7, country_code="CN", feature_code="PPLA", latitude=30, longitude=120)
    bodies = {
        GEO_URL: {"results": [place]},
        FORECAST_URL: {"daily": {"time": [DAY], "temperature_2m_max": [12], "temperature_2m_min": [9]},
                       "daily_units": {"temperature_2m_max": "°C", "temperature_2m_min": "°C"}},
        WIKI_URL: {"success": 1, "search": [{"id": "Q123", "label": "杭州市", "description": "浙江省省会"}]},
    }

    async def get(url, *, params, timeout):
        assert timeout <= 15
        return httpx2.Response(200, json=bodies[url], request=httpx2.Request("GET", url))

    client = SimpleNamespace(get=get)
    assert (await weather(client, "杭州市", DAY, today=TODAY))["temperature_max_c"] == 12
    assert (await destination(client, "杭州"))["entity_id"] == "Q123"
    bodies[FORECAST_URL]["daily"]["time"] = ["2026-12-12"]
    with pytest.raises(SourceFailure) as failure:
        await weather(client, "杭州", DAY, today=TODAY)
    assert failure.value.code == "INVALID_RESPONSE"
    bodies[GEO_URL]["results"].append(dict(place, id=8))
    with pytest.raises(SourceFailure) as failure:
        await weather(client, "杭州", DAY, today=TODAY)
    assert failure.value.code == "INVALID_ARGUMENT"


async def test_config_inference_idempotence_and_duplicate(tmp_path):
    config = tmp_path / "config.json"
    entries = [{"name": "A", "url": ""}, {"name": "B", "command": "unused", "enabled": False}]
    config.write_text(json.dumps({"mcp_servers": entries}))
    manager = MCPManager(config)
    a, b = await asyncio.gather(manager.initialize(), manager.initialize())
    assert a == b and a["B"].transport == "stdio" and a["A"].transport == "sse"
    assert not manager._owners
    await manager.aclose()
    config.write_text(json.dumps({"mcp_servers": entries * 2}))
    with pytest.raises(ValueError):
        await manager.initialize()


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("paths", [
    None, {}, "bad", [None], [{}], [{"duration": 600}],
    [{"distance": "失效", "duration": "600"}], [{"distance": False}],
    [{"distance": -1}], [{"distance": "NaN"}], [{"distance": float("inf")}],
    [{"distance": 100, "duration": None}], [{"distance": 100, "duration": "Infinity"}],
    [{"distance": 100, "duration": -2}], [{"distance": 100, "duration": True}],
    [{"distance": 100, "duration": 600}, {"distance": 120, "duration": "未知"}],
])
async def test_bad_driving_paths_keep_successful_rail_evidence(nested, paths):
    body = {"paths": paths}
    raw = json.dumps({"route": body} if nested else body)
    assert not tool_result_ok(raw)
    calls = []

    async def call(server, name, args, **kwargs):
        calls.append(name)
        return {
            "get-stations-code-in-city": "{}", "get-tickets": "G1 上海 -> 杭州",
            "maps_geo": '{"location":"120,30"}', "maps_direction_driving": raw,
        }[name]

    run = run_for(call)
    train, driving = await run.query("train_query", {"origin": "上海市", "destination": "杭州市", "date": DAY})
    assert train["status"] == "ok" and train["data"]["text"] == "G1 上海 -> 杭州"
    assert driving["target"] == train["target"] == {"origin": "上海", "destination": "杭州"}
    assert driving["source"] == "gaode" and driving["status"] == "error"
    assert driving["error"] == SourceFailure("INVALID_RESPONSE").detail()
    assert driving["data"] is None and driving["valid_date"] is None
    assert run.sources["aggregate_status"] == "partial"
    assert run.sources["failed_ids"] == [driving["evidence_id"]]
    with pytest.raises(ValueError, match="SOURCE_NOT_RETRYABLE"):
        await run.retry_source(driving["evidence_id"])
    assert calls.count("get-tickets") == calls.count("maps_direction_driving") == 1


@pytest.mark.parametrize(("body", "code"), [
    ({"route": "invalid"}, "INVALID_RESPONSE"),
    ({"route": {}}, "INVALID_RESPONSE"),
    ({"route": {"paths": []}}, "EMPTY_RESULT"),
    ({"paths": []}, "EMPTY_RESULT"),
    ({"paths": [{"distance": "190000"}]}, None),
    ({"route": {"paths": [{"distance": 190000, "duration": "7200.5", "tolls": "30"}]}}, None),
])
async def test_driving_path_shapes(body, code):
    raw = json.dumps(body)
    assert tool_result_ok(raw) is (code is None)
    run = run_for(AsyncMock(return_value=raw))
    item, = await run.query("gaode_driving", {"origin": "121.47,31.23", "destination": "120.15,30.28"})
    assert "121.47" not in str(item["target"]) and "120.15" not in str(item["target"])
    if code:
        assert item["error"] == SourceFailure(code).detail()
        assert run.sources["failed_ids"] == [item["evidence_id"]]
    else:
        assert item["status"] == "ok" and item["data"] == body


async def test_driving_retry_never_repeats_train():
    calls = []

    async def call(server, name, args, **kwargs):
        calls.append(name)
        if name == "get-stations-code-in-city":
            return "{}"
        if name == "get-tickets":
            return "G1"
        if name == "maps_geo":
            return '{"location":"120,30"}'
        assert name == "maps_direction_driving"
        if calls.count(name) == 1:
            return SourceFailure("TIMEOUT").json()
        return '{"distance_km":190}'

    run = run_for(call)
    train, driving = await run.query("train_query", {"origin": "上海", "destination": "杭州", "date": DAY})
    assert train["status"] == "ok" and driving["error"]["code"] == "TIMEOUT"
    retry = await run.retry_source(driving["evidence_id"])
    assert retry["source"] == "gaode" and retry["data"]["distance_km"] == 190
    assert calls.count("get-tickets") == 1 and calls.count("maps_direction_driving") == 2
    assert run.sources["aggregate_status"] == "partial"


async def test_local_vector_hit_and_fallback(tmp_path):
    rag = TravelRAG(tmp_path / "db", tmp_path, Settings(openai_api_key="", _env_file=None))
    store = rag._vector_store = Mock()
    store.similarity_search.return_value = [SimpleNamespace(page_content="西湖", metadata={"source": "杭州.md"})]
    tools = build_travel_tools(Mock(), rag)
    hit, = await SourceRun(tools).query("rag_search", {"query": "杭州"})
    assert hit["status"] == "ok" and "西湖" in hit["data"]["text"]
    store.similarity_search.side_effect = ConnectionError()
    (tmp_path / "guide.txt").write_text("杭州灵隐寺")
    local, = await SourceRun(tools).query("rag_search", {"query": "杭州"})
    assert local["status"] == "ok" and "灵隐寺" in local["data"]["text"]


async def test_real_deadline_cancels_backoff():
    call = AsyncMock(side_effect=ConnectionError())
    manager = manager_with(call)
    task = asyncio.create_task(manager.call_tool("test", "query", timeout=10))
    await asyncio.sleep(0.03)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert call.await_count == 1


async def test_health_default_never_calls_business_tool():
    import runpy
    from pathlib import Path

    check = runpy.run_path(str(Path(__file__).resolve().parents[1] / "check_mcp_health.py"))["check"]
    manager = Mock(initialize=AsyncMock(), get_statuses=Mock(return_value={}),
                   call_tool=AsyncMock(), list_tools=AsyncMock(return_value=[WEATHER, DESTINATION]))
    assert await check(manager) == []
    manager.call_tool.assert_not_awaited()
    manager.call_tool.return_value = SourceFailure("DISABLED").json()
    result = await check(manager, "weather")
    assert result["tools/list"] == [WEATHER, DESTINATION]
    assert manager.call_tool.await_count == 1
    assert manager.call_tool.await_args.args[:2] == (SERVER, WEATHER)


@pytest.mark.parametrize("bad", ["", "not-json", "{bad", '{"city":"南京","temperature_max_c":3}', "[]"])
async def test_invalid_weather_response_is_not_a_fact(bad):
    run = run_for(AsyncMock(return_value=bad))
    item, = await run.query(WEATHER, {"city": "杭州", "target_date": DAY})
    assert item["status"] != "ok" and item["data"] is None and not item["error"]["retryable"]


async def test_parallel_runs_do_not_share_cache():
    call = AsyncMock(return_value='{"city":"杭州","valid_date":"2026-12-13","temperature_max_c":3}')
    run = run_for(call)
    args = {"city": "杭州", "target_date": DAY}
    first, duplicate, another = await asyncio.gather(
        run.query(WEATHER, args), run.query(WEATHER, dict(args, city="杭州市")), run_for(call).query(WEATHER, args))
    assert call.await_count == 2 and first == duplicate and first != another
    assert len(run.sources["items"]) == 1


@pytest.mark.parametrize(("name", "key", "first", "second", "target_key"), [
    ("rag_search", "query", "杭州 美食", "杭州 景点", "topic"),
    ("web_search", "query", "杭州 门票", "杭州 开放时间", "topic"),
    ("gaode_geo", "address", "杭州西湖", "杭州西溪", "place"),
    ("gaode_poi_search", "keywords", "博物馆", "图书馆", "place"),
    ("gaode_hotel_search", "keywords", "经济型酒店", "高端酒店", "place"),
    ("lucky_day", "date", DAY, "2026-12-14", "date"),
])
async def test_failed_targets_are_distinct_and_redacted(name, key, first, second, target_key):
    call = AsyncMock(side_effect=TimeoutError("secret"))
    rag = Mock(search=AsyncMock(side_effect=TimeoutError("secret")))
    run = SourceRun(build_travel_tools(Mock(call_tool=call), rag, include_web_search=True))

    def args(value):
        if key != "date":
            value += " 13800000000 user@example.invalid token=secret"
        return {key: value, **({"city": "杭州市"} if key == "keywords" else {})}

    a, = await run.query(name, args(first))
    b, = await run.query(name, args(second))
    duplicate, = await run.query(name, args(first))
    assert duplicate == a
    assert a["target"][target_key] != b["target"][target_key]
    assert a["target"][target_key] != "未指定"
    if key == "keywords":
        assert a["target"]["city"] == b["target"]["city"] == "杭州"
    if key == "date":
        assert a["target"] == {"date": first} and a["target_date"] == first
    collection = SourceCollection.model_validate(run.sources)
    assert collection.failed_ids == [a["evidence_id"], b["evidence_id"]]
    assert all(item.data is None and item.error.code == "TIMEOUT" for item in collection.items)
    for private in ("13800000000", "user@", "secret", "token="):
        assert private not in collection.model_dump_json()


async def test_invalid_arguments_preserve_safe_components_without_calling():
    call = AsyncMock()
    run = run_for(call)
    a, = await run.query(WEATHER, {"city": "杭州市", "target_date": DAY, "token": "secret"})
    b, = await run.query(WEATHER, {"city": "token=secret", "target_date": "bad"})
    c, = await run.query("lucky_day", {"date": "2026-02-30"})
    assert a["target"] == {"city": "杭州"} and a["target_date"] == DAY
    assert b["target"]["city"] and b["target_date"] is None
    assert c["target"]["topic"] and c["target_date"] is None
    assert "secret" not in str(run.sources)
    assert all(item["error"]["code"] == "INVALID_ARGUMENT" for item in run.sources["items"])
    call.assert_not_awaited()


async def test_fixed_queries_return_public_collections_and_do_not_need_model_selection():
    call = AsyncMock(return_value=SourceFailure("NOT_CONFIGURED").json())
    tools = build_travel_tools(Mock(call_tool=call), Mock())
    run = SourceRun({tool.name: tool for tool in tools})
    request = TripRequest(destinations=["杭州", "南京"], travel_date=DAY, travel_days=1)
    sources = await run.collect_required(request)
    assert SourceCollection.model_validate(sources).aggregate_status == "unavailable"
    assert len(sources["failed_ids"]) == 4
    assert {(s["category"], s["target"]["city"], s["target_date"]) for s in sources["items"]} == {
        ("weather", "杭州", DAY), ("weather", "南京", DAY),
        ("destination", "杭州", None), ("destination", "南京", None),
    }
    single = await run.query_collection(WEATHER, {"city": "杭州市", "target_date": DAY})
    assert len(single["items"]) == 1 and single["failed_ids"][0] in sources["failed_ids"]
    assert run.sources == sources and call.await_count == 4
    call.assert_any_await(SERVER, WEATHER, {"city": "杭州", "target_date": DAY})
    call.assert_any_await(SERVER, DESTINATION, {"city": "南京"})


async def test_saved_lookup_rebinds_to_active_tools_and_rejects_forged_targets():
    from travel_agent.graph import SourceRetryError, retry_source

    old_call = AsyncMock(side_effect=TimeoutError)
    run = run_for(old_call)
    sources = await run.query_collection(WEATHER, {"city": "杭州市", "target_date": DAY})
    original, = sources["items"]
    eid = original["evidence_id"]
    context = run.retry_context()
    # The saved context is a snapshot, independent of later calls and of the old manager.
    other, = await run.query(WEATHER, {"city": "南京", "target_date": DAY})
    new_call = AsyncMock(side_effect=[
        SourceFailure("TIMEOUT").json(),
        json.dumps(dict(city="杭州", valid_date=DAY, temperature_max_c=12,
                        url="https://open-meteo.com/", attribution="Open-Meteo")),
    ])
    lookup = context.bind(build_travel_tools(Mock(call_tool=new_call), Mock()))
    now = asyncio.get_running_loop().time()
    for invalid in (other, dict(original, target={"city": "南京"}), dict(original, target_date="2026-12-14")):
        with pytest.raises(ValueError, match="SOURCE_NOT_RETRYABLE"):
            await lookup(invalid, deadline=now + 10)
    with pytest.raises(TimeoutError):
        await lookup(original, deadline=now)
    new_call.assert_not_awaited()
    base = {"sources": sources, "itinerary": None}
    with pytest.raises(SourceRetryError) as exc:
        await retry_source(base, eid, lookup=lookup)
    assert exc.value.code == "TIMEOUT" and exc.value.retryable
    result = await retry_source(base, eid, lookup=lookup)
    fresh, = result["sources"]["items"]
    assert result["updated_evidence_id"] == fresh["evidence_id"] == eid
    assert fresh["status"] == "ok" and fresh["attribution"] == "Open-Meteo"
    assert fresh["url"] == "https://open-meteo.com/"
    assert result["sources"]["aggregate_status"] == "ok" and original["status"] == "error"
    assert old_call.await_count == new_call.await_count == 2
    for invocation in new_call.await_args_list:
        assert invocation.args == (SERVER, WEATHER, {"city": "杭州", "target_date": DAY})


async def test_train_retry_never_repeats_driving():
    calls = []

    async def call(server, name, args, **kwargs):
        calls.append((server, name))
        if name == "get-stations-code-in-city":
            return "{}"
        if name == "maps_geo":
            return '{"location":"120,30"}'
        if name == "maps_direction_driving":
            return '{"distance_km":190}'
        assert name == "get-tickets" and args["date"] == DAY
        return SourceFailure("TIMEOUT").json() if calls.count((server, name)) == 1 else "G1"

    run = run_for(call)
    train, driving = await run.query("train_query", {"origin": "上海", "destination": "杭州", "date": DAY})
    assert driving["status"] == "ok" and train["error"]["code"] == "TIMEOUT"
    before = len(calls)
    updated = await run.lookup(train, deadline=asyncio.get_running_loop().time() + 5)
    assert updated["status"] == "ok" and updated["evidence_id"] == train["evidence_id"]
    assert all(server == "12306 Server" for server, _ in calls[before:])
    assert calls.count(("12306 Server", "get-tickets")) == 2
    assert run.sources["items"] == [train, driving]


async def test_combined_timeout_keeps_completed_branch_and_reuses_its_evidence():
    calls = []

    async def call(server, name, args, **kwargs):
        calls.append(name)
        if name == "get-stations-code-in-city":
            return "{}"
        if name == "get-tickets":
            await asyncio.Event().wait()
        if name == "maps_geo":
            return '{"location":"120,30"}'
        assert name == "maps_direction_driving"
        return '{"distance_km":190}'

    run = run_for(call)
    route = {"origin": "上海", "destination": "杭州"}
    train, driving = await run.query("train_query", dict(route, date=DAY), timeout=0.25)
    assert train["error"]["code"] == "TIMEOUT" and train["target_date"] == DAY
    assert driving["data"]["distance_km"] == 190 and driving["target"] == route
    assert await run.query("gaode_driving", route) == [driving]
    assert calls.count("maps_direction_driving") == calls.count("get-tickets") == 1
    assert run.sources["aggregate_status"] == "partial"


async def test_private_query_is_replayed_from_snapshot_only():
    call = AsyncMock(side_effect=[SourceFailure("TIMEOUT").json(), '{"results":["西湖"]}'])
    tools = build_travel_tools(Mock(call_tool=call), Mock(), include_web_search=True)
    run = SourceRun(tools)
    private = "杭州旅游攻略 user@example.invalid"
    args = {"query": f"  {private}  "}
    failed, = await run.query("web_search", args)
    args["query"] = "南京"
    context = run.retry_context()
    assert "user@" not in str(failed) and "user@" not in repr(context)
    result = await context.bind(tools)(failed, deadline=asyncio.get_running_loop().time() + 5)
    assert result["target"] == failed["target"] and result["status"] == "ok"
    assert call.await_count == 2
    assert call.await_args.args == ("biying Server", "bing_search", {"query": private})


@pytest.mark.parametrize(("name", "body"), [
    ("gaode_poi_search", {"status": "1", "count": "0", "pois": []}),
    ("gaode_hotel_search", {"pois": [], "info": "OK"}),
    ("gaode_hotel_search", {"results": []}),
    ("gaode_weather", {"city": "杭州市", "forecasts": []}),
    ("gaode_weather", {"forecasts": [{"city": "杭州", "casts": []}]}),
    ("gaode_weather", {"city": "杭州", "casts": []}),
    ("gaode_weather", {"lives": []}),
])
async def test_gaode_empty_response_keeps_failed_target(name, body):
    raw = json.dumps(body)
    assert not tool_result_ok(raw)
    call = AsyncMock(return_value=raw)
    run = run_for(call)
    args = {"city": "杭州市"}
    if name != "gaode_weather":
        args["keywords"] = "西湖附近 13800000000"
    item, = await run.query(name, args)
    assert item["target"]["city"] == "杭州"
    if "keywords" in args:
        assert item["target"]["place"] and "13800000000" not in str(item)
    assert item["status"] == "empty" and item["error"] == SourceFailure("EMPTY_RESULT").detail()
    assert item["valid_date"] is item["target_date"] is item["data"] is None
    assert run.sources["failed_ids"] == [item["evidence_id"]]
    assert run.sources["aggregate_status"] == "unavailable"
    with pytest.raises(ValueError, match="SOURCE_NOT_RETRYABLE"):
        await run.retry_source(item["evidence_id"])
    assert call.await_count == 1


@pytest.mark.parametrize(("name", "body"), [
    ("gaode_poi_search", {"pois": [{}]}),
    ("gaode_hotel_search", {"pois": [{"name": "酒店", "cityname": "南京市"}]}),
    ("gaode_poi_search", {"pois": "not a list"}),
    ("gaode_weather", {"city": "南京市", "forecasts": [{"date": DAY, "daytemp": "13"}]}),
    ("gaode_weather", {"forecasts": [{"city": "南京", "casts": [{"date": DAY, "daytemp": 13}]}]}),
    ("gaode_weather", {"city": "杭州", "casts": [{"city": "南京", "date": DAY, "daytemp": 13}]}),
    ("gaode_weather", {"city": "杭州", "forecasts": [{"casts": None}]}),
    ("gaode_weather", {"city": "杭州", "forecasts": [{"date": "2026-02-29", "daytemp": 12}]}),
    ("gaode_weather", {"city": "杭州", "forecasts": [{"date": DAY, "daytemp": "NaN"}]}),
    ("gaode_weather", {"city": "杭州", "forecasts": [{"date": DAY}]}),
    ("gaode_weather", {"city": "杭州", "forecasts": [False]}),
    ("gaode_weather", {"city": "杭州", "count": "1"}),
])
async def test_gaode_mismatch_or_malformed_response_is_not_evidence(name, body):
    args = {"city": "杭州"}
    if name != "gaode_weather":
        args["keywords"] = "西湖"
    run = run_for(AsyncMock(return_value=json.dumps(body)))
    item, = await run.query(name, args)
    assert item["error"] == SourceFailure("INVALID_RESPONSE").detail()
    assert item["status"] == "error" and item["target"]["city"] == "杭州"
    assert item["data"] is None and item["valid_date"] is None
    assert run.sources["failed_ids"] == [item["evidence_id"]]


@pytest.mark.parametrize("nested", [True, False])
async def test_gaode_daily_conflict_preserves_other_dates_and_timeout(nested):
    later = "2026-12-14"
    casts = [{"date": later, "daytemp": "12", "nighttemp": "-1"},
             {"date": DAY, "dayweather": "晴", "daytemp": "18", "nighttemp": "3.5"}]
    body = ({"forecasts": [{"city": "杭州市", "casts": casts}]} if nested
            else {"city": "杭州", "forecasts": casts})
    raw = json.dumps(body)
    assert tool_result_ok(raw)
    call = AsyncMock(side_effect=[
        raw, json.dumps(dict(city="杭州", valid_date=DAY, temperature_max_c=12)),
        json.dumps(dict(city="杭州", valid_date=later, temperature_max_c=12)),
        SourceFailure("TIMEOUT").json(),
    ])
    run = run_for(call)
    first, second = await run.query("gaode_weather", {"city": "杭州市"})
    assert await run.query("gaode_weather", {"city": "杭州"}) == [first, second]
    for item, row in zip((first, second), reversed(casts), strict=True):
        assert item["target"] == {"city": "杭州"} and item["source"] == "gaode"
        assert item["valid_date"] == item["target_date"] == row["date"]
        assert item["data"]["temperature_max_c"] == float(row["daytemp"])
        assert item["data"]["temperature_min_c"] == float(row["nighttemp"])
        assert item["data"]["forecasts"] == [row]
    peer, = await run.query(WEATHER, {"city": "杭州", "target_date": DAY})
    await run.query(WEATHER, {"city": "杭州", "target_date": later})
    failed, = await run.query(WEATHER, {"city": "南京", "target_date": DAY})
    result = run.sources
    assert call.await_count == 4 and len(result["items"]) == 5
    assert result["aggregate_status"] == "conflict"
    assert result["failed_ids"] == [failed["evidence_id"]]
    assert failed["error"]["code"] == "TIMEOUT" and failed["target"] == {"city": "南京"}
    assert result["conflicts"] == [{
        "category": "weather", "target": {"city": "杭州"}, "field": "temperature_max_c",
        "valid_date": DAY, "verified_value": None,
        "values": [{"evidence_id": first["evidence_id"], "value": 18},
                   {"evidence_id": peer["evidence_id"], "value": 12}],
    }]


async def test_gaode_malformed_temperature_isolated_to_its_own_date():
    raw = json.dumps({"city": "杭州", "casts": [
        {"date": DAY, "daytemp": "0"}, {"date": "2026-12-14", "daytemp": "异常"},
    ]})
    run = run_for(AsyncMock(return_value=raw))
    valid, invalid = await run.query("gaode_weather", {"city": "杭州"})
    assert valid["valid_date"] == DAY and valid["data"]["temperature_max_c"] == 0
    assert invalid["target_date"] == "2026-12-14" and invalid["valid_date"] is None
    assert invalid["error"]["code"] == "INVALID_RESPONSE"
    assert run.sources["aggregate_status"] == "partial"
    assert run.sources["failed_ids"] == [invalid["evidence_id"]]


async def test_gaode_live_reading_is_not_a_daily_high():
    raw = json.dumps({"lives": [{"city": "杭州市", "temperature": "8", "reporttime": DAY + " 07:00:00"}]})
    item, = await run_for(AsyncMock(return_value=raw)).query("gaode_weather", {"city": "杭州"})
    assert item["valid_date"] == DAY and item["data"]["temperature_c"] == 8
    assert "temperature_max_c" not in item["data"] and "temperature_min_c" not in item["data"]


async def test_undated_weather_retry_keeps_one_slot_and_other_private_targets():
    from travel_agent.graph import SourceSession, retry_source

    old = AsyncMock(side_effect=TimeoutError)
    session = SourceSession()
    run = session.bind(build_travel_tools(Mock(call_tool=old), Mock()))
    weather_item, = await run.query("gaode_weather", {"city": "杭州市"})
    private = {"origin": "120.1,30.2", "destination": "120.2,30.3"}
    driving, = await run.query("gaode_driving", private)
    context = session.run.retry_context()
    base = {"sources": run.sources, "itinerary": None}
    assert "120.1" not in str(base) and "120.1" not in repr(context)
    active = AsyncMock(side_effect=[
        json.dumps({"city": "杭州", "casts": [{"date": DAY, "daytemp": 13},
                                              {"date": "2026-12-14", "daytemp": 10}]}),
        '{"distance_km": 12}',
    ])
    tools = build_travel_tools(Mock(call_tool=active), Mock())
    updated = await retry_source(base, weather_item["evidence_id"], lookup=context.bind(tools))
    active.assert_awaited_once_with("Gaode Server", "maps_weather", {"city": "杭州"})
    fresh, unchanged = updated["sources"]["items"]
    assert fresh["kind"] == "reference" and fresh["evidence_id"] == weather_item["evidence_id"]
    assert fresh["target_date"] is fresh["valid_date"] is None
    assert "temperature_max_c" not in fresh["data"]
    assert [day["valid_date"] for day in fresh["data"]["days"]] == [DAY, "2026-12-14"]
    assert unchanged == driving and updated["sources"]["failed_ids"] == [driving["evidence_id"]]
    final = await retry_source(updated, driving["evidence_id"], lookup=context.bind(tools))
    assert active.await_args.args == ("Gaode Server", "maps_direction_driving", private)
    assert active.await_count == old.await_count == 2 and base["sources"] == run.sources
    assert final["sources"]["aggregate_status"] == "ok"
