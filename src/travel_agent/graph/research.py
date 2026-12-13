"""调度工具并消费来源层提供的结构化证据。旧工具文本仅作兼容展示。"""

import asyncio
import json
from copy import deepcopy
from datetime import date, datetime, timezone
from time import perf_counter
from uuid import uuid4

from langchain_core.messages import ToolMessage

from travel_agent.contracts import SourceCollection, SourceResult
from travel_agent.graph.itinerary import render_plan, validate_result
from travel_agent.graph.requirements import as_json
from travel_agent.tools import SourceRun
from travel_agent.tools.airports import CITY_TO_AIRPORT_CODE
from travel_agent.tools.policy import classify
from travel_agent.tools.travel_tools import tool_result_ok
from travel_agent.tools.upstreams import DESTINATION, WEATHER


def public_args(args):
    """进度中只显示已知城市和规范日期，不复制任意文本、坐标或嵌套参数。"""
    visible = {}
    for key in ("city", "origin", "destination"):
        value = args.get(key)
        if isinstance(value, str) and value.removesuffix("市") in CITY_TO_AIRPORT_CODE:
            visible[key] = value
    for key in ("date", "target_date"):
        value = args.get(key)
        if isinstance(value, str) and len(value) == 10:
            try:
                visible[key] = date.fromisoformat(value).isoformat()
            except ValueError:
                continue
    return visible


def public_trace(trace):
    # 工具响应可能回显参数，公开预览只由执行状态生成。
    return {
        "tool": trace["tool"], "args": public_args(trace.get("args", {})),
        "ok": trace["ok"], "duration_ms": trace["duration_ms"],
        "preview": "查询完成" if trace["ok"] else "查询未成功",
    }


class SourceSession:
    """每次执行创建一次。仅在服务端持有，可将 lookup 交给 retry_source。"""

    def __init__(self):
        self.run = None

    def bind(self, tools):
        if self.run is None:
            self.run = SourceRun(tools)
        return self.run

    async def lookup(self, saved_item, *, deadline):
        if self.run is None:
            raise SourceRetryError("SOURCE_NOT_RETRYABLE")
        left = deadline - asyncio.get_running_loop().time()
        if left <= 0:
            raise TimeoutError
        return await self.run.retry_source(saved_item["evidence_id"], timeout=left)


def collection(items=()):
    unique = {}
    for raw in items:
        item = SourceResult.model_validate(raw)
        if item.evidence_id in unique and unique[item.evidence_id] != item:
            raise ValueError("同一编号对应多份来源证据")
        unique[item.evidence_id] = item
    return SourceCollection(items=list(unique.values())).model_dump(mode="json")


def source_payload(value):
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return collection()
    if not isinstance(value, dict):
        return collection()
    if "evidence_id" in value:
        return collection([value])
    data = value.get("sources", value)
    if isinstance(data, dict) and "items" in data and "aggregate_status" in data:
        return collection(data["items"])
    return collection()


def required_calls(request, tools):
    """来自来源适配器的固定查询独立于模型调研轮次。"""
    for city in request["destinations"]:
        for name, tool in tools.items():
            metadata = getattr(tool, "metadata", None) or {}
            category = metadata.get("planning_category")
            if name == WEATHER:
                category = "weather"
            elif name == DESTINATION:
                category = "destination"
            args = {"city": city}
            if category == "weather" and request["travel_date"]:
                if name == WEATHER and request["travel_days"] != 1 and city != request["destinations"][0]:
                    # 跨城日期待逐日安排确定后补查，避免把出发日套到所有目的地。
                    continue
                args["target_date"] = request["travel_date"]
            elif category != "destination":
                continue
            yield {"name": name, "args": args, "id": f"required-{name}-{city}"}


def dated_calls(plan, fixed, tools):
    """逐日安排确定后补齐建议天数、跨城及同日多地的天气。"""
    if WEATHER not in tools:
        return
    seen = {(c["args"]["city"], c["args"]["target_date"]) for c in fixed if c["name"] == WEATHER}
    for day in plan["days"]:
        if not day["date"]:
            continue
        entries = [day, *day["activities"], *day["transport"], day["accommodation"]]
        for entry in entries:
            city = entry and entry.get("city")
            key = (city, day["date"])
            if city and key not in seen:
                seen.add(key)
                yield {"name": WEATHER, "args": {"city": city, "target_date": day["date"]},
                       "id": f'required-{WEATHER}-{city}-{day["date"]}'}


def _legacy_value(item):
    if item["error"]:
        return {"ok": False, **item["error"], "error": item["error"]["message"]}
    data = item["data"]
    if isinstance(data, dict) and set(data) == {"text"}:
        return data["text"]
    return data


def _tool_content(name, items):
    """由规范结果投影旧工具消息，供原卡片和调研历史使用，不重新调用上游。"""
    first = items[0]
    if name == "gaode_weather" and len(items) > 1:
        # 来源层已按实际日期排序并拆分证据。仅在旧消息中合并预报，
        # 不把首日的温度或有效日期当成整段预报的属性。
        valid = [item for item in items if item["status"] == "ok"]
        forecasts = [
            row for item in valid if isinstance(item["data"], dict)
            for row in item["data"].get("forecasts", [])
        ]
        if forecasts:
            return {"city": first["target"]["city"], "forecasts": forecasts}
        return _legacy_value(valid[0] if valid else first)
    if name != "train_query":
        return _legacy_value(first)
    target = first["target"]
    result = {"route": f'{target["origin"]} -> {target["destination"]}', "date": first["target_date"],
              "ok": any(item["status"] == "ok" for item in items)}
    if first["kind"] == "reference":
        data = first["data"] or {}
        result.update(reference_train=data.get("text", _legacy_value(first)), reference_date=first["valid_date"],
                      presale_status=data.get("presale_status"), expected_sale_date=data.get("expected_sale_date"),
                      presale_notice=data.get("presale_notice") or "参考车次，不代表目标日余票。")
    else:
        result["train"] = _legacy_value(first)
    if len(items) > 1:
        result["driving"] = _legacy_value(items[1])
    return result


# 保留未注册的外部注入工具直接返回 C-02 或旧文本的能力。
_SOURCE_TOOLS = {WEATHER, DESTINATION, "rag_search", "gaode_weather", "gaode_hotel_search",
                 "gaode_poi_search", "gaode_geo", "gaode_driving", "train_query", "flight_query",
                 "lucky_day", "web_search"}


def _fixed_failure(name, args, exc):
    """外层保护先到期时仍保留查询目标。没有保存重查参数时不提供重查动作。"""
    weather = name == WEATHER
    failure = classify(exc)
    return collection([SourceResult(
        evidence_id=uuid4().hex, category="weather" if weather else "destination",
        target={"city": args["city"]}, target_date=args.get("target_date"), valid_date=None,
        source="open_meteo" if weather else "wikidata", transport="mcp",
        queried_at=datetime.now(timezone.utc), kind="live" if weather else "reference",
        status="empty" if failure.code == "EMPTY_RESULT" else "error", data=None,
        error={**failure.detail(), "retryable": False},
    )])


async def execute_one(call, available, timeout, run):
    name, args = call["name"], call["args"]
    start = perf_counter()
    sources = collection()
    try:
        if name not in available:
            raise ValueError("当前模式未启用工具")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(timeout, 95.0)
        tool = available[name]
        async with asyncio.timeout_at(deadline):
            if name in _SOURCE_TOOLS and getattr(tool, "args_schema", None) is not None:
                # 在外层截止前给适配器留出归一化超时证据的时间。
                left = max(0.0, deadline - loop.time() - min(0.1, timeout / 10))
                records = await run.query(name, args, timeout=left)
                sources = collection(records)
                value = _tool_content(name, sources["items"])
            else:
                if hasattr(tool, "get_input_schema"):
                    value = await tool.ainvoke(args, config={"configurable": {"deadline": deadline}})
                else:
                    value = await tool.ainvoke(args)
                sources = source_payload(value)
        if loop.time() >= deadline:
            raise TimeoutError
        if hasattr(value, "model_dump"):
            value = value.model_dump(mode="json")
        content = value if isinstance(value, str) else as_json(value)
        ok = (sources["aggregate_status"] != "unavailable" if sources["items"]
              else tool_result_ok(content))
    except Exception as exc:
        sources = collection()
        ok = False
        if name in available and name in (WEATHER, DESTINATION):
            sources = _fixed_failure(name, args, exc)
            content = as_json(_legacy_value(sources["items"][0]))
        else:
            reason = "当前模式未启用工具" if name not in available else type(exc).__name__
            content = as_json({"ok": False, "error": reason})
    trace = public_trace({
        "tool": name, "args": args, "ok": ok, "duration_ms": round((perf_counter() - start) * 1000),
    })
    message = ToolMessage(content, tool_call_id=call["id"], name=name, status="success" if ok else "error")
    return message, trace, sources


async def dispatch(state, calls, available, timeout, run):
    results = await asyncio.gather(*(execute_one(call, available, timeout, run) for call in calls))
    items = list(state["pending_sources"]["items"])
    for _, _, sources in results:
        items.extend(sources["items"])
    return {
        "research_messages": [*state["research_messages"], *(m for m, _, _ in results)],
        "tool_trace": [*state["tool_trace"], *(trace for _, trace, _ in results)],
        "pending_sources": collection(items),
    }


class SourceRetryError(ValueError):
    def __init__(self, code, retryable=False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


async def retry_source(result, evidence_id, *, lookup, timeout=95.0):
    """服务层校验版本并提供 lookup(saved_item, deadline=...)，由服务层独占提交。"""
    candidate = deepcopy(result)
    sources = candidate["sources"]
    old = next((s for s in sources["items"] if s["evidence_id"] == evidence_id), None)
    if not old or old["status"] == "ok" or not (old.get("error") or {}).get("retryable"):
        raise SourceRetryError("SOURCE_NOT_RETRYABLE")
    if timeout <= 0:
        raise SourceRetryError("TIMEOUT", True)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + min(95.0, timeout)
    try:
        async with asyncio.timeout_at(deadline):
            response = await lookup(deepcopy(old), deadline=deadline)
        if loop.time() >= deadline:
            raise TimeoutError
    except TimeoutError as exc:
        raise SourceRetryError("TIMEOUT", True) from exc
    try:
        received = source_payload(response)
    except (ValueError, TypeError, KeyError) as exc:
        raise SourceRetryError("INVALID_RESPONSE") from exc
    if len(received["items"]) != 1:
        raise SourceRetryError("INVALID_RESPONSE")
    fresh = received["items"][0]
    if not {
        "source", "transport", "category", "target", "target_date", "valid_date", "kind", "queried_at",
        "status", "data", "error",
    } <= fresh.keys():
        raise SourceRetryError("INVALID_RESPONSE")
    for key in ("source", "transport", "category", "target", "target_date"):
        if old[key] != fresh[key]:
            raise SourceRetryError("INVALID_RESPONSE")
    if fresh["status"] != "ok":
        error = fresh["error"] or {}
        raise SourceRetryError(error.get("code", "INVALID_RESPONSE"), error.get("retryable", False))
    if fresh["data"] is None or fresh.get("error") is not None:
        raise SourceRetryError("INVALID_RESPONSE")
    if fresh["kind"] == "live" and fresh["target_date"] and fresh["valid_date"] != fresh["target_date"]:
        raise SourceRetryError("INVALID_RESPONSE")
    old.clear()
    old.update({**fresh, "evidence_id": evidence_id})
    candidate["sources"] = collection(sources["items"])
    if candidate.get("itinerary"):
        result = validate_result(candidate, query_mode=candidate.get("query_mode", "full"))
        candidate["final_answer"] = render_plan(
            result["itinerary"], result["sources"], candidate.get("savings"), candidate.get("savings_items", [])
        )
    candidate["updated_evidence_id"] = evidence_id
    return candidate
