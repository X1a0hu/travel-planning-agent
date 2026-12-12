import json
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

from travel_agent.config import Settings
from travel_agent.graph import TripRequest, build_travel_graph
from travel_agent.tools import MCPManager, TravelRAG
from travel_agent.tools.mcp_client import ServerStatus
from travel_agent.web import AppRuntime, create_app
from travel_agent.web.cards import (
    merge_tool_card,
    parse_almanac_card,
    parse_poi_list,
    parse_train_card,
    parse_weather_card,
)


class _FakeStreamChat:
    def with_structured_output(self, schema):
        assert schema is TripRequest

        async def extract(_messages):
            return schema.model_validate(
                {"destinations": ["南京"], "origin": "上海", "travel_days": 2, "travel_date": "2026-12-31"}
            )

        return Mock(ainvoke=extract)

    def bind_tools(self, _tools):
        async def research(messages):
            if not any(isinstance(m, ToolMessage) for m in messages):
                return AIMessage(
                    "",
                    tool_calls=[
                        {"name": "rag_search", "args": {"query": "南京 景点"}, "id": "call_1", "type": "tool_call"},
                        {"name": "lucky_day", "args": {"date": "2026-12-31"}, "id": "call_2", "type": "tool_call"},
                    ],
                )
            return AIMessage("调研完成")

        return Mock(ainvoke=research)

    async def ainvoke(self, messages):
        if isinstance(messages[0], SystemMessage):
            return AIMessage(json.dumps({"destinations": ["南京"], "origin": "上海", "travel_days": 2}))
        return AIMessage(
            "## 每日详细行程\n\n"
            "### Day 1｜老门东与秦淮河\n"
            "- **上午**：上海出发前往南京。\n"
            "- **下午**：游览老门东历史街区。\n\n"
            "### Day 2｜南京博物院\n"
            "- **09:00-12:00**：参观南京博物院历史馆。\n"
        )


def _parse_sse(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for frame in raw_text.strip().split("\n\n"):
        if not frame.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in frame.splitlines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((event_name, json.loads("\n".join(data_lines))))
    return events


def _make_runtime(tmp_path, *, ready: bool = True) -> AppRuntime:
    settings = Settings(
        openai_api_key="sk-test" if ready else "",
        openai_model="gpt-4o-mini",
        _env_file=None,
    )
    cfg = tmp_path / "servers.json"
    cfg.write_text(json.dumps({"mcp_servers": [{"name": "12306 Server", "url": ""}]}), encoding="utf-8")
    manager = MCPManager(cfg, settings=settings)
    manager.get_statuses = lambda: {
        "12306 Server": ServerStatus("12306 Server", "streamable_http", "connected", ["get-tickets"])
    }
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "nanjing.md").write_text("# 南京旅游攻略\n南京博物院与老门东值得游览。", encoding="utf-8")
    rag = TravelRAG(tmp_path / "db", docs, Settings(openai_api_key="", _env_file=None))

    graph = None
    if ready:
        almanac_json = json.dumps(
            {
                "公历": "2026年12月31日 星期四",
                "农历": "农历丙午年十一月廿三",
                "干支": "丙午 庚子 己卯",
                "节气": "冬至",
                "宜": "祭祀,平治道涂",
                "忌": "移徙,入宅",
            },
            ensure_ascii=False,
        )
        mcp_mock = Mock(call_tool=AsyncMock(return_value=almanac_json))
        graph = build_travel_graph(
            chat_model=_FakeStreamChat(),
            r1_planner=Mock(plan=AsyncMock(return_value=(None, None))),
            mcp_manager=mcp_mock,
            rag=rag,
            settings=settings,
        )

    return AppRuntime(settings=settings, manager=manager, rag=rag, graph=graph, auto_build=False)


def test_structured_card_parsers():
    almanac = parse_almanac_card(
        json.dumps(
            {"公历": "2026-12-31", "农历": "十一月廿三", "宜": "出行,祭祀", "忌": "动土"},
            ensure_ascii=False,
        )
    )
    assert almanac is not None
    assert almanac["lunar"] == "十一月廿三"
    assert almanac["suitable"] == ["出行", "祭祀"]

    weather = parse_weather_card(
        json.dumps(
            {
                "city": "南京市",
                "forecasts": [
                    {"date": "2026-12-12", "dayweather": "晴", "daytemp": "12", "nighttemp": "3"}
                ],
            },
            ensure_ascii=False,
        )
    )
    assert weather is not None
    assert weather["city"] == "南京市"
    assert weather["days"][0]["dayweather"] == "晴"

    train_raw = json.dumps(
        {
            "route": "上海 -> 南京",
            "date": "2026-12-31",
            "presale_notice": "2026-12-31 尚未开售，预计 2026-12-17 开售。",
            "reference_date": "2026-12-14",
            "reference_train": (
                "G7032 上海(telecode:SHH) -> 南京(telecode:NJH) 05:45 -> 07:42 历时：01:57\n"
                "- 二等座: 有票 108元\n"
                "- 一等座: 有票 172元\n"
            ),
            "driving": json.dumps({"paths": [{"distance": "305000", "duration": "12600", "tolls": "135"}]}),
        },
        ensure_ascii=False,
    )
    train_card = parse_train_card(train_raw)
    assert train_card is not None
    assert train_card["is_reference"] is True
    assert train_card["trains"][0]["code"] == "G7032"
    assert train_card["trains"][0]["seats"][0]["price"] == "108元"
    assert train_card["driving"]["distance_km"] == 305.0

    pois = parse_poi_list(json.dumps({"pois": [{"name": "金陵饭店", "address": "新街口汉中路2号"}]}))
    assert pois[0]["name"] == "金陵饭店"

    cards: dict = {}
    merge_tool_card(cards, "train_query", train_raw)
    assert len(cards["transport"]) == 1


def test_static_assets_and_editorial_tokens(tmp_path):
    app = create_app(_make_runtime(tmp_path))
    with TestClient(app) as client:
        html = client.get("/")
        assert html.status_code == 200
        assert "山海途研" in html.text
        assert "trip-pill-bar" in html.text

        css = client.get("/static/styles.css")
        assert css.status_code == 200
        assert "--bg-canvas: #F6F4EF;" in css.text
        assert "--pine: #0F5C52;" in css.text
        assert "@media print" in css.text
        assert "overscroll-behavior: contain" in css.text
        assert "prefers-reduced-motion" in css.text

        for asset in ("/static/app.js", "/static/markdown.js", "/static/artwork.js", "/static/itinerary.js"):
            res = client.get(asset)
            assert res.status_code == 200


def test_status_upload_reset_and_unconfigured_guard(tmp_path):
    app = create_app(_make_runtime(tmp_path, ready=False))
    with TestClient(app) as client:
        st = client.get("/api/status").json()
        assert st["ready"] is False
        assert st["mcp"]["connected_servers"] == 1

        blocked = client.post("/api/chat/stream", json={"message": "去南京玩"})
        assert blocked.status_code == 503

        upload = client.post(
            "/api/kb/upload",
            files={"files": ("suzhou.md", "# 苏州旅游攻略\n拙政园与平江路。".encode("utf-8"), "text/markdown")},
        )
        assert upload.status_code == 200
        assert "suzhou.md" in upload.json()["kb"]["sources"]

        reset = client.post("/api/threads/reset", json={"thread_id": "t-1"})
        assert reset.status_code == 200 and reset.json()["ok"] is True


def test_chat_sse_stream_emits_live_cards_and_done(tmp_path):
    app = create_app(_make_runtime(tmp_path, ready=True))
    with TestClient(app) as client:
        resp = client.post(
            "/api/chat/stream",
            json={"message": "12月31日从上海去南京玩2天", "thread_id": "sse-cards", "max_research_steps": 4},
        )
        assert resp.status_code == 200
        events = _parse_sse(resp.text)
        names = [name for name, _ in events]
        assert "planner" in names
        assert "tool_start" in names
        assert "tool_result" in names
        assert "cards" in names
        assert names[-1] == "done"

        done_payload = events[-1][1]
        assert done_payload["cards"]["almanac"]["lunar"] == "农历丙午年十一月廿三"
        assert "Day 1" in done_payload["final_answer"]
