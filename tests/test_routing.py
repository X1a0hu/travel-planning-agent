from datetime import date

import pytest

from travel_agent.contracts import TripPatch
from travel_agent.graph.requirements import merge_request
from travel_agent.graph.routing import (
    classify_request,
    detect_multi_destination,
    extract_destinations_fallback,
)
from travel_agent.graph.state import TripRequest


@pytest.mark.parametrize(
    ("query", "fields", "expected"),
    [
        ("杭州有什么好玩的", {"destinations": ["杭州"]}, ("simple", "simple", [])),
        (
            "从上海去南京往返3天",
            {"origin": "上海", "destinations": ["南京", "上海市"], "travel_days": 3},
            ("full", "simple", []),
        ),
        (
            "从上海去青岛再去大连后返程",
            {"origin": "上海", "destinations": ["青岛", "大连", "上海"]},
            ("full", "multi_destination", []),
        ),
        (
            "带老人从上海去杭州",
            {"origin": "上海", "destinations": ["杭州"], "has_special_needs": True},
            ("full", "complex", []),
        ),
        ("杭州3天", {"destinations": ["杭州"], "travel_days": 3}, ("clarify", "simple", ["出发地"])),
        (
            "青岛再去大连",
            {"destinations": ["青岛", "大连"]},
            ("clarify", "multi_destination", ["出发地"]),
        ),
        ("我想出去玩", {}, ("clarify", "simple", ["目的地"])),
    ],
)
def test_classify(query, fields, expected):
    assert classify_request(query, TripRequest(**fields)) == expected


@pytest.mark.parametrize("word", ["返程", "往返", "回程", "返回上海"])
def test_multiple_destinations_even_with_return(word):
    request = TripRequest(origin="上海", destinations=["青岛", "大连", "上海"])
    assert detect_multi_destination(f"上海出发，青岛、大连，{word}", request)[0]


def test_connector_even_if_parser_only_extracted_one_stop():
    request = TripRequest(origin="上海", destinations=["南京"])
    assert detect_multi_destination("南京之后去苏州", request)[0]
    assert not detect_multi_destination("从上海去南京往返3天", request)[0]
    assert not detect_multi_destination("去南京，然后到上海返程", request)[0]


@pytest.mark.parametrize(
    "city", ["呼和浩特", "和田", "宣和", "太和", "平和", "政和", "共和", "永和", "兴和"]
)
def test_protected_place_names(city):
    assert extract_destinations_fallback(f"上海市、{city}市和南京、南京", "上海") == [city, "南京"]
    assert extract_destinations_fallback("呼和浩特和和田") == ["呼和浩特", "和田"]


def test_explicit_changes_clear_defaults_and_keep_other_constraints():
    prior = TripRequest(origin="上海", destinations="杭州", travel_days=3, budget=2000,
                        is_round_trip=False, preferences=["素食"], travel_date="2027-01-02")
    state = {"trip_request": prior.model_dump()}
    patch = TripRequest(travel_days=4).model_dump()
    updated, _ = merge_request(state, patch, "改成四天", date(2026, 12, 13))
    assert updated.model_dump() == {**prior.model_dump(), "travel_days": 4}
    updated, _ = merge_request(state, {}, "预算不限，改成往返，取消日期", date(2026, 12, 13))
    assert updated.model_dump() == {**prior.model_dump(), "budget": 0, "is_round_trip": True, "travel_date": ""}


def test_patch_field_presence_controls_merge_even_when_values_match_defaults():
    prior = TripRequest(origin="上海", destinations="杭州", travel_days=3, budget=2000,
                        travel_date="2027-01-02", preferences=["素食"], is_round_trip=False,
                        has_special_needs=True, needs_deep_analysis=True)
    state = {"trip_request": prior.model_dump()}
    today = date(2026, 12, 13)
    unchanged, _ = merge_request(state, TripPatch(), "不取消预算，其他照旧", today)
    assert unchanged == prior
    patch = TripPatch(travel_days=0, preferences=[], has_special_needs=False, is_round_trip=True,
                      needs_deep_analysis=False, budget=None, travel_date=None)
    updated, _ = merge_request(state, patch, "条件放宽，城市照旧", today)
    assert updated == TripRequest(origin="上海", destinations="杭州")
    combined, reduce = merge_request(state, TripPatch(travel_date=None), "压缩预算，出发日以后定", today)
    assert reduce and combined.model_dump() == {**prior.model_dump(), "travel_date": ""}
    assert state["trip_request"] == prior.model_dump()
