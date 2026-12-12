"""LangGraph 装配与按会话运行入口。导入模块不会创建模型或外部连接。"""

from functools import lru_cache
from typing import Optional

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from travel_agent.config import build_chat_model, get_settings
from travel_agent.graph.nodes import create_graph_nodes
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
    nodes = create_graph_nodes(chat_model, r1_planner or DeepSeekR1Planner(settings), tools, settings)
    workflow = StateGraph(TravelAgentState)
    for name, node in nodes.items():
        workflow.add_node(name, node)
    workflow.add_edge(START, "planner")
    workflow.add_conditional_edges("planner", route_after_planner)
    workflow.add_edge("clarify", END)
    workflow.add_edge("r1_strategy", "research_agent")
    workflow.add_conditional_edges("research_agent", route_after_research)
    workflow.add_edge("execute_tools", "research_agent")
    workflow.add_edge("synthesizer", END)
    saver = MemorySaver() if checkpointer is None else checkpointer
    graph = workflow.compile(checkpointer=None if saver is False else saver)
    steps = settings.default_max_research_steps
    return graph.with_config(
        {"metadata": {"default_max_research_steps": steps}, "recursion_limit": max(50, steps * 2 + 15)}
    )


async def invoke_travel_graph(
    compiled_graph, user_message: str, *, thread_id: str, max_research_steps: Optional[int] = None
) -> TravelAgentState:
    steps = max_research_steps
    if steps is None:
        steps = compiled_graph.config["metadata"]["default_max_research_steps"]
    if steps < 1:
        raise ValueError("最大调研轮数必须至少为 1。")
    return await compiled_graph.ainvoke(
        {"messages": [HumanMessage(user_message)], "max_research_steps": steps},
        config={"configurable": {"thread_id": thread_id}, "recursion_limit": max(50, steps * 2 + 15)},
    )


@lru_cache(maxsize=1)
def make_studio_graph():
    """Studio 管理会话与 checkpoint，同一进程复用图和工具。"""
    return build_travel_graph(checkpointer=False)
