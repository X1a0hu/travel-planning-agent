"""规划侧的跨模块边界。模拟工具数据不作为上游查询证据。"""

import json
from copy import deepcopy
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from travel_agent.contracts import Itinerary, PlanningResult, TripPatch
from travel_agent.graph import (
    SourceRetryError, SourceSession, TripRequest, build_travel_graph, invoke_travel_graph, project_result,
    retry_source, stream_travel_graph,
)
from travel_agent.graph.itinerary import InvalidPlan, compare_budget
from travel_agent.graph.research import collection
from travel_agent.graph.state import TripRequest as StateRequest, contracts
from travel_agent.tools import build_travel_tools
from travel_agent.tools.upstreams import DESTINATION, SERVER, WEATHER


def plan(n=3, cities=("杭州",), *, total=1800, limit=None, suggested=False, start=None):
    days = []
    for i in range(n):
        city = cities[i % len(cities)]
        days.append({
            "day_index": i + 1, "city": city,
            "date": (start + timedelta(days=i)).isoformat() if start else None,
            "activities": [{"title": "游览", "city": city, "kind": "generated", "evidence_ids": []}],
            "transport": [{"title": "公共交通", "kind": "generated", "evidence_ids": []}],
            "accommodation": {"title": "经济型酒店", "kind": "generated", "evidence_ids": []},
            "evidence_ids": [],
        })
    return {
        "day_count": n, "day_count_source": "suggested" if suggested else "user",
        "days": days,
        "budget": {"currency": "CNY", "limit": limit, "estimated_total": total, "traveler_count": 2,
                   "breakdown": {"交通": 400, "餐饮": 500, "住宿": total - 900}},
    }


def source(key="w", category="weather", failed=False):
    return {
        "evidence_id": key, "target": {"city": "杭州"}, "source": category, "category": category,
        "transport": "http", "kind": "live", "queried_at": "2026-12-12T10:00:00+08:00",
        "target_date": "2026-12-13" if category == "weather" else None,
        "valid_date": None if failed or category != "weather" else "2026-12-13",
        "status": "error" if failed else "ok",
        "data": None if failed else {"description": "测试资料"},
        "error": {"code": "TIMEOUT", "message": "超时", "retryable": True} if failed else None,
    }


class Chat:
    def __init__(self, requests, plans):
        self.requests = iter(requests)
        self.plans = iter(plans)

    def with_structured_output(self, schema):
        async def generate(_):
            if schema is TripPatch:
                return schema.model_validate(next(self.requests))
            assert schema is Itinerary
            return schema.model_validate(next(self.plans))
        return Mock(ainvoke=generate)

    async def ainvoke(self, messages):
        return AIMessage("调研结束")

    def bind_tools(self, tools):
        return self


def graph_for(requests, plans, tools=()):
    return build_travel_graph(
        chat_model=Chat(requests, plans), tools=tools,
        today=lambda: date(2026, 12, 12),
        r1_planner=Mock(plan=AsyncMock(return_value=(None, "未配置推理模型"))),
    )


def public_result(data):
    return PlanningResult.model_validate({k: data[k] for k in PlanningResult.model_fields if k in data})


def test_request_identity_and_defaults():
    assert TripRequest is StateRequest
    assert TripRequest is contracts.TripRequest
    req = TripRequest(destinations="杭州")
    assert req.destinations == ["杭州"] and req.travel_days == req.budget == 0
    assert req.is_round_trip and not req.is_new_trip


@pytest.mark.parametrize("limit", [None, 2000])
@pytest.mark.parametrize("origin_patch", [
    TripRequest(destinations=["上海市"]).model_dump(),
    {"destinations": ["上海"], "is_new_trip": True},
])
async def test_three_turns_and_new_trip(limit, origin_patch):
    call = AsyncMock(return_value=json.dumps({"city": "杭州", "entity_id": "Q4970"}))
    first = {"destinations": "杭州", "travel_days": 3, "budget": limit or 0,
             "preferences": ["两人"], "is_round_trip": False}
    graph = graph_for(
        [first, origin_patch,
         TripRequest(budget=1200, travel_days=1, destinations=["南京"]).model_dump(),
         {"is_new_trip": True, "destinations": ["青岛"], "travel_days": 2}],
        [plan(limit=limit), plan(total=1500, limit=limit)],
        build_travel_tools(Mock(call_tool=call), Mock()),
    )
    async def ask(message):
        return await invoke_travel_graph(graph, message, thread_id="t")
    question = await ask("去杭州玩三天")
    assert question["missing_fields"] == ["出发地"] and question["missing_field_codes"] == ["origin"]
    assert question["tool_trace"] == [] and question["itinerary"] is None
    call.assert_not_awaited()
    assert public_result(question).query_mode == "clarify"
    previous = await ask("上海")
    assert previous["trip_request"] == TripRequest(**first, origin="上海").model_dump()
    assert previous["itinerary"]["day_count"] == 3
    assert public_result(previous).itinerary.budget.estimated_total == 1800
    call.assert_awaited_once_with(SERVER, DESTINATION, {"city": "杭州"})
    updated = await ask("压缩预算")
    assert updated["trip_request"] == previous["trip_request"] == TripRequest(**first, origin="上海").model_dump()
    assert updated["itinerary"]["budget"]["estimated_total"] == 1500
    assert updated["savings"] == 300 and updated["savings_items"] == [
        {"category": "住宿", "before": 900, "after": 600, "delta": 300}
    ]
    result = public_result(updated)
    assert result.itinerary.budget.traveler_count == 2 and result.itinerary.budget.limit == limit
    assert result.itinerary.budget.breakdown["住宿"] == 600
    assert "按 2 人估算" in result.final_answer and "净省 300" in result.final_answer
    evidence, = result.sources.items
    assert evidence.status == "ok" and evidence.data["entity_id"] == "Q4970"
    assert evidence.evidence_id != previous["sources"]["items"][0]["evidence_id"]
    assert all(day.evidence_ids == [evidence.evidence_id] for day in result.itinerary.days)
    assert call.await_count == 2
    fresh = await ask("换个行程，去青岛两天")
    assert fresh["itinerary"] is None and fresh["r1_strategy"] is None
    assert fresh["sources"]["items"] == [] and len(fresh["messages"]) == 2
    assert fresh["trip_request"] == TripRequest(is_new_trip=True, destinations=["青岛"], travel_days=2).model_dump()
    assert call.await_count == 2


async def test_explicit_new_trip_while_awaiting_origin():
    fresh = {"is_new_trip": True, "destinations": ["上海"], "travel_days": 2}
    graph = graph_for([{"destinations": ["杭州"], "travel_days": 3, "budget": 2000}, fresh], [])
    first = await invoke_travel_graph(graph, "杭州三天，预算2000元", thread_id="change")
    assert first["missing_fields"] == ["出发地"]
    changed = await invoke_travel_graph(graph, "换个行程，去上海两天", thread_id="change")
    assert changed["trip_request"] == TripRequest(**fresh).model_dump()


async def test_explicit_patch_clears_and_default_values_across_turns():
    start = date(2026, 12, 20)
    original = TripRequest(
        origin="上海", destinations="杭州", travel_days=3, budget=2000, travel_date=start.isoformat(),
        has_special_needs=True, is_round_trip=False, preferences=["两人", "素食"],
    )
    graph = graph_for(
        [original.model_dump(), {"budget": None}, {"travel_date": None},
         {"has_special_needs": False}, {"is_round_trip": True}, {}],
        [plan(limit=2000, start=start), plan(start=start), plan(), plan(), plan(), plan(total=1500)],
    )
    expected = original.model_dump()
    for query, change in [
        ("上海去杭州三天，两人素食，单程，需要特殊照顾，12月20日出发，预算2000元", {}),
        ("费用不设上限了", {"budget": 0}),
        ("出发的日子我以后再选", {"travel_date": ""}),
        ("不用特别照顾了", {"has_special_needs": False}),
        ("回来的路也安排上", {"is_round_trip": True}),
        ("压缩预算", {}),
    ]:
        expected.update(change)
        state = await invoke_travel_graph(graph, query, thread_id="patch")
        assert state["error"] is None
        result = public_result(state)
        assert result.trip_request.model_dump() == expected
        assert result.itinerary.budget.limit == (expected["budget"] or None)
        assert result.itinerary.days[0].date == (start if expected["travel_date"] else None)
    assert state["savings"] == 300


@pytest.mark.parametrize("all_failed", [False, True])
async def test_assembled_sources_one_step_suggested_route(monkeypatch, all_failed):
    """仅替换 MCP 网络边界。实际工具装配、参数校验、错误映射及证据引用共同运行。"""
    monkeypatch.setattr("travel_agent.tools.travel_tools._railway_today", lambda: date(2026, 12, 12))
    calls = []

    async def upstream(server, name, args):
        calls.append((server, name, args))
        city = args["city"]
        if all_failed:
            return json.dumps({"ok": False, "error": "private", "code": "NOT_CONFIGURED"})
        if name == DESTINATION:
            return json.dumps({"city": city, "entity_id": "Q4970" if city == "杭州" else "Q16666"})
        if (city == "南京" and args["target_date"] == "2026-12-13"
                and calls.count((server, name, args)) == 1):
            raise TimeoutError("private")
        return json.dumps({"city": city, "valid_date": args["target_date"], "temperature_max_c": 12})

    proposed = plan(2, ("杭州", "南京"), suggested=True, start=date(2026, 12, 13))
    proposed["days"][0]["activities"].append({"title": "到达南京", "city": "南京"})
    graph = graph_for(
        [{"origin": "上海", "destinations": ["杭州", "南京"], "travel_date": "2026-12-13"}],
        [proposed], build_travel_tools(Mock(call_tool=upstream), Mock()),
    )
    session = SourceSession()
    events = [event async for event in stream_travel_graph(
        graph, "明天从上海去杭州再去南京", thread_id="multi", max_research_steps=1, source_session=session
    )]
    assert [kind for kind, _ in events if kind in ("done", "error")] == ["done"]
    done = events[-1][1]
    result = public_result(done)
    assert result.research_steps == 1 and result.r1_warning
    assert result.trip_request.travel_days == 0 and result.itinerary.day_count_source == "suggested"
    assert len(calls) == len(result.sources.items) == 5
    assert all(server == SERVER for server, _, _ in calls)
    assert {args["city"] for _, name, args in calls if name == DESTINATION} == {"杭州", "南京"}
    assert sorted((args["city"], args["target_date"]) for _, name, args in calls if name == WEATHER) == sorted([
        ("杭州", "2026-12-13"), ("南京", "2026-12-13"), ("南京", "2026-12-14"),
    ])
    refs = {item.evidence_id: item for item in result.sources.items}
    first, second = result.itinerary.days
    assert len(first.evidence_ids) == 4 and len(second.evidence_ids) == 2
    for day in (first, second):
        for activity in day.activities:
            assert len(activity.evidence_ids) == 2
            for key in activity.evidence_ids:
                assert key in day.evidence_ids and refs[key].target == {"city": activity.city}
                assert refs[key].target_date == (day.date if refs[key].category == "weather" else None)
    assert "private" not in str(done)
    if all_failed:
        assert result.sources.aggregate_status == "unavailable" and "当前信息无法核实" in result.final_answer
        assert set(result.sources.failed_ids) == refs.keys()
        assert all(item.data is None and item.error.code == "NOT_CONFIGURED" for item in refs.values())
        return
    assert result.sources.aggregate_status == "partial"
    failed_id, = result.sources.failed_ids
    failure = refs[failed_id]
    assert failure.target == {"city": "南京"} and failure.target_date == first.date
    assert failure.error.code == "TIMEOUT" and failure.error.retryable and failure.data is None
    assert failed_id in first.activities[1].evidence_ids and failed_id not in second.evidence_ids
    updated = await retry_source(done, failed_id, lookup=session.lookup)
    assert len(calls) == 6 and calls[-1] == (SERVER, WEATHER, {"city": "南京", "target_date": "2026-12-13"})
    assert public_result(updated).sources.aggregate_status == "ok"
    assert updated["itinerary"] == done["itinerary"] and done["sources"]["failed_ids"] == [failed_id]


@pytest.mark.parametrize("cities,scenario", [(["青岛", "大连"], "multi_destination"), (["杭州"], "complex")])
async def test_suggested_days_survive_budget_adjustment(cities, scenario):
    graph = graph_for(
        [{"origin": "上海", "destinations": cities, "has_special_needs": True}, {}, {}],
        [plan(4, cities, suggested=True), plan(2, cities, total=1300, suggested=True),
         plan(4, cities, total=1450, suggested=True)],
    )
    first = await invoke_travel_graph(graph, "带老人从上海出发", thread_id="a")
    assert first["query_mode"] == "full" and first["scenario_type"] == scenario
    assert first["itinerary"]["day_count_source"] == "suggested" and first["r1_warning"]
    bad = await invoke_travel_graph(graph, "压缩预算", thread_id="a")
    assert bad["error"]["code"] == "INVALID_ITINERARY" and bad["itinerary"] == first["itinerary"]
    assert "无法" in bad["final_answer"] and bad["savings"] is None
    revised = await invoke_travel_graph(graph, "压缩预算", thread_id="a")
    assert revised["trip_request"]["travel_days"] == 0 and revised["savings"] == 350


@pytest.mark.parametrize("invalid", ["short", "order", "dangling", "date", "city", "amount", "false_live"])
async def test_invalid_replacement_is_not_published(invalid):
    bad = plan(2 if invalid == "short" else 3)
    day = bad["days"][1]
    if invalid == "order":
        day["day_index"] = 3
    elif invalid == "dangling":
        day["accommodation"]["evidence_ids"] = ["absent"]
    elif invalid == "date":
        day["date"] = "2026-12-14"
    elif invalid == "city":
        # 公共契约允许中转城市，但不允许漏掉用户指定的目的地。
        for stop in bad["days"]:
            stop["city"] = stop["activities"][0]["city"] = "南京"
    elif invalid == "amount":
        bad["budget"]["breakdown"]["住宿"] = -50
    elif invalid == "false_live":
        day["activities"][0]["kind"] = "live"
    graph = graph_for([{"origin": "上海", "destinations": ["杭州"], "travel_days": 3}, {}],
                      [plan(), bad])
    valid = await invoke_travel_graph(graph, "上海到杭州三天", thread_id="a")
    events = [e async for e in stream_travel_graph(graph, "换住宿", thread_id="a")]
    assert [name for name, _ in events if name in ("error", "done")] == ["error"]
    assert events[-1][1]["code"] == "INVALID_ITINERARY" and events[-1][1]["commit"] is False
    saved = await graph.aget_state({"configurable": {"thread_id": "a"}})
    assert saved.values["itinerary"] == valid["itinerary"] and saved.values["sources"] == valid["sources"]


@pytest.mark.parametrize("json_fallback", [False, True])
async def test_combined_draft_errors_keep_last_valid_plan_and_evidence(json_fallback):
    bad = plan()
    del bad["days"][1]
    chat = Chat([{"origin": "上海", "destinations": "杭州", "travel_days": 3}, {}], [plan(), bad])
    upstream = AsyncMock(return_value=json.dumps({"city": "杭州", "entity_id": "Q4970"}))
    graph = build_travel_graph(chat_model=chat, tools=build_travel_tools(Mock(call_tool=upstream), Mock()))
    previous = await invoke_travel_graph(graph, "上海去杭州三天", thread_id="combined")
    assert previous["error"] is None
    old_id = previous["sources"]["items"][0]["evidence_id"]
    # 上轮编号仍在检查点中，但在本版草案中是悬空引用。
    bad["days"][0]["evidence_ids"] = [old_id]
    if json_fallback:
        structured = chat.with_structured_output

        def bind(schema):
            if schema is Itinerary:
                raise NotImplementedError
            return structured(schema)

        chat.with_structured_output = bind
        chat.ainvoke = AsyncMock(side_effect=[AIMessage("调研结束"), AIMessage(json.dumps(bad))])

    events = [event async for event in stream_travel_graph(graph, "调整第二天", thread_id="combined")]
    assert [kind for kind, _ in events if kind in ("error", "done")] == ["error"]
    error = events[-1][1]
    assert error["code"] == "INVALID_ITINERARY" and error["commit"] is False
    assert error["fields"] == ["day_count", "days", "day_index", "evidence_ids"]
    saved = (await graph.aget_state({"configurable": {"thread_id": "combined"}})).values
    assert saved["error"]["fields"] == error["fields"]
    assert saved["pending_sources"]["items"][0]["evidence_id"] != old_id
    for key in ("trip_request", "itinerary", "sources"):
        assert saved[key] == previous[key]


async def test_live_transport_cannot_use_weather_to_bypass_fare_conflict():
    def fare(key, price):
        return {
            **source(key), "category": "transport", "source": key,
            "target": {"origin": "上海", "destination": "杭州"}, "data": {"price_cny": price},
        }

    records = [fare("rail1", 50), source("w")]

    async def observations(city: str):
        """返回同日同城的交通和天气记录。"""
        return collection(records)

    tool = StructuredTool.from_function(coroutine=observations, metadata={"planning_category": "destination"})
    proposed = plan(1, start=date(2026, 12, 13))
    proposed["days"][0]["transport"][0].update(
        kind="live", origin="上海", destination="杭州", evidence_ids=["rail1", "w"],
    )
    graph = graph_for(
        [{"origin": "上海", "destinations": "杭州", "travel_days": 1, "travel_date": "2026-12-13"}, {}],
        [proposed, deepcopy(proposed)], [tool],
    )
    previous = await invoke_travel_graph(graph, "上海去杭州一天", thread_id="fare")
    assert previous["error"] is None and public_result(previous).sources.aggregate_status == "ok"
    records.append(fare("rail2", 60))
    rejected = await invoke_travel_graph(graph, "核对票价", thread_id="fare")
    conflict, = rejected["pending_sources"]["conflicts"]
    assert conflict["field"] == "price_cny"
    assert rejected["error"]["code"] == "INVALID_ITINERARY" and not rejected["error"]["commit"]
    assert rejected["error"]["fields"] == ["kind", "evidence_ids"]
    assert rejected["itinerary"] == previous["itinerary"] and rejected["sources"] == previous["sources"]


@pytest.mark.parametrize("change", ["currency", "people", "coverage", "unknown", "unchanged", "higher", "sum"])
async def test_unproven_savings_are_rejected(change):
    previous, adjusted = plan(), plan(total=1500)
    budget = adjusted["budget"]
    if change == "currency":
        budget["currency"] = "USD"
    elif change == "people":
        budget["traveler_count"] = 1
    elif change == "coverage":
        budget["estimated_total"] -= budget["breakdown"].pop("交通")
    elif change == "unknown":
        previous["budget"]["estimated_total"] = previous["budget"]["breakdown"]["交通"] = None
        budget["estimated_total"] -= budget["breakdown"]["交通"]
        budget["breakdown"]["交通"] = 0
    elif change == "sum":
        budget["estimated_total"] -= 1
    else:
        adjusted = plan(total=1800 if change == "unchanged" else 1900)
    with pytest.raises(InvalidPlan):
        compare_budget(previous, adjusted)
    graph = graph_for([{"origin": "上海", "destinations": "杭州", "travel_days": 3}, {}],
                      [previous, adjusted])
    original = await invoke_travel_graph(graph, "上海到杭州三天", thread_id="cost")
    assert original["error"] is None
    rejected = await invoke_travel_graph(graph, "压缩预算", thread_id="cost")
    assert rejected["error"]["code"] == "INVALID_ITINERARY" and not rejected["error"]["commit"]
    assert rejected["itinerary"] == original["itinerary"] and rejected["savings"] is None
    assert "无法" in rejected["final_answer"] and "净省" not in rejected["final_answer"]


async def test_public_result_allows_transit_but_rejects_destination_as_transport_evidence():
    async def destination(city: str):
        """获取资料。"""
        return source("d", "destination")

    tool = StructuredTool.from_function(coroutine=destination, metadata={"planning_category": "destination"})
    first = plan()
    first["days"][0]["city"] = "嘉兴"
    bad = deepcopy(first)
    bad["days"][1]["transport"][0].update(kind="live", evidence_ids=["d"])
    graph = graph_for([{"origin": "上海", "destinations": "杭州", "travel_days": 3}, {}],
                      [first, bad], [tool])
    original = await invoke_travel_graph(graph, "上海到杭州三天", thread_id="transit")
    assert public_result(original).itinerary.days[0].city == "嘉兴"
    rejected = await invoke_travel_graph(graph, "改一下交通", thread_id="transit")
    assert rejected["error"]["code"] == "INVALID_ITINERARY"
    assert "evidence_ids" in rejected["error"]["fields"]
    assert rejected["itinerary"] == original["itinerary"]


def test_unknown_totals_only_compare_known_replacements():
    previous, adjusted = plan(), plan(total=1500)
    for p in (previous, adjusted):
        p["budget"]["estimated_total"] = p["budget"]["breakdown"]["交通"] = None
    amount, changes = compare_budget(previous, adjusted)
    assert amount == 300 and changes[0]["category"] == "住宿"


async def test_required_sources_and_domain_projection_at_one_step():
    calls = []
    async def weather(city: str, target_date: str):
        """获取天气。"""
        calls.append((city, target_date))
        return source(failed=True)
    async def destination(city: str):
        """获取资料。"""
        calls.append((city, None))
        return source("d", "destination")
    tools = [StructuredTool.from_function(coroutine=fn, metadata={"planning_category": fn.__name__})
             for fn in (weather, destination)]
    proposed = plan(start=date(2026, 12, 13))
    proposed["days"][0]["evidence_ids"] = ["w", "d"]
    graph = graph_for([{"origin": "上海", "destinations": "杭州", "travel_date": "2026-12-13",
                        "travel_days": 3, "has_special_needs": True}], [proposed], tools)
    events = [e async for e in stream_travel_graph(graph, "明天带老人去杭州", thread_id="a", max_research_steps=1)]
    assert set(calls) == {("杭州", "2026-12-13"), ("杭州", None)} and len(calls) == 2
    assert events[-1][0] == "done" and events[-1][1]["sources"]["failed_ids"] == ["w"]
    assert events[-1][1]["sources"]["aggregate_status"] == "partial"
    assert events[-1][1]["research_steps"] == 1 and events[-1][1]["r1_warning"]
    assert all(name not in ("research_agent", "execute_tools") for name, _ in events)
    assert "research_messages" not in project_result(events[-1][1])


async def test_targeted_retry_does_not_mutate_or_replan():
    old = {"sources": collection([source(failed=True), source("d", "destination")])}
    snapshot = deepcopy(old)
    lookup = AsyncMock(return_value=source("new-id"))
    updated = await retry_source(old, "w", lookup=lookup)
    assert old == snapshot and updated["sources"]["aggregate_status"] == "ok"
    assert updated["sources"]["items"][0]["evidence_id"] == "w"
    assert updated["sources"]["items"][1] == old["sources"]["items"][1]
    lookup.assert_awaited_once()
    assert lookup.await_args.args[0]["target"] == {"city": "杭州"}
    with pytest.raises(SourceRetryError, match="SOURCE_NOT_RETRYABLE"):
        await retry_source(updated, "w", lookup=lookup)
    lookup.assert_awaited_once()
    with pytest.raises(SourceRetryError, match="TIMEOUT"):
        await retry_source(old, "w", lookup=AsyncMock(return_value=source(failed=True)))
    wrong = source()
    wrong["target"]["city"] = "南京"
    with pytest.raises(SourceRetryError, match="INVALID_RESPONSE"):
        await retry_source(old, "w", lookup=AsyncMock(return_value=wrong))
    assert old == snapshot


def test_conflict_and_timeout_are_independent():
    a, b, c = source("a"), source("b"), source("c", failed=True)
    a["data"], b["data"] = {"temperature_max_c": 12}, {"temperature_max_c": 18}
    b["source"] = "second"
    result = collection([a, b, c])
    assert result["aggregate_status"] == "conflict" and result["failed_ids"] == ["c"]
    assert result["conflicts"][0]["verified_value"] is None
    b["target"]["city"] = "南京"
    assert collection([a, b, c])["aggregate_status"] == "partial"
    assert collection([c])["aggregate_status"] == "unavailable"


async def test_failed_source_link_then_same_slot_retry():
    from travel_agent.graph.itinerary import link_sources

    sources = collection([source(failed=True), source("d", "destination")])
    itinerary = plan(start=date(2026, 12, 13))
    link_sources(itinerary, sources)
    assert itinerary["days"][0]["evidence_ids"] == ["w", "d"]
    assert itinerary["days"][1]["evidence_ids"] == ["d"]
    old = {"sources": sources, "itinerary": itinerary, "final_answer": "天气待确认",
           "trip_request": TripRequest(origin="上海", destinations=["杭州"], travel_days=3,
                                       travel_date="2026-12-13").model_dump()}
    updated = await retry_source(old, "w", lookup=AsyncMock(return_value=source("fresh")))
    assert updated["itinerary"] == itinerary
    assert updated["sources"]["failed_ids"] == [] and old["sources"]["failed_ids"] == ["w"]
    assert "天气待确认" not in updated["final_answer"]


async def test_openai_itinerary_uses_function_calling_and_checks_dynamic_budget():
    from langchain_openai import ChatOpenAI
    from travel_agent.graph.itinerary import propose

    data = plan()
    model = Mock(spec=ChatOpenAI)
    structured = AsyncMock(return_value=Itinerary.model_validate(data))
    model.with_structured_output.return_value = Mock(ainvoke=structured)
    result = await propose(model, "上海出发，杭州三日游，预算1500元")
    model.with_structured_output.assert_called_once_with(Itinerary, method="function_calling", strict=False)
    assert result.budget.breakdown == data["budget"]["breakdown"]
    assert "evidence_ids" in structured.await_args.args[0][0].content
    assert "budget.breakdown" in structured.await_args.args[0][0].content
    assert compare_budget(data, plan(total=1500))[0] == 300
    with pytest.raises(InvalidPlan):
        compare_budget(data, data)


async def test_json_fallback_is_validated():
    chat = Chat([{"origin": "上海", "destinations": "杭州", "travel_days": 3}], [])
    structured = chat.with_structured_output
    def bind(schema):
        if schema is TripPatch:
            return structured(schema)
        raise NotImplementedError
    chat.with_structured_output = bind
    chat.ainvoke = AsyncMock(side_effect=[AIMessage("调研结束"), AIMessage(json.dumps(plan()))])
    graph = build_travel_graph(chat_model=chat, tools=[])
    result = await invoke_travel_graph(graph, "上海到杭州三天", thread_id="json")
    assert result["itinerary"]["day_count"] == 3 and result["error"] is None


async def test_origin_only_reply_when_extractor_omits_city():
    graph = graph_for([{"destinations": "杭州", "travel_days": 3}, {}], [plan()])
    await invoke_travel_graph(graph, "去杭州玩三天", thread_id="a")
    completed = await invoke_travel_graph(graph, "上海", thread_id="a")
    assert completed["trip_request"]["origin"] == "上海"
    assert completed["itinerary"]["day_count"] == 3


async def test_stream_failure_is_sanitized_and_never_done():
    async def fail(*args, **kwargs):
        yield {}
        raise RuntimeError("research_agent internal")
    graph = Mock(astream=fail)
    events = [e async for e in stream_travel_graph(graph, "杭州", thread_id="a", max_research_steps=2)]
    assert [e[0] for e in events] == ["stage", "error"]
    assert events[-1][1]["code"] == "PLANNING_FAILED" and "internal" not in str(events)


async def test_budget_only_keeps_constraints_despite_spurious_fresh_flag():
    graph = graph_for([{"origin": "上海", "destinations": "杭州", "travel_days": 3},
                       {"is_new_trip": True, "destinations": "成都"}], [plan(), plan(total=1450)])
    first = await invoke_travel_graph(graph, "上海去杭州三天", thread_id="a")
    adjusted = await invoke_travel_graph(graph, "压缩预算", thread_id="a")
    assert first["trip_request"] == adjusted["trip_request"]
    assert adjusted["savings"] == 350
