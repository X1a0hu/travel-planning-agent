import asyncio
import json
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage

from travel_agent.config import Settings
from travel_agent.contracts import Itinerary, RunEvent, TripPatch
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
from travel_agent.web.runs import ChatStreamRequest


class _FakeStreamChat:
    def __init__(self, *, city="南京", count=2, start=date(2026, 12, 31), requests=None):
        self.requests = requests
        self.city, self.count, self.start = city, count, start

    def with_structured_output(self, schema):
        assert schema in (TripRequest, TripPatch, Itinerary)

        async def extract(_messages):
            if schema is Itinerary:
                return Itinerary(
                    day_count=self.count, day_count_source="user",
                    days=[{
                        "day_index": i + 1, "city": self.city,
                        "date": self.start + timedelta(days=i) if self.start else None,
                        "activities": [{"title": "老门东" if i == 0 else "南京博物院"}]
                        if self.city == "南京" else [{"title": "游览西湖"}],
                        "transport": [{"title": "乘坐公交"}],
                        "accommodation": {"title": "市区住宿"} if i + 1 < self.count else None,
                    } for i in range(self.count)],
                    budget={"currency": "CNY", "traveler_count": 1, "estimated_total": 800,
                            "breakdown": {"交通": 200, "餐饮": 200, "住宿": 400}},
                )
            if self.requests is not None:
                return schema.model_validate(next(self.requests))
            return schema(origin="上海", destinations=["南京"], travel_days=2, travel_date="2026-12-31")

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


def _make_runtime(tmp_path, *, ready: bool = True, chat=None) -> AppRuntime:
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

        async def call_tool(_server, tool, args):
            if tool == "getChineseCalendar":
                return almanac_json
            return json.dumps({"ok": False, "code": "NOT_CONFIGURED"})

        mcp_mock = Mock(call_tool=AsyncMock(side_effect=call_tool))
        graph = build_travel_graph(
            chat_model=chat or _FakeStreamChat(),
            today=lambda: date(2026, 12, 20),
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


@pytest.mark.parametrize("driving", [
    {"paths": [{"distance": "未知", "duration": "7800"}]},
    {"route": {"paths": [{"distance": "190000", "duration": "inf"}]}},
    {"paths": [{"distance": "NaN", "duration": 1}]},
    {"paths": [{"distance": -1, "duration": 30}]},
    {"paths": [{"distance": True, "duration": 30}]},
    {"paths": [{"distance": 1, "duration": {}}]},
    {"paths": [None]},
    {"route": "unexpected"},
])
def test_invalid_driving_does_not_discard_train_card(driving):
    cards = {}
    raw = json.dumps({"route": "上海 -> 杭州", "date": "2026-12-13",
                      "train": "G1 上海 -> 杭州 08:00 -> 09:00", "driving": driving})
    delta = merge_tool_card(cards, "train_query", raw)
    assert delta == cards
    [card] = cards["transport"]
    assert card["trains"][0]["code"] == "G1" and card["driving"] is None


def test_static_assets_and_editorial_tokens(tmp_path):
    app = create_app(_make_runtime(tmp_path))
    with TestClient(app) as client:
        html = client.get("/")
        assert html.status_code == 200
        assert "行序 · AI 旅行规划" in html.text and "山海途研" not in html.text
        assert 'id="tripConditions"' in html.text and 'id="fieldPeople"' in html.text

        css = client.get("/static/styles.css")
        assert css.status_code == 200
        assert "--canvas: #F3F6FA;" in css.text
        assert "--brand: #0964D9;" in css.text
        assert "--radius: 16px;" in css.text
        assert "--radius-sm: 12px;" in css.text
        assert "--target: 44px;" in css.text
        assert "Noto Sans CJK SC" in css.text
        assert "@media print" in css.text
        assert "overscroll-behavior: contain" in css.text
        assert "prefers-reduced-motion" in css.text

        for token in ("--node: #F97316;", "--paper: #FFFFFF;", "--ink: #111827;"):
            assert token in css.text
        for asset in ("/static/app.js", "/static/escape.js", "/static/icons.js", "/static/itinerary.js",
                      "/static/validation.js", "/static/session.js", "/static/stream.js",
                      "/static/services.js", "/static/planner.js", "/static/mark.svg"):
            res = client.get(asset)
            assert res.status_code == 200 and res.content
        assert client.get("/static/artwork.js").status_code == 404
        assert 'href="/static/credits.html"' in html.text
        credits = client.get("/static/credits.html")
        assert credits.status_code == 200
        assert "行序" in credits.text and 'class="photo-credits"' in credits.text
        assert "https://www.flickr.com/photos/cadampol/15730606661/" in credits.text
        assert credits.text.count("https://commons.wikimedia.org/wiki/File:") == 5
        assert credits.text.count("https://creativecommons.org/licenses/by-sa/") == 5
        for name in ("lake", "nanjing", "hangzhou", "coast", "xian"):
            assert f'/static/{name}.webp?v=' in credits.text
            image = client.get(f"/static/{name}.webp")
            assert image.status_code == 200 and image.headers["content-type"] == "image/webp"
            data = image.content
            assert data[:4] == b"RIFF" and data[8:12] == b"WEBP"
            assert int.from_bytes(data[4:8], "little") + 8 == len(data)


def test_status_upload_reset_and_unconfigured_guard(tmp_path):
    app = create_app(_make_runtime(tmp_path, ready=False))
    with TestClient(app) as client:
        st = client.get("/api/status").json()
        assert st["ready"] is False
        assert type(st["active_runs"]) is int and st["active_runs"] == 0
        assert st["mcp"]["connected_servers"] == 1

        blocked = client.post("/api/chat/stream", json={"message": "去南京玩"})
        assert blocked.status_code == 503
        assert blocked.json()["code"] == "MODEL_NOT_CONFIGURED"
        assert blocked.json()["action"] == "open_settings"
        assert "模型尚未配置" in blocked.json()["detail"]

        upload = client.post(
            "/api/kb/upload",
            files={"files": ("suzhou.md", "# 苏州旅游攻略\n拙政园与平江路。".encode("utf-8"), "text/markdown")},
        )
        assert upload.status_code == 200
        assert "suzhou.md" in upload.json()["kb"]["sources"]

        reset = client.post("/api/threads/reset", json={"thread_id": "t-1"})
        assert reset.status_code == 200 and reset.json()["ok"] is True


async def test_status_counts_active_runs_after_disconnect_until_done_or_error(tmp_path):
    gates = {thread: asyncio.Event() for thread in ("first", "failing", "third")}

    async def stream(graph, message, *, thread_id, max_research_steps):
        yield "stage", {"stage": "planner"}
        await gates[thread_id].wait()
        if thread_id == "failing":
            raise RuntimeError("planning failed")
        yield "done", {"query_mode": "simple", "trip_request": {}, "final_answer": "南京"}

    runtime = _make_runtime(tmp_path)
    runtime.event_stream = stream
    app = create_app(runtime)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client, asyncio.timeout(10):
        original = runtime.get_status_payload()

        async def check_status(expected):
            response = await client.get("/api/status")
            assert response.status_code == 200
            payload = response.json()
            assert type(payload["active_runs"]) is int
            assert payload == {**original, "active_runs": expected}

        await check_status(0)
        runs = {}
        for count, thread in enumerate(gates, 1):
            subscription = await runtime.registry.open(ChatStreamRequest(
                thread_id=thread, run_id=f"run-{thread}", message="去南京玩",
            ))
            assert b"event: stage" in await anext(subscription)
            runs[thread] = runtime.registry.active[thread]
            await check_status(count)
            await subscription.aclose()
            await check_status(count)

        await asyncio.gather(check_status(3), check_status(3))
        assert runtime.registry.active == runs
        assert all(not run.task.done() and run.seq == 1 for run in runs.values())

        for thread, terminal, remaining in (("third", "done", 2), ("failing", "error", 1), ("first", "done", 0)):
            gates[thread].set()
            await runs[thread].task
            assert runs[thread].terminal == terminal
            await check_status(remaining)


def test_chat_sse_stream_emits_live_cards_and_done(tmp_path, monkeypatch):
    monkeypatch.setattr("travel_agent.tools.travel_tools._railway_today", lambda: date(2026, 12, 20))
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
        assert any(name == "stage" and data["stage"] == "summary" for name, data in events)
        assert names[-1] == "done"
        assert names.count("done") == 1 and "error" not in names
        for seq, (name, data) in enumerate(events, 1):
            frame = RunEvent(event=name, data=data)
            assert frame.data.seq == seq and frame.data.thread_id == "sse-cards"
            assert frame.data.run_id == events[-1][1]["run_id"]

        done_payload = events[-1][1]
        assert done_payload["cards"]["almanac"]["lunar"] == "农历丙午年十一月廿三"
        assert [p["cards"] for n, p in events if n == "cards"][-1] == done_payload["cards"]
        assert "Day 1" in done_payload["final_answer"]
        assert done_payload["query_mode"] == "full" and done_payload["scenario_type"] == "simple"
        assert done_payload["trip_request"]["destinations"] == ["南京"]
        assert done_payload["research_steps"] == 2 and done_payload["tool_trace"]
        assert any(trace["tool"] == "rag_search" for trace in done_payload["tool_trace"])
        assert "南京 景点" not in resp.text
        assert {"r1_strategy", "r1_warning", "sources", "result_version"} <= done_payload.keys()
        itinerary = done_payload["itinerary"]
        assert itinerary["day_count"] == done_payload["trip_request"]["travel_days"] == 2
        assert itinerary["day_count_source"] == "user"
        assert [d["date"] for d in itinerary["days"]] == ["2026-12-31", "2027-01-01"]
        assert itinerary["days"][1]["activities"][0]["title"] == "南京博物院"
        assert itinerary["budget"]["breakdown"]["住宿"] == 400
        replay = client.post("/api/chat/stream", json={
            "thread_id": "sse-cards", "run_id": done_payload["run_id"], "after_seq": 0,
        })
        assert replay.content == resp.content


def test_invalid_structured_plan_emits_one_public_error_and_keeps_version(tmp_path):
    chat = _FakeStreamChat()
    runtime = _make_runtime(tmp_path, chat=chat)
    with TestClient(create_app(runtime)) as client:
        url = "/api/chat/stream"
        original = {"thread_id": "invalid", "run_id": "base", "message": "上海去南京玩两天"}
        first = client.post(url, json=original)
        version = _parse_sse(first.text)[-1][1]["result_version"]
        chat.count = 1
        response = client.post(url, json=dict(original, run_id="short"))
        events = _parse_sse(response.text)
        assert [name for name, _ in events if name in {"error", "done"}] == ["error"]
        name, data = events[-1]
        error = RunEvent(event=name, data=data).data
        assert error.code == "INVALID_ITINERARY" and error.error and error.fields
        assert "result_version" not in data and runtime.registry.versions["invalid"] == version
        assert client.post(url, json=dict(original, after_seq=0)).content == first.content


def test_real_graph_checkpoint_survives_reload_then_reset(tmp_path, monkeypatch):
    from travel_agent import config
    from travel_agent.web import server

    cfg = tmp_path / "local.json"
    cfg.write_text('{"mcp_servers":[]}', encoding="utf-8")
    settings = Settings(
        _env_file=None, openai_api_key="test", embedding_model="", mcp_config_path=str(cfg),
        travel_docs_dir=str(tmp_path), chroma_persist_dir=str(tmp_path / "db"),
    )
    replies = iter([{"destinations": ["杭州"], "travel_days": 3}, {"origin": "上海"}, {"origin": "上海"}])

    class Chat(_FakeStreamChat):
        def bind_tools(self, _tools):
            return Mock(ainvoke=AsyncMock(return_value=AIMessage("完成")))

    def build(**kwargs):
        return build_travel_graph(chat_model=Chat(city="杭州", count=3, start=None, requests=replies), **kwargs)

    monkeypatch.setattr(config, "_current_settings", settings)
    monkeypatch.setattr(server, "read_settings", settings.model_copy)
    monkeypatch.setattr(server, "build_travel_graph", build)
    runtime = AppRuntime(settings=settings)
    with TestClient(create_app(runtime)) as client:
        def send(message):
            response = client.post("/api/chat/stream", json={"thread_id": "follow", "message": message})
            events = _parse_sse(response.text)
            assert events[-1][0] == "done"
            return events[-1][1]

        first = send("去杭州玩三天")
        assert first["missing_fields"] == ["出发地"] and first["missing_field_codes"] == ["origin"]
        assert first["query_mode"] == "clarify" and first["sources"]["aggregate_status"] == "not_queried"
        old = runtime.graph
        assert client.post("/api/reload").status_code == 200 and runtime.graph is not old
        second = send("上海")
        assert second["query_mode"] == "full" and second["trip_request"]["travel_days"] == 3
        assert second["trip_request"]["destinations"] == ["杭州"]
        assert second["itinerary"]["day_count"] == 3 and len(second["itinerary"]["days"]) == 3
        assert client.post("/api/threads/reset", json={"thread_id": "follow"}).status_code == 200
        last = send("上海")
        assert last["missing_fields"] == ["目的地"] and last["trip_request"]["travel_days"] == 0


def test_local_photo_credits():
    from hashlib import sha256
    from html.parser import HTMLParser
    from pathlib import Path
    from xml.etree.ElementTree import TreeBuilder

    static = Path(__file__).resolve().parents[1] / "src/travel_agent/web/static"
    commons = "https://commons.wikimedia.org/wiki/File:"
    by_sa = "https://creativecommons.org/licenses/by-sa/"
    # Pin the shipped WebP bytes together with the attribution of each original.
    photos = {
        "lake.webp": (
            "2492917bd33482aadaa6c45d258ea4be2a0372bb55ab3d0e452ab64ff5b0c5e8",
            "杭州西湖晨景", "Carlos Adampol Galindo",
            ("Hangzhou (15730606661).jpg", commons + "Hangzhou_%2815730606661%29.jpg"),
            ("CC BY-SA 2.0", by_sa + "2.0/"),
        ),
        "nanjing.webp": (
            "0b85b1cfb10739deec4ed0c6d442461980bcf9ba3d1f4db2cc3dfc891241d41c",
            "南京秦淮河", "汮汐",
            ("秦淮河夜景.jpg", commons + "%E7%A7%A6%E6%B7%AE%E6%B2%B3%E5%A4%9C%E6%99%AF.jpg"),
            ("CC BY-SA 4.0", by_sa + "4.0/"),
        ),
        "hangzhou.webp": (
            "1d55a87db3744618fb4cc5bcb4fe74f9a016ae807df1e03b21e0a471195200f1",
            "杭州西湖与雷峰塔", "Louisa Salazar",
            ("West Lake - Hangzhou, China.jpg", commons + "West_Lake_-_Hangzhou%2C_China.jpg"),
            ("CC BY-SA 3.0", by_sa + "3.0/"),
        ),
        "coast.webp": (
            "16e76912933e4d459079fb537d94feb5f38b4e8d49ee332fd6705d44f731e4ca",
            "青岛海滨", "Vitsuha",
            ("Qingdao Zhanqiao.jpg", commons + "Qingdao_Zhanqiao.jpg"),
            ("CC BY-SA 4.0", by_sa + "4.0/"),
        ),
        "xian.webp": (
            "9b55b9acb6572c947d046146acd2e63c66981595c47d0925898e0f5138109de7",
            "西安钟楼夜景", "Liuxingy",
            ("202403 西安钟楼夜景.jpg", commons + "202403_%E8%A5%BF%E5%AE%89%E9%92%9F%E6%A5%BC%E5%A4%9C%E6%99%AF.jpg"),
            ("CC BY-SA 4.0", by_sa + "4.0/"),
        ),
    }

    class CreditParser(HTMLParser):
        # Keep each title, its following author text and its links in the same li.
        tags = {"li", "strong", "a"}

        def __init__(self):
            super().__init__()
            self.tree = TreeBuilder()
            self.tree.start("credits", {})

        def handle_starttag(self, tag, attrs):
            if tag in self.tags:
                self.tree.start(tag, dict(attrs))

        def handle_endtag(self, tag):
            if tag in self.tags:
                self.tree.end(tag)

        def handle_data(self, data):
            self.tree.data(data)

    parser = CreditParser()
    parser.feed((static / "credits.html").read_text(encoding="utf-8"))
    parser.close()
    entries = parser.tree.end("credits").findall("li")
    for filename, (digest, title, author, source, license_link) in photos.items():
        assert sha256((static / filename).read_bytes()).hexdigest() == digest, filename
        matches = [li for li in entries if li.findtext("strong", "").strip() == title]
        assert len(matches) == 1, filename
        entry = matches[0]
        byline = entry.find("strong").tail or ""
        assert byline.strip().removeprefix("·").strip() == author, filename
        links = {(a.text.strip(), a.get("href")) for a in entry.findall("a") if a.text}
        assert source in links, filename
        assert license_link in links, filename
