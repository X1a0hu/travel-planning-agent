"""CLI 和 Web 的共享投影。服务端负责执行身份、序号、版本和唯一终态登记。"""

from copy import deepcopy

from langchain_core.messages import ToolMessage

from travel_agent.graph.builder import prepare_turn
from travel_agent.graph.requirements import text
from travel_agent.graph.research import public_args, public_trace

PLANNER_KEYS = ("query_mode", "scenario_type", "trip_request", "missing_fields", "missing_field_codes")
RESULT_KEYS = (*PLANNER_KEYS, "final_answer", "research_steps", "r1_strategy", "r1_warning",
               "tool_trace", "itinerary", "sources", "savings", "savings_items", "error")


def project_result(state):
    result = {key: state[key] for key in RESULT_KEYS if key in state}
    if "tool_trace" in result:
        result["tool_trace"] = [public_trace(trace) for trace in result["tool_trace"]]
    return result


def _tool_start(step, calls):
    return {"step": step, "tools": [{"name": c["name"], "args": public_args(c["args"])} for c in calls]}


async def stream_travel_graph(compiled_graph, user_message, *, thread_id, max_research_steps=None,
                              merge_card=None, source_session=None):
    """产出领域事件。服务端可为本次新执行传入独立 SourceSession，保留其 lookup 供定向重查。"""
    inputs, config = prepare_turn(
        compiled_graph, user_message, thread_id=thread_id, max_research_steps=max_research_steps,
        source_session=source_session,
    )
    try:
        async for event in _stream_updates(compiled_graph, thread_id, inputs, config, merge_card):
            yield event
    except Exception:
        # 不把图的异常堆栈、节点名或供应商参数暴露给前端。
        yield "error", {"code": "PLANNING_FAILED", "error": "规划未完成，请稍后重试。", "commit": False}


async def _stream_updates(compiled_graph, thread_id, inputs, config, merge_card):
    yield "stage", {"stage": "planner", "label": "正在理解出行需求…"}
    merged, cards = {}, {}
    seen = 0
    fixed = []
    async for chunk in compiled_graph.astream(inputs, config=config, stream_mode="updates"):
        for node, update in chunk.items():
            if not isinstance(update, dict):
                continue
            merged.update(project_result(update))
            if node == "planner":
                fixed = update.get("required_calls", [])
                yield "planner", {k: merged[k] for k in PLANNER_KEYS}
                if merged["query_mode"] == "clarify":
                    yield "stage", {"stage": "clarify", "label": "正在整理追问…"}
                elif merged["query_mode"] == "full" and merged["scenario_type"] != "simple":
                    yield "stage", {"stage": "strategy", "label": "正在规划路线和预算…"}
                else:
                    yield "stage", {"stage": "research", "label": "正在查询旅行资料…"}
            if node == "r1_strategy":
                yield "strategy", {k: merged[k] for k in ("r1_strategy", "r1_warning")}
                yield "stage", {"stage": "research", "label": "正在查询旅行资料…"}
            if fixed and (node == "r1_strategy" or node == "planner" and merged["scenario_type"] == "simple"):
                yield "tool_start", _tool_start(1, fixed)
            if update.get("dated_calls"):
                yield "tool_start", _tool_start(merged["research_steps"], update["dated_calls"])
            traces = merged.get("tool_trace", [])
            if len(traces) > seen:
                delta = traces[seen:]
                seen = len(traces)
                yield "tool_result", {"traces": delta}
                if merge_card and node == "execute_tools":
                    for msg in update["research_messages"][-len(delta):]:
                        if isinstance(msg, ToolMessage):
                            merge_card(cards, msg.name, text(msg))
                    if cards:
                        yield "cards", {"cards": deepcopy(cards)}
            if node == "research_agent":
                calls = getattr(update["research_messages"][-1], "tool_calls", [])
                if calls and merged["research_steps"] < inputs["max_research_steps"]:
                    yield "tool_start", _tool_start(merged["research_steps"], calls)
                else:
                    yield "stage", {"stage": "summary", "label": "正在整理行程…"}
    if merged.get("error"):
        error = merged["error"]
        yield "error", {**error, "error": error["message"]}
    elif not merged.get("final_answer") or merged.get("query_mode") == "full" and not merged.get("itinerary"):
        yield "error", {"code": "PLANNING_FAILED", "error": "未收到完整的规划结果。", "commit": False}
    else:
        yield "done", {**merged, "thread_id": thread_id, "cards": cards}
