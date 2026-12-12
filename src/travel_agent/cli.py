"""命令行旅行规划入口。"""

import argparse
import asyncio
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver

from travel_agent.graph import build_travel_graph, invoke_travel_graph
from travel_agent.tools import MCPManager


async def run(query: str | None):
    manager = MCPManager()
    saver = MemorySaver()
    try:
        graph = build_travel_graph(mcp_manager=manager, checkpointer=saver)
        thread_id = str(uuid4())
        if query is not None:
            state = await invoke_travel_graph(graph, query, thread_id=thread_id)
            print(state["final_answer"])
            return
        print("旅行规划助手 · 输入 /reset 开启新行程，/quit 退出。")
        while True:
            try:
                text = (await asyncio.to_thread(input, "你 > ")).strip()
            except EOFError:
                return
            if text == "/quit":
                return
            if text == "/reset":
                await saver.adelete_thread(thread_id)
                thread_id = str(uuid4())
                print("已清空本次会话。")
            elif text:
                state = await invoke_travel_graph(graph, text, thread_id=thread_id)
                print(state["final_answer"])
    finally:
        await manager.aclose()


def main():
    parser = argparse.ArgumentParser(description="智能旅行规划助手")
    parser.add_argument("--query", help="单次查询；省略此参数进入多轮对话")
    try:
        asyncio.run(run(parser.parse_args().query))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        parser.exit(1, f"旅行规划失败：{exc}\n")


if __name__ == "__main__":
    main()
