"""图节点编排。模型、时钟和工具均由建图方注入。"""

from copy import deepcopy

from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from pydantic import ValidationError

from travel_agent import prompts
from travel_agent.graph.itinerary import (
    InvalidPlan, compare_budget, link_sources, propose, render_plan, validate_result,
)
from travel_agent.graph.requirements import (
    as_json, beijing_today, extract_changes, latest_query, merge_request, text,
)
from travel_agent.graph.research import SourceSession, collection, dated_calls, dispatch, required_calls
from travel_agent.graph.routing import classify_request
from travel_agent.graph.state import TravelAgentState
from travel_agent.tools.upstreams import WEATHER

TOOL_TIMEOUT = 95.0


def create_graph_nodes(chat_model, r1_planner, tools, settings, today=beijing_today):
    all_tools = {tool.name: tool for tool in tools}
    simple_tools = {k: v for k, v in all_tools.items() if k in {"rag_search", "gaode_poi_search"}}

    def source_run(config):
        session = config["configurable"].get("__travel_sources") or SourceSession()
        return session.bind(all_tools.values())

    async def planner_node(state: TravelAgentState):
        current = today()
        query = latest_query(state)
        patch = await extract_changes(chat_model, state, current)
        request, reduce = merge_request(state, patch, query, current)
        mode, scenario, missing = classify_request(query, request)
        fresh = request.is_new_trip
        updates = {}
        if fresh:
            updates["messages"] = [RemoveMessage(id=m.id) for m in state["messages"][:-1]]
        if fresh or mode != "full" or not state.get("itinerary"):
            updates.update(itinerary=None, sources=collection())
        fixed = list(required_calls(request.model_dump(), all_tools)) if mode == "full" else []
        return {
            "required_calls": fixed,
            "draft_plan": None,
            "dated_calls": [],
            **updates,
            "today": current.isoformat(),
            "previous_request": {} if fresh else state.get("trip_request", {}),
            "pending_sources": collection(),
            "reduce_budget": reduce,
            "savings": None,
            "savings_items": [],
            "error": None,
            "missing_field_codes": ["origin" if key == "出发地" else "destinations" for key in missing],
            "trip_request": request.model_dump(mode="json"),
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
        validate_result(state, final_answer=answer)
        return {"final_answer": answer, "messages": [AIMessage(answer)]}

    async def r1_strategy_node(state: TravelAgentState):
        try:
            strategy, warning = await r1_planner.plan(latest_query(state), state["trip_request"])
            if hasattr(strategy, "model_dump"):
                strategy = strategy.model_dump()
        except Exception:
            strategy, warning = None, "R1 策略规划失败，已继续标准规划。"
        return {"r1_strategy": strategy, "r1_warning": warning}

    async def research_agent_node(state: TravelAgentState, config: RunnableConfig):
        current = state["today"]
        updates = {}
        request = state["trip_request"]
        if state["query_mode"] == "simple":
            available = simple_tools
            prompt = prompts.RESEARCH_SIMPLE_SYSTEM_PROMPT.format(
                today=current,
                destinations="、".join(request["destinations"]),
                preferences="、".join(request["preferences"]),
            )
        else:
            available = {n: t for n, t in all_tools.items() if n != WEATHER}
            prompt = prompts.RESEARCH_FULL_SYSTEM_PROMPT.format(
                today=current,
                current_year=current[:4],
                trip_request_json=as_json(request),
                r1_strategy_json=as_json(state["r1_strategy"]),
            )
            fixed = state["required_calls"]
            if fixed:
                names = {c["name"] for c in fixed}
                available = {n: t for n, t in available.items() if n not in names}
                if state["research_steps"] == 0:
                    updates = await dispatch(state, fixed, all_tools, TOOL_TIMEOUT, source_run(config))
                    # 预取由引擎发起，不向模型历史插入无对应 AI 请求的 ToolMessage。
                    updates.pop("research_messages")
                prompt += "\n固定查询结果：" + as_json(updates.get("pending_sources", state["pending_sources"]))
        model = chat_model.bind_tools(list(available.values())) if available else chat_model
        history = state["research_messages"]
        response = await model.ainvoke(
            [SystemMessage(prompt), HumanMessage(latest_query(state)), *history]
        )
        return {**updates, "research_messages": [*history, response], "research_steps": state["research_steps"] + 1}

    async def execute_tools_node(state: TravelAgentState, config: RunnableConfig):
        calls = state["research_messages"][-1].tool_calls
        reserved = {WEATHER} | {c["name"] for c in state["required_calls"]}
        available = simple_tools if state["query_mode"] == "simple" else {
            name: tool for name, tool in all_tools.items() if name not in reserved
        }
        return await dispatch(state, calls, available, TOOL_TIMEOUT, source_run(config))

    async def synthesizer_node(state: TravelAgentState):
        history = state["research_messages"]
        evidence = [f"[{m.name}] {text(m)}" for m in history if isinstance(m, ToolMessage)]
        if not evidence:
            evidence = [text(m) for m in history if isinstance(m, AIMessage) and text(m)]
        template = (
            prompts.SYNTHESIZER_SIMPLE_PROMPT
            if state["query_mode"] == "simple"
            else prompts.SYNTHESIZER_FULL_PROMPT
        )
        prompt = template.format(
            today=state["today"],
            user_query=latest_query(state),
            destinations="、".join(state["trip_request"]["destinations"]),
            trip_request_json=as_json(state["trip_request"]),
            r1_strategy_json=as_json(state["r1_strategy"]),
            tool_evidence="\n\n".join(evidence) or "本轮没有取得工具数据。",
        )
        if state["r1_warning"]:
            prompt += "\n策略规划提示：" + state["r1_warning"]
        sources = state["pending_sources"]
        if state["query_mode"] == "simple":
            reply = await chat_model.ainvoke([HumanMessage(prompt)])
            answer = text(reply)
            validate_result(state, final_answer=answer, sources=sources)
            return {"messages": [AIMessage(answer)], "final_answer": answer, "sources": sources}

        prompt += "\n本次可引用来源：" + as_json(sources)
        if state.get("itinerary"):
            prompt += "\n上次有效方案（旧编号不能作为本轮证据）：" + as_json(state["itinerary"])
        try:
            # 先用本轮证据核对完整草案，避免用无效日期、引用或费用调整发起补查。
            draft = await propose(chat_model, prompt)
            plan = validate_result(state, itinerary=draft, sources=sources)["itinerary"]
            extra = list(dated_calls(plan, state["required_calls"], all_tools))
            if extra:
                if state["reduce_budget"]:
                    compare_budget(state.get("itinerary"), plan)
                return {"draft_plan": plan, "dated_calls": extra}
            return publish(state, plan, sources)
        except (InvalidPlan, ValidationError, OverflowError) as exc:
            return reject(state, exc)

    def reject(state, exc):
        if isinstance(exc, ValidationError):
            exc = InvalidPlan.from_validation(
                exc, sources=state["pending_sources"], travel_days=state["trip_request"]["travel_days"],
            )
        answer = "行程未通过校验，未保存本次方案。"
        if state["reduce_budget"]:
            answer = "无法按原费用范围证明预算降低，未保存本次调整。"
        elif isinstance(exc, InvalidPlan) and exc.legacy_text:
            answer += "\n未核实的原文：\n" + exc.legacy_text
        return {
            "error": {"code": "INVALID_ITINERARY", "fields": getattr(exc, "fields", ["itinerary"]),
                      "message": answer, "commit": False},
            "trip_request": state["previous_request"] if state.get("itinerary") else state["trip_request"],
            "messages": [AIMessage(answer)], "final_answer": answer,
        }

    def publish(state, plan, sources):
        link_sources(plan, sources)
        savings, changes = None, []
        if state["reduce_budget"]:
            savings, changes = compare_budget(state.get("itinerary"), plan)
        answer = render_plan(plan, sources, savings, changes)
        result = validate_result(state, itinerary=plan, sources=sources, final_answer=answer)
        return {
            "messages": [AIMessage(answer)], "final_answer": answer, "itinerary": result["itinerary"],
            "sources": result["sources"], "savings": savings, "savings_items": changes,
        }

    async def complete_dates_node(state: TravelAgentState, config: RunnableConfig):
        updates = await dispatch(state, state["dated_calls"], all_tools, TOOL_TIMEOUT, source_run(config))
        updates.pop("research_messages")
        updates.update(draft_plan=None, dated_calls=[])
        sources = updates["pending_sources"]
        plan = deepcopy(state["draft_plan"])
        try:
            return {**updates, **publish({**state, **updates}, plan, sources)}
        except (InvalidPlan, ValidationError, OverflowError) as exc:
            return {**updates, **reject(state, exc)}

    return {
        "planner": planner_node,
        "clarify": clarify_node,
        "r1_strategy": r1_strategy_node,
        "research_agent": research_agent_node,
        "execute_tools": execute_tools_node,
        "synthesizer": synthesizer_node,
        "complete_dates": complete_dates_node,
    }
