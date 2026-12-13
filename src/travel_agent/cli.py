"""命令行旅行规划入口。"""

import argparse
import asyncio
import json
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver

from travel_agent.graph import build_travel_graph, invoke_travel_graph, project_result
from travel_agent.tools import MCPManager


async def run(query: str | None, *, output_json: bool = False):
    manager = MCPManager()
    saver = MemorySaver()
    try:
        graph = build_travel_graph(mcp_manager=manager, checkpointer=saver)
        thread_id = str(uuid4())

        async def submit(message):
            state = await invoke_travel_graph(graph, message, thread_id=thread_id)
            result = project_result(state)
            print(json.dumps(result, ensure_ascii=False) if output_json else result["final_answer"])

        if query is not None:
            await submit(query)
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
                await submit(text)
    finally:
        await manager.aclose()


def main():
    parser = argparse.ArgumentParser(description="智能旅行规划助手")
    parser.add_argument("--query", help="单次查询；省略此参数进入多轮对话")
    parser.add_argument("--json", action="store_true", help="输出结构化规划结果")
    args = parser.parse_args()
    try:
        asyncio.run(run(args.query, output_json=args.json))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        parser.exit(1, f"旅行规划失败：{exc}\n")


if __name__ == "__main__":
    main()
