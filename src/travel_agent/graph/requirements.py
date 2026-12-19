"""仅把本轮用户明确提出的变化应用到会话需求。"""

import json
import re
from datetime import date, datetime, timedelta, timezone

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from travel_agent import prompts
from travel_agent.contracts import TripPatch, TripRequest
from travel_agent.graph.routing import extract_destinations_fallback
from travel_agent.tools.airports import CITY_TO_AIRPORT_CODE
from travel_agent.tools.travel_tools import normalize_city_name, normalize_travel_date


def beijing_today() -> date:
    return datetime.now(timezone(timedelta(hours=8))).date()


def as_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def text(message) -> str:
    if isinstance(message.content, str):
        return message.content
    return "\n".join(
        block if isinstance(block, str) else block.get("text", "") for block in message.content
    ).strip()


def latest_query(state) -> str:
    return next(text(m) for m in reversed(state["messages"]) if isinstance(m, HumanMessage))


def json_object(raw: str) -> dict:
    value = raw.strip()
    if len(value) > 256_000:
        raise ValueError("结构化响应过长")
    if value.startswith("```json") and value.endswith("```"):
        value = value[7:-3].strip()
    obj = json.loads(value)
    if not isinstance(obj, dict):
        raise ValueError("预期 JSON 对象")
    return obj


async def extract_changes(model, state, today) -> TripPatch:
    prompt = prompts.PLANNER_SYSTEM_PROMPT.format(
        today=today, current_year=today.year, previous_request=as_json(state.get("trip_request", {}))
    )
    history = state["messages"]
    try:
        # 严格 JSON Schema 会要求所有可空字段出现，使省略与清除无法区分。
        options = {"method": "function_calling", "strict": False} if isinstance(model, ChatOpenAI) else {}
        extractor = model.with_structured_output(TripPatch, **options)
        result = await extractor.ainvoke([SystemMessage(prompt), *history])
    except (NotImplementedError, AttributeError, TypeError, ValueError):
        prompt += "\n仅输出符合以下 schema 的 JSON 对象：\n" + as_json(TripPatch.model_json_schema())
        reply = await model.ainvoke([SystemMessage(prompt), *history])
        result = json_object(text(reply))
    if hasattr(result, "model_dump"):
        result = result.model_dump(exclude_unset=True, mode="json")
    return TripPatch.model_validate(result)


_REDUCE = re.compile(r"压缩预算|降低预算|减少预算|节省预算|省钱|省一点|便宜点|预算.{0,4}(?:低|少|省|压缩)")
_ONLY_SAVINGS = re.compile(
    r"(?:请|帮我|麻烦|能否|可以|能不能|只|再|把|想|希望|尽量|稍微|\s)*"
    rf"(?:{_REDUCE.pattern})"
    r"(?:点|一点|一些|一下|些|儿|吧|吗|了|[\s。！？!?])*"
)
_LABELS = {
    "budget": "预算", "travel_days": "天数", "travel_date": "日期|出发时间",
    "origin": "出发地", "destinations": "目的地", "preferences": "偏好",
    "has_special_needs": "特殊需求",
}


def _legacy_patch(patch, query, defaults):
    """兼容直接传旧需求对象或完整快照的调用方。新版提取和 JSON 回退均跳过此分支。"""
    if isinstance(patch, TripRequest):
        return TripPatch.model_validate(patch.model_dump(exclude_unset=True))
    if patch.keys() == defaults.keys() and None not in patch.values():
        patch = {k: v for k, v in patch.items() if v != defaults[k]}
    if not patch:
        patch = {}
        for key, label in _LABELS.items():
            if re.search(rf"(?:清除|取消|清空|不限|去掉)(?:原有|原来)?(?:{label})|(?:{label})(?:不限|不定|待定|清空)", query):
                patch[key] = None
        if re.search("单程|不需要返程|不用返程", query):
            patch["is_round_trip"] = False
        elif re.search("往返|双程|需要返程", query):
            patch["is_round_trip"] = True
    return TripPatch.model_validate(patch)


def merge_request(state, patch, query, today):
    previous = state.get("trip_request", {})
    defaults = TripRequest().model_dump()
    if previous and _ONLY_SAVINGS.fullmatch(query):
        return TripRequest.model_validate({**previous, "is_new_trip": False}), True
    if not isinstance(patch, TripPatch):
        patch = _legacy_patch(patch, query, defaults)
    # 仅追问出发地时，单城市答复优先于提取器误判的新行程和目的地。
    if previous and state.get("missing_fields") == ["出发地"]:
        reply = query.strip(" 。，！")
        city = normalize_city_name(reply)
        candidates = [patch.origin, *(patch.destinations or [])]
        single = reply in (city, city + "市")
        recognized = city in CITY_TO_AIRPORT_CODE or any(
            city == normalize_city_name(c) for c in candidates if c
        )
        if city and single and recognized:
            patch = TripPatch(origin=city)
    new_trip = patch.is_new_trip
    changes = {
        key: defaults[key] if value is None else value
        for key, value in patch.model_dump(exclude_unset=True).items()
    }
    reduce = bool(previous and not new_trip and _REDUCE.search(query))
    if previous and not new_trip:
        changes = {**previous, **changes, "is_new_trip": False}
    if changes.get("travel_date") and (new_trip or changes["travel_date"] != previous.get("travel_date")):
        normalized = normalize_travel_date(changes["travel_date"], today=today)
        changes["travel_date"] = date.fromisoformat(normalized).isoformat()
    origin = normalize_city_name(changes.get("origin", ""))
    changes["origin"] = origin
    changes["destinations"] = extract_destinations_fallback(changes.get("destinations", []), origin)
    return TripRequest.model_validate(changes), reduce
