"""Discover configured MCP tools. Business probes require explicit opt-in."""

import argparse
import asyncio
import json
from datetime import datetime, timedelta, timezone

from travel_agent.tools import MCPManager, SourceRun, build_travel_tools
from travel_agent.tools.mcp_client import STATUS_LABELS
from travel_agent.tools.upstreams import DESTINATION, SERVER, WEATHER


async def check(manager, probe=None):
    await manager.initialize()
    statuses = [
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
    ]
    if not probe:
        return statuses
    names = await manager.list_tools(SERVER)
    day = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    run = SourceRun(build_travel_tools(manager, None))
    queries = {
        "weather": (WEATHER, {"city": "杭州", "target_date": day}),
        "destination": (DESTINATION, {"city": "杭州"}),
    }
    calls = []
    for kind, (tool, args) in queries.items():
        if probe not in ("all", kind):
            continue
        if tool not in names:
            calls.append({"tool": tool, "called": False, "error": "未发现工具"})
            continue
        item, = await run.query(tool, args)
        fields = ("city", "valid_date", "temperature_max_c", "temperature_min_c", "entity_id",
                  "label", "description", "attribution", "url")
        if item["data"]:
            item["data"] = {k: item["data"][k] for k in fields if k in item["data"]}
        calls.append({"tool": tool, "called": True, "arguments": args, "result": item})
    return {"statuses": statuses, "server": SERVER, "tools/list": names, "tools/call": calls}


async def main(probe=None):
    manager = MCPManager()
    try:
        report = await check(manager, probe)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if probe and any(call.get("result", {}).get("status") != "ok" for call in report["tools/call"]):
            return 1
        return 0
    finally:
        await manager.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", choices=("weather", "destination", "all"),
                        help="授权后显式查询杭州天气或目的地资料")
    raise SystemExit(asyncio.run(main(parser.parse_args().probe)))
