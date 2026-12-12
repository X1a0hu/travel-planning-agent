"""行程清洗、分类与图的条件边。"""

import re
from collections.abc import Iterable
from typing import Literal

from travel_agent.graph.state import QueryMode, ScenarioType, TravelAgentState, TripRequest
from travel_agent.tools.travel_tools import normalize_city_name

_PROTECTED = re.compile("呼和浩特|和田|宣和|太和|平和|政和|共和|永和|兴和|和林格尔|和龙|和静|和硕|和县")
_NEXT_STOP = r"(?:再去|然后去|接着去|顺便去|之后去|再到|然后到|接着到)"
_SEPARATORS = re.compile(_NEXT_STOP + r"|返回|回到|返程到|[、,，/；;→和与及]|\s+->\s+")


def extract_destinations_fallback(raw_dest: str | Iterable[str], origin: str = "") -> list[str]:
    """先保护地名内部的“和”，再拆分城市，保留首次出现顺序。"""
    values = [raw_dest] if isinstance(raw_dest, str) else raw_dest
    cities = []
    for value in values:
        protected = _PROTECTED.sub(lambda m: m[0].replace("和", "\x00"), value)
        for part in _SEPARATORS.split(protected):
            part = re.sub(r"(?:往返|返程|回程).*$", "", part.strip()).removeprefix("去")
            city = normalize_city_name(part.replace("\x00", "和"))
            if city and city != normalize_city_name(origin) and city not in cities:
                cities.append(city)
    return cities


def detect_multi_destination(user_query: str, trip_request: TripRequest) -> tuple[bool, str]:
    cities = extract_destinations_fallback(trip_request.destinations, trip_request.origin)
    if len(cities) >= 2:
        return True, "多个目的地：" + "、".join(cities)
    for match in re.finditer(_NEXT_STOP, user_query):
        following = user_query[match.end() :].lstrip()
        if trip_request.origin and following.startswith(normalize_city_name(trip_request.origin)):
            continue
        return True, "包含行程连接词：" + match[0]
    return False, "未发现多个目的地"


def classify_request(
    user_query: str, trip_request: TripRequest
) -> tuple[QueryMode, ScenarioType, list[str]]:
    if not extract_destinations_fallback(trip_request.destinations, trip_request.origin):
        return "clarify", "simple", ["目的地"]
    multi, _ = detect_multi_destination(user_query, trip_request)
    scenario: ScenarioType = "simple"
    if multi:
        scenario = "multi_destination"
    elif trip_request.has_special_needs or trip_request.needs_deep_analysis:
        scenario = "complex"
    if not any(
        (
            multi,
            trip_request.travel_days,
            trip_request.budget,
            trip_request.travel_date,
            trip_request.origin,
        )
    ):
        return "simple", "simple", []
    if not trip_request.origin:
        return "clarify", scenario, ["出发地"]
    return "full", scenario, []


def route_after_planner(state: TravelAgentState) -> Literal["clarify", "r1_strategy", "research_agent"]:
    if state["query_mode"] == "clarify":
        return "clarify"
    if state["query_mode"] == "full" and state["scenario_type"] != "simple":
        return "r1_strategy"
    return "research_agent"


def route_after_research(state: TravelAgentState) -> Literal["execute_tools", "synthesizer"]:
    messages = state["research_messages"]
    if (
        messages
        and getattr(messages[-1], "tool_calls", None)
        and state["research_steps"] < state["max_research_steps"]
    ):
        return "execute_tools"
    return "synthesizer"
