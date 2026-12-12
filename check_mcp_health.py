"""列出 MCP 各服务真实的连接和工具发现结果。"""

import asyncio
import json

from travel_agent.tools.mcp_client import MCPManager, STATUS_LABELS


async def main():
    manager = MCPManager()
    try:
        await manager.initialize()
        print(
            json.dumps(
                [
                    {
                        "server": s.name,
                        "transport": s.transport,
                        "status": s.status,
                        "状态": STATUS_LABELS[s.status],
                        "tools_count": len(s.tools),
                        "sample_tools": s.tools[:5],
                        "error": s.error,
                    }
                    for s in manager.get_statuses().values()
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        await manager.aclose()


if __name__ == "__main__":
    asyncio.run(main())
