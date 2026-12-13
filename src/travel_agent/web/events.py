"""Web 只消费领域事件。重查使用本次准入取得的运行实例和服务端原结果。"""
from __future__ import annotations

import asyncio
from copy import deepcopy

from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError

from travel_agent import graph as engine
from travel_agent.contracts import PlanningResult, SourceCollection
from travel_agent.tools import SourceRetryContext, build_travel_tools
from travel_agent.tools.policy import MESSAGES, TRANSIENT, SourceFailure
from travel_agent.web.cards import link_transport, merge_tool_card, refresh_retry_card

PROGRESS = {"stage", "planner", "strategy", "tool_start", "tool_result", "cards"}
SOURCE_ERRORS = set(MESSAGES) | {"SOURCE_NOT_RETRYABLE"}


def validate_done(data, *, retry):
    """默认引擎、注入流和单项重查在登记版本前共用同一公共校验。"""
    if not isinstance(data, dict):
        return "error", {"code": "INVALID_ITINERARY", "fields": ["itinerary"]}
    try:
        public = PlanningResult.model_validate(
            {key: data[key] for key in PlanningResult.model_fields if key in data}
        )
    except ValidationError as exc:
        fields = []
        for issue in exc.errors(include_input=False, include_url=False):
            location = issue["loc"][0] if issue["loc"] else "itinerary"
            fields.extend(issue.get("ctx", {}).get("fields") or [location])
        return "error", {"code": "INVALID_ITINERARY", "fields": list(dict.fromkeys(fields))}
    # 费用比较仅供后续重查生成兼容文本。执行身份和新版本由登记表生成。
    result = public.model_dump(mode="json")
    for key in ("savings", "savings_items"):
        if key in data:
            result[key] = data[key]
    if retry:
        result.update(base_result_version=data["base_result_version"],
                      updated_evidence_id=data["updated_evidence_id"])
    return "done", result


def _public_arguments(data):
    """在写入回放前去掉工具参数中的私有地址、坐标和检索条件，保留旧事件结构。"""
    for field in ("tools", "traces", "tool_trace"):
        if not isinstance(data.get(field), list):
            continue
        for call in data[field]:
            if not isinstance(call, dict):
                continue
            args = call.get("args")
            if isinstance(args, dict):
                call["args"] = {
                    key: "已隐藏" if key in {"origin", "destination", "address", "query", "keywords"} else value
                    for key, value in args.items()
                }


async def plan(graph, message, thread_id, steps, stream=None, *, source_session, transport_links):
    def merge_card(cards, tool_name, raw_content):
        delta = merge_tool_card(cards, tool_name, raw_content)
        if tool_name == "train_query" and source_session.run is not None:
            index = len(delta["transport"]) - 1 if "transport" in delta else None
            link_transport(transport_links, raw_content, source_session.run.sources["items"], index)
        # 兼容只携带首日的工具消息。只取本次执行已返回的逐日预报，不另发查询。
        if tool_name == "gaode_weather" and source_session.run is not None:
            for item in source_session.run.sources["items"]:
                if (item["category"] == "weather" and item["source"] == "gaode"
                        and item["status"] == "ok" and isinstance(item["data"], dict)):
                    delta.update(merge_tool_card(cards, tool_name, item["data"]))
        return delta

    params = {"thread_id": thread_id, "max_research_steps": steps}
    if stream is None:
        stream = engine.stream_travel_graph
        params.update(merge_card=merge_card, source_session=source_session)
    async for event in stream(graph, message, **params):
        if isinstance(event, tuple):
            name, data = event
        else:
            event = jsonable_encoder(event)
            name, data = event["event"], event["data"]
        data = jsonable_encoder(data)
        if isinstance(data, dict):
            _public_arguments(data)
        yield name, data


def retryable(item):
    error = item.get("error") or {}
    return (item.get("status") == "error" and error.get("code") in TRANSIENT
            and error.get("retryable") is True)


def capture_context(session: engine.SourceSession, data: dict) -> SourceRetryContext | None:
    """只有本次 SourceRun 实际登记的失败项才能重查。外部工具也可能直接返回证据。"""
    failures = [item for item in data.get("sources", {}).get("items", []) if retryable(item)]
    if not failures:
        return None
    run = session.run
    recorded = {item["evidence_id"]: item for item in run.sources["items"]} if run else {}
    for item in failures:
        if recorded.get(item["evidence_id"]) != item:
            item["error"]["retryable"] = False
    return run.retry_context() if run and any(map(retryable, failures)) else None


def _remaining(deadline):
    remaining = deadline - asyncio.get_running_loop().time()
    if remaining <= 0:
        raise TimeoutError
    return remaining


def _merge_candidate(base, target, result, transport_links):
    """完整候选和单证据共用槽位校验。版本、行程和其他证据只取自原结果。"""
    eid = target["evidence_id"]
    items = base["sources"]["items"]
    slot = items.index(target)
    if "sources" in result:
        updated = result["sources"]["items"]
        if (result.get("updated_evidence_id", eid) != eid
                or result.get("itinerary") != base["itinerary"]
                or result.get("trip_request") != base["trip_request"]
                or len(updated) != len(items) or updated[slot]["evidence_id"] != eid
                or any(old != new for i, (old, new) in enumerate(zip(items, updated)) if i != slot)):
            raise ValueError("重查越过目标槽位")
        fresh = updated[slot]
        base["final_answer"] = result["final_answer"]
    else:
        fresh = result
    if fresh.get("status") != "ok":
        error = fresh.get("error") or {}
        raise engine.SourceRetryError(error.get("code", "INVALID_RESPONSE"), error.get("retryable", False))
    if any(fresh[k] != target[k] for k in ("category", "source", "target", "transport", "target_date")):
        raise ValueError("重查目标不匹配")
    if fresh["kind"] == "live" and fresh["target_date"] and fresh["valid_date"] != fresh["target_date"]:
        raise ValueError("实际适用日期不匹配")
    items[slot] = dict(fresh, evidence_id=eid)
    aggregate = SourceCollection(items=items).model_dump(mode="json", exclude={"items"})
    base["sources"].update(aggregate)
    # base 是从原终态帧反序列化的工作副本，卡片和证据一并进入版本校验。
    refresh_retry_card(base["cards"], items, items[slot], transport_links)
    base.update(base_result_version=base["result_version"], updated_evidence_id=eid)
    return base


async def retry(lease, callback, base, target, context: SourceRetryContext | None, *, outer_deadline, transport_links):
    try:
        async with asyncio.timeout_at(outer_deadline):
            if callback is None:
                if context is None:
                    raise engine.SourceRetryError("SOURCE_NOT_RETRYABLE")
                tools = build_travel_tools(lease.manager, lease.rag, include_web_search=True)
                bound = context.bind(tools)

                async def lookup(saved_item, *, deadline):
                    if saved_item != target:
                        raise engine.SourceRetryError("SOURCE_NOT_RETRYABLE")
                    return await bound(saved_item, deadline=min(deadline, outer_deadline))

                result = await engine.retry_source(
                    deepcopy(base), target["evidence_id"], lookup=lookup, timeout=_remaining(outer_deadline)
                )
            else:
                # 兼容既有 AppRuntime 注入的单证据回调。
                _remaining(outer_deadline)
                result = await callback(lease.graph, deepcopy(target), deadline=outer_deadline)
            _remaining(outer_deadline)
            candidate = _merge_candidate(base, target, jsonable_encoder(result), transport_links)
            _remaining(outer_deadline)
    except (engine.SourceRetryError, SourceFailure) as exc:
        yield "error", {"code": exc.code, "retryable": exc.retryable}
    else:
        yield "done", candidate
