"""各节点只返回变更的状态字段；模型和工具由建图方注入。"""

import asyncio
import json
from datetime import date
from time import perf_counter

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from travel_agent import prompts
from travel_agent.graph.routing import classify_request, extract_destinations_fallback
from travel_agent.graph.state import TravelAgentState, TripRequest
from travel_agent.tools.r1 import extract_json_object
from travel_agent.tools.travel_tools import normalize_city_name, normalize_travel_date, tool_result_ok

TOOL_TIMEOUT = 95.0


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _text(message) -> str:
    if isinstance(message.content, str):
        return message.content
    return "\n".join(
        block if isinstance(block, str) else block.get("text", "") for block in message.content
    ).strip()


def _latest_query(state: TravelAgentState) -> str:
    return next(_text(m) for m in reversed(state["messages"]) if isinstance(m, HumanMessage))


def _merge_request(state, extracted, query):
    previous = state.get("trip_request", {})
    changes = extracted.model_dump(exclude_unset=True)
    if previous and not extracted.is_new_trip:
        if state.get("query_mode") == "clarify":
            # 部分模型补发完整 schema 的默认值。澄清时这些值不能擦掉既有条件。
            defaults = TripRequest().model_dump()
            changes = {k: v for k, v in changes.items() if v != defaults[k]}
            if state.get("missing_fields") == ["出发地"] and not extracted.origin:
                if extracted.destinations == [query.strip()]:
                    changes["origin"] = changes.pop("destinations")[0]
        changes = {**previous, **changes, "is_new_trip": False}
    request = TripRequest.model_validate(changes)
    request.origin = normalize_city_name(request.origin)
    request.destinations = extract_destinations_fallback(request.destinations, request.origin)
    request.travel_date = normalize_travel_date(request.travel_date)
    return request


def create_graph_nodes(chat_model, r1_planner, tools, settings):
    all_tools = {tool.name: tool for tool in tools}
    simple_tools = {k: v for k, v in all_tools.items() if k in {"rag_search", "gaode_poi_search"}}

    async def planner_node(state: TravelAgentState):
        today = date.today()
        prompt = prompts.PLANNER_SYSTEM_PROMPT.format(
            today=today,
            current_year=today.year,
            previous_request=_json(state.get("trip_request", {})),
        )
        history = state["messages"]
        try:
            extractor = chat_model.with_structured_output(TripRequest)
            extracted = TripRequest.model_validate(
                await extractor.ainvoke([SystemMessage(prompt), *history])
            )
        except Exception:
            prompt += "\n仅输出符合以下 schema 的 JSON 对象：\n" + _json(TripRequest.model_json_schema())
            reply = await chat_model.ainvoke([SystemMessage(prompt), *history])
            extracted = TripRequest.model_validate(extract_json_object(_text(reply)))
        query = _latest_query(state)
        request = _merge_request(state, extracted, query)
        mode, scenario, missing = classify_request(query, request)
        return {
            "trip_request": request.model_dump(),
            "query_mode": mode,
            "scenario_type": scenario,
            "missing_fields": missing,
            "research_messages": [],
            "tool_trace": [],
            "research_steps": 0,
            "max_research_steps": state.get("max_research_steps", settings.default_max_research_steps),
            "r1_strategy": None,
            "r1_warning": None,
            "final_answer": "",
        }

    def clarify_node(state: TravelAgentState):
        answer = prompts.WELCOME_CLARIFICATION_MESSAGE
        if "目的地" not in state["missing_fields"]:
            cities = "、".join(state["trip_request"]["destinations"])
            answer = f"这次去{cities}，您准备从哪座城市出发？"
        return {"final_answer": answer, "messages": [AIMessage(answer)]}

    async def r1_strategy_node(state: TravelAgentState):
        try:
            strategy, warning = await r1_planner.plan(_latest_query(state), state["trip_request"])
            if hasattr(strategy, "model_dump"):
                strategy = strategy.model_dump()
        except Exception as exc:
            strategy, warning = None, f"R1 策略规划失败，已继续标准规划（{exc}）。"
        return {"r1_strategy": strategy, "r1_warning": warning}

    async def research_agent_node(state: TravelAgentState):
        today = date.today()
        request = state["trip_request"]
        if state["query_mode"] == "simple":
            available = simple_tools
            prompt = prompts.RESEARCH_SIMPLE_SYSTEM_PROMPT.format(
                today=today,
                destinations="、".join(request["destinations"]),
                preferences="、".join(request["preferences"]),
            )
        else:
            available = all_tools
            prompt = prompts.RESEARCH_FULL_SYSTEM_PROMPT.format(
                today=today,
                current_year=today.year,
                trip_request_json=_json(request),
                r1_strategy_json=_json(state["r1_strategy"]),
            )
        model = chat_model.bind_tools(list(available.values())) if available else chat_model
        history = state["research_messages"]
        response = await model.ainvoke(
            [SystemMessage(prompt), HumanMessage(_latest_query(state)), *history]
        )
        return {"research_messages": [*history, response], "research_steps": state["research_steps"] + 1}

    async def execute_one(call, available):
        name, args = call["name"], call["args"]
        start = perf_counter()
        try:
            if name not in available:
                raise ValueError(f"当前模式未启用工具 {name}")
            result = await asyncio.wait_for(available[name].ainvoke(args), timeout=TOOL_TIMEOUT)
            content = result if isinstance(result, str) else _json(result)
            ok = tool_result_ok(content)
        except Exception as exc:
            ok = False
            content = _json({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        trace = {
            "tool": name,
            "args": args,
            "ok": ok,
            "duration_ms": round((perf_counter() - start) * 1000),
            "preview": content[:300],
        }
        message = ToolMessage(
            content, tool_call_id=call["id"], name=name, status="success" if ok else "error"
        )
        return message, trace

    async def execute_tools_node(state: TravelAgentState):
        history = state["research_messages"]
        available = simple_tools if state["query_mode"] == "simple" else all_tools
        results = await asyncio.gather(
            *(execute_one(call, available) for call in history[-1].tool_calls)
        )
        return {
            "research_messages": [*history, *(m for m, _ in results)],
            "tool_trace": [*state["tool_trace"], *(trace for _, trace in results)],
        }

    async def synthesizer_node(state: TravelAgentState):
        history = state["research_messages"]
        evidence = [f"[{m.name}] {_text(m)}" for m in history if isinstance(m, ToolMessage)]
        if not evidence:
            evidence = [_text(m) for m in history if isinstance(m, AIMessage) and _text(m)]
        template = (
            prompts.SYNTHESIZER_SIMPLE_PROMPT
            if state["query_mode"] == "simple"
            else prompts.SYNTHESIZER_FULL_PROMPT
        )
        prompt = template.format(
            today=date.today(),
            user_query=_latest_query(state),
            destinations="、".join(state["trip_request"]["destinations"]),
            trip_request_json=_json(state["trip_request"]),
            r1_strategy_json=_json(state["r1_strategy"]),
            tool_evidence="\n\n".join(evidence) or "本轮没有取得工具数据。",
        )
        if state["r1_warning"]:
            prompt += "\n策略规划提示：" + state["r1_warning"]
        reply = await chat_model.ainvoke([HumanMessage(prompt)])
        answer = _text(reply)
        return {"messages": [AIMessage(answer)], "final_answer": answer}

    return {
        "planner": planner_node,
        "clarify": clarify_node,
        "r1_strategy": r1_strategy_node,
        "research_agent": research_agent_node,
        "execute_tools": execute_tools_node,
        "synthesizer": synthesizer_node,
    }
