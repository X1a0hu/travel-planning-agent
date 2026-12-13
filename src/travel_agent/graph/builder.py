"""LangGraph 装配与按会话运行入口。导入模块不会创建模型或外部连接。"""

from functools import lru_cache
from typing import Optional

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from travel_agent.config import build_chat_model, get_settings
from travel_agent.graph.nodes import create_graph_nodes
from travel_agent.graph.requirements import beijing_today
from travel_agent.graph.research import SourceSession
from travel_agent.graph.routing import route_after_planner, route_after_research
from travel_agent.graph.state import TravelAgentState
from travel_agent.tools import DeepSeekR1Planner, MCPManager, TravelRAG, build_travel_tools


def build_travel_graph(
    *,
    chat_model=None,
    r1_planner=None,
    mcp_manager=None,
    rag=None,
    tools=None,
    checkpointer=None,
    settings=None,
    today=beijing_today,
):
    settings = settings or get_settings()
    if chat_model is None:
        chat_model = build_chat_model(settings)
    if tools is None:
        tools = build_travel_tools(
            mcp_manager or MCPManager(settings=settings),
            rag or TravelRAG(settings=settings),
            include_web_search=True,
        )
    nodes = create_graph_nodes(chat_model, r1_planner or DeepSeekR1Planner(settings), tools, settings, today)
    workflow = StateGraph(TravelAgentState)
    for name, node in nodes.items():
        workflow.add_node(name, node)
    workflow.add_edge(START, "planner")
    workflow.add_conditional_edges("planner", route_after_planner)
    workflow.add_edge("clarify", END)
    workflow.add_edge("r1_strategy", "research_agent")
    workflow.add_conditional_edges("research_agent", route_after_research)
    workflow.add_edge("execute_tools", "research_agent")
    workflow.add_conditional_edges(
        "synthesizer", lambda state: bool(state.get("dated_calls")), {True: "complete_dates", False: END}
    )
    workflow.add_edge("complete_dates", END)
    saver = MemorySaver() if checkpointer is None else checkpointer
    graph = workflow.compile(checkpointer=None if saver is False else saver)
    steps = settings.default_max_research_steps
    return graph.with_config(
        {"metadata": {"default_max_research_steps": steps}, "recursion_limit": max(50, steps * 2 + 15)}
    )


def prepare_turn(
    compiled_graph, user_message: str, *, thread_id: str, max_research_steps: Optional[int] = None,
    source_session: SourceSession | None = None,
):
    steps = max_research_steps
    if steps is None:
        steps = compiled_graph.config["metadata"]["default_max_research_steps"]
    if type(steps) is not int or steps < 1:
        raise ValueError("最大调研轮数必须至少为 1。")
    return (
        {"messages": [HumanMessage(user_message.strip())], "max_research_steps": steps},
        {"configurable": {"thread_id": thread_id, "__travel_sources": source_session or SourceSession()},
         "recursion_limit": max(50, steps * 2 + 15)},
    )


async def invoke_travel_graph(
    compiled_graph, user_message: str, *, thread_id: str, max_research_steps: Optional[int] = None
) -> TravelAgentState:
    inputs, config = prepare_turn(
        compiled_graph, user_message, thread_id=thread_id, max_research_steps=max_research_steps
    )
    return await compiled_graph.ainvoke(inputs, config=config)


@lru_cache(maxsize=1)
def make_studio_graph():
    """Studio 管理会话与 checkpoint，同一进程复用图和工具。"""
    return build_travel_graph(checkpointer=False)
