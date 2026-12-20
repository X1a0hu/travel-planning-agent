import asyncio
import hashlib
import json
import sys
import uuid
from datetime import date
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from langchain_core.documents import Document
from langchain_core.embeddings import DeterministicFakeEmbedding

from travel_agent.config import Settings
from travel_agent.tools import MCPManager, TravelRAG, resolve_airport_code
from travel_agent.tools.policy import SourceFailure, bounded
from travel_agent.tools.rag import SearchText, generate_doc_id
from travel_agent.tools.travel_tools import (
    build_travel_tools,
    extract_location_from_geo_result,
    is_beyond_12306_presale,
    normalize_city_name,
    normalize_travel_date,
    pick_reference_train_date,
    select_primary_station_code,
    tool_result_ok,
)


@pytest.mark.parametrize(
    ("city", "iata"),
    [
        ("厦门市", "XMN"),
        ("芜湖", "WHA"),
        ("呼和浩特", "HET"),
        (" sha ", "SHA"),
        ("未知城市", None),
        ("", None),
    ],
)
def test_airport(city, iata):
    assert resolve_airport_code(city) == iata


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2024-02-29", "2026-02-28"),
        ("1月2日", "2027-01-02"),
        ("02/29", "2028-02-29"),
        ("2028-02-29", "2028-02-29"),
        ("", ""),
    ],
)
def test_date(value, expected):
    assert normalize_travel_date(value, today=date(2026, 12, 30)) == expected


def test_presale_includes_today_and_last_day_across_new_year():
    today = date(2026, 12, 25)
    assert not is_beyond_12306_presale(today, today)
    assert not is_beyond_12306_presale("2027-01-08", today)
    assert is_beyond_12306_presale("2027-01-09", today)
    assert is_beyond_12306_presale("2026-12-26", today, presale_days=1)


@pytest.mark.parametrize(("target", "window", "reference"), [
    ("2026-12-31", 15, "2026-12-14"),  # 周四出发，取三天后的周一
    ("2027-01-03", 15, "2026-12-12"),  # 周日出发，取最近的周六
    ("2026-12-31", 2, "2026-12-12"),   # 短窗口内只有周六可选
    ("2027-01-03", 1, "2026-12-11"),
])
def test_reference_date_matches_day_type_within_window(target, window, reference):
    assert pick_reference_train_date(target, date(2026, 12, 11), window) == reference


@pytest.mark.parametrize(("target", "tickets", "driving", "expected_ok"), [
    ("2026-12-31", "G1 二等座 100 元", None, True),
    ("2026-12-31", "G1 二等座 100 元", '{"ok":false}', True),
    ("2026-12-31", '{"ok":false}', "300 公里", True),
    ("2026-12-31", '{"ok":false}', RuntimeError("自驾查询失败"), False),
    ("2026-12-25", "G1 二等座 100 元", None, True),
    ("2026-12-25", "G1 二等座 100 元", '{"paths":[{"distance":"bad"}]}', True),
    ("2026-12-25", '{"ok":false}', '{"route":{"paths":[{"distance":1,"duration":"bad"}]}}', False),
    ("2026-12-25", "Cannot read properties of undefined (reading 'result')", None, False),
    ("2026-12-25", '{"ok":false,"error":"Cannot read properties of undefined"}', None, False),
    ("2026-12-25", RuntimeError("Cannot read properties of undefined"), "300 公里", True),
    ("2026-12-25", "未找到符合条件的车次", None, False),
])
async def test_train_query_through_tool(monkeypatch, target, tickets, driving, expected_ok):
    monkeypatch.setattr("travel_agent.tools.travel_tools._railway_today", lambda: date(2026, 12, 11))
    codes = {"上海": "SHH", "南京": "NJH"}
    looked_up = []
    ticket_queries = []
    train_started, driving_started = asyncio.Event(), asyncio.Event()

    async def mcp_call(server, tool, args, **kwargs):
        if tool == "get-stations-code-in-city":
            city = args["city"]
            looked_up.append(city)
            return json.dumps({city: {"station_code": codes[city]}})
        if tool == "maps_geo":
            return '{"location":"120,30"}'
        if tool == "maps_direction_driving":
            driving_started.set()
            await asyncio.wait_for(train_started.wait(), 2)
            response = driving
        else:
            assert (server, tool) == ("12306 Server", "get-tickets")
            ticket_queries.append(args)
            train_started.set()
            if driving is not None:
                await asyncio.wait_for(driving_started.wait(), 2)
            response = tickets
        if isinstance(response, Exception):
            raise response
        return response

    tools = build_travel_tools(Mock(call_tool=mcp_call), Mock())
    train_query = next(tool for tool in tools if tool.name == "train_query")
    raw = await train_query.ainvoke({
        "origin": "上海市",
        "destination": "南京",
        "date": target,
        "include_driving": driving is not None,
    })
    result = json.loads(raw)
    assert result["date"] == target
    assert result["ok"] is tool_result_ok(raw) is expected_ok
    assert sorted(looked_up) == sorted(codes)
    if target == "2026-12-31":
        assert result["presale_status"] == "not_yet_on_sale"
        assert result["expected_sale_date"] == "2026-12-17"
        assert all(word in result["presale_notice"] for word in (target, "尚未开售", "2026-12-17", "参考"))
        ticket_date = result["reference_date"]
        assert ticket_date == "2026-12-14" and result["reference_train"] == tickets
        assert "train" not in result
    else:
        assert "reference_train" not in result and "presale_notice" not in result
        ticket_date = target
        if "undefined" in str(tickets) or tickets == "未找到符合条件的车次":
            assert "undefined" not in raw
            assert not tool_result_ok(result["train"]) and "暂未返回" in result["train"]
        else:
            assert result["train"] == tickets
    assert ticket_queries == [{"fromStation": "SHH", "toStation": "NJH", "date": ticket_date}]
    assert ("driving" in result) == driving_started.is_set() == (driving is not None)
    if isinstance(driving, str) and '"paths"' in driving:
        failure = json.loads(result["driving"])
        assert failure["code"] == "INVALID_RESPONSE" and failure["retryable"] is False
        assert "paths" not in failure and "route" not in failure


def test_presale_notice_alone_does_not_claim_transport_data():
    assert not tool_result_ok('{"presale_status":"not_yet_on_sale","ok":true}')


def test_city_station_and_geocoding():
    assert normalize_city_name(" 呼和浩特市，内蒙古 ") == "呼和浩特"
    assert normalize_city_name("厦门市 福建省") == "厦门"
    stations = [
        {"station_name": "上海南", "station_code": "SNH"},
        {"station_name": "上海", "station_code": "SHH"},
    ]
    assert select_primary_station_code(json.dumps(stations), "上海市") == "SHH"
    assert select_primary_station_code({"杭州": {"telecode": "HZH"}}, "杭州") == "HZH"
    assert select_primary_station_code('{"ok":false}', "上海") is None
    assert extract_location_from_geo_result({"return": [{"location": "120,30"}]}) == "120,30"
    assert extract_location_from_geo_result("位置 120.1, 30.2") == "120.1,30.2"
    assert extract_location_from_geo_result("未找到") is None


def test_chunk_ids_hash_full_content_and_source():
    doc = Document(page_content="杭州" * 1000, metadata={"source": "a"})
    expected = hashlib.sha256(f"a::0::{doc.page_content}".encode()).hexdigest()[:32]
    assert generate_doc_id(doc) == str(uuid.UUID(expected))
    assert generate_doc_id(doc, 1) != generate_doc_id(doc)
    assert generate_doc_id(
        doc.model_copy(update={"page_content": doc.page_content + "。"})
    ) != generate_doc_id(doc)


async def test_local_rag_and_upload_dedup(tmp_path):
    (tmp_path / "guide.md").write_text("杭州西湖，建议步行游览。", encoding="utf8")
    rag = TravelRAG(tmp_path / "db", tmp_path, Settings(openai_api_key="", _env_file=None))
    assert "西湖" in await rag.search("杭州有什么好玩的")
    entry = ("西安.md", "西安的古城墙".encode())
    assert rag.ingest_uploaded_files([entry, entry])["files"] == 1
    assert rag.ingest_uploaded_files([entry])["chunks"] == 0
    assert rag.get_stats()["sources"] == ["guide.md", "西安.md"]
    assert "古城墙" in await rag.search("西安")


async def test_rag_disambiguates_city_street_and_generic_words(tmp_path):
    shanghai = "# 上海旅游攻略\n南京路步行街附近有住宿，从南京也能乘高铁抵达。交通、美食见下文。"
    guide = tmp_path / "guide.md"
    guide.write_text(shanghai, encoding="utf8")
    rag = TravelRAG(tmp_path / "db", tmp_path, Settings(openai_api_key="", _env_file=None))
    query = "南京 交通 住宿 美食"
    assert "未找到" in await rag.search(query)
    assert "未找到" in await rag.search("周末交通住宿美食推荐")
    nanjing = "# 南京旅游攻略\n可步行逛老门东。"
    guide.write_text(shanghai + "\n---\n" + nanjing, encoding="utf8")
    for text in (query, "南京市跨年三日游", "南京路线"):
        result = await rag.search(text)
        assert nanjing in result and shanghai not in result
    street = await rag.search("南京路步行街")
    assert shanghai in street and nanjing not in street


@pytest.mark.parametrize("city", ["南京", "北京", "中山", "上海", "嘉兴"])
async def test_rag_excludes_street_only_in_untitled_document(tmp_path, city):
    (tmp_path / "street.txt").write_text(f"{city}路步行街，周边交通方便，有小笼包。", encoding="utf8")
    rag = TravelRAG(tmp_path / "db", tmp_path, Settings(openai_api_key="", _env_file=None))
    assert "未找到" in await rag.search(f"{city} 交通")
    assert "未找到" in await rag.search(f"{city} 小笼包")


async def test_uploaded_sections_keep_city_and_prioritize_titles(tmp_path):
    settings = Settings(openai_api_key="", rag_chunk_size=60, rag_chunk_overlap=0, _env_file=None)
    rag = TravelRAG(tmp_path / "db", tmp_path, settings)
    content = "# 上海旅游攻略\n" + "从南京抵达外滩可散步。\n" * 10 + "---\n# 南京旅游攻略\n明城墙。"
    rag.ingest_uploaded_files([("两地.md", content.encode())])
    (tmp_path / "brief.txt").write_text("从南京出发", encoding="utf8")
    result = await rag.search("南京")
    assert "外滩" not in result
    assert result.index("明城墙") < result.index("从南京出发")


@pytest.mark.parametrize("city", ["南京", "杭州", "苏州", "西安", "青岛", "大连", "重庆", "厦门"])
async def test_bundled_local_city_guides(tmp_path, city):
    docs = Path(__file__).resolve().parents[1] / "data" / "travel_docs"
    rag = TravelRAG(tmp_path / "db", docs, Settings(openai_api_key="", _env_file=None))
    result = await rag.search(f"{city} 交通 住宿 美食")
    assert f"# {city}旅游攻略" in result and result.count("来源:") == 1
    assert all(section in result for section in ("景点与预约", "地道美食", "市内交通", "住宿片区"))


def offline_rag(tmp_path, **options):
    settings = Settings(embedding_model="", _env_file=None, **options)
    return TravelRAG(tmp_path / "db", tmp_path, settings)


@pytest.mark.parametrize("upload", [False, True])
async def test_rag_indexes_sections_before_splitting_and_reopens(tmp_path, upload):
    settings = Settings(openai_api_key="offline", rag_chunk_size=45, rag_chunk_overlap=0, _env_file=None)
    guides = tmp_path / "guides"
    guides.mkdir()
    content = ("# 上海旅游攻略\n" + "从南京来上海。\n" * 8 + "南京路步行街看夜景。\n---\n"
               "# 南京旅游攻略\n" + "游览明城墙。\n" * 8 + "南京博物院须实名预约。")
    path = guides / "两地.md"
    rag = TravelRAG(tmp_path / "db", guides, settings)
    rag._embeddings = DeterministicFakeEmbedding(size=8)
    if upload:
        entry = (path.name, content.encode())
        assert rag.ingest_uploaded_files([entry])["chunks"] > 2
        assert rag.ingest_uploaded_files([entry])["chunks"] == 0
    else:
        path.write_text(content, encoding="utf8")
        assert rag.build_knowledge_base() > 2
        assert rag.build_knowledge_base() == 0

    data = rag._vector_store.get(include=["metadatas", "documents"])
    assert {meta["city"] for meta in data["metadatas"]} == {"上海", "南京"}
    for meta, chunk in zip(data["metadatas"], data["documents"]):
        assert meta["source"] == (path.name if upload else str(path))
        assert meta["title"] == f"{meta['city']}旅游攻略"
        if meta["city"] == "南京":
            assert "步行街" not in chunk and "上海" not in chunk
        else:
            assert "博物院" not in chunk and "明城墙" not in chunk

    reopened = TravelRAG(tmp_path / "db", tmp_path / "empty", settings)
    reopened._embeddings = DeterministicFakeEmbedding(size=8)
    for query, title, detail, excluded in [
        ("上海南京路步行街", "上海旅游攻略", "看夜景", "实名预约"),
        ("南京博物院怎么预约", "南京旅游攻略", "实名预约", "步行街"),
    ]:
        result = await reopened.search(query, k=len(data["documents"]))
        assert result.hits == 1 and detail in result and excluded not in result
        assert path.name in result and title in result
    if upload:
        rag._vector_store = Mock()
        rag._vector_store.similarity_search.side_effect = ConnectionError()
        assert "实名预约" in await rag.search("南京博物院怎么预约")


async def test_rag_legacy_mixed_vector_without_section_metadata(tmp_path):
    from langchain_chroma import Chroma

    settings = Settings(openai_api_key="offline", _env_file=None)
    rag = TravelRAG(tmp_path / "db", tmp_path / "empty", settings)
    rag._embeddings = DeterministicFakeEmbedding(size=8)
    legacy = Document(page_content="# 上海旅游攻略\n南京路步行街\n# 南京旅游攻略\n老门东夜游",
                      metadata={"source": "旧版.txt"})
    Chroma.from_documents([legacy], embedding=rag._embeddings, persist_directory=str(rag.persist_directory),
                          collection_name=rag.COLLECTION_NAME, ids=[generate_doc_id(legacy)])
    result = await rag.search("南京旅游攻略")
    assert "来源: 旧版.txt" in result and "南京旅游攻略" in result and "老门东" in result
    assert "上海" not in result and "步行街" not in result and result.hits == 1
    assert rag.get_stats()["total_chunks"] == 1


@pytest.mark.parametrize(("query", "detail"), [
    ("南京景点", "玄武湖"), ("南京美食推荐", "盐水鸭"), ("南京交通", "换乘"),
    ("南京住哪里", "民宿"), ("南京博物院怎么预约", "实名预约"), ("南京博物院怎么去", "明故宫"),
])
async def test_rag_city_and_intent_outrank_vector_order(tmp_path, query, detail):
    rag = offline_rag(tmp_path)
    rag._vector_store = Mock()
    rag._vector_store.similarity_search.return_value = [
        Document(page_content="# 上海旅游攻略\n从南京来上海，景点、美食、交通、住宿、预约一应俱全。"),
        Document(page_content="# 南京旅游攻略\n南京博物院周边概览。", metadata={"source": "概览.md"}),
        Document(page_content="新街口民宿可订房。", metadata={"source": "住店.md", "title": "住店建议", "city": "南京"}),
    ]
    (tmp_path / "指南.md").write_text(
        "# 南京旅游攻略\n## 景点\n玄武湖公园。\n## 美食\n尝盐水鸭。\n"
        "## 交通\n地铁换乘到明故宫可去南京博物院。\n## 预约\n南京博物院请提前实名预约。", encoding="utf8")
    result = await rag.search(query)
    assert detail in result.split("[2]")[0] and "上海" not in result
    assert ("住店.md" if detail == "民宿" else "指南.md") in result.split("[2]")[0]


async def test_rag_bundled_reservation_source_and_street(tmp_path):
    rag = offline_rag(tmp_path)
    rag.docs_directory = Path(__file__).resolve().parents[1] / "data" / "travel_docs"
    rag._vector_store = Mock()
    rag._vector_store.similarity_search.return_value = [Document(page_content="# 南京旅游攻略\n南京博物院预约须知。")]
    first = (await rag.search("南京博物院怎么预约")).split("[2]")[0]
    assert all(word in first for word in ("来源: sample_guides.txt", "南京旅游攻略", "南京博物院", "实名预约"))
    assert "地道美食" not in first
    street = await rag.search("上海南京路步行街")
    assert "上海旅游攻略" in street and "南京路步行街" in street and "南京旅游攻略" not in street
    assert "火锅" in await rag.search("成都吃什么")


@pytest.mark.parametrize("separator", ["\n\n", ""])
async def test_rag_summary_anchors_after_first_500_characters(tmp_path, separator):
    guide = "# 杭州旅游攻略\n文首标记" + "无关介绍" * 240 + separator + "夜航取票口位于断桥东侧，请出示蓝色凭证。"
    (tmp_path / "夜游.md").write_text(guide, encoding="utf8")
    result = await offline_rag(tmp_path).search("杭州夜航取票口在哪")
    assert all(word in result for word in ("夜航取票口", "蓝色凭证", "杭州旅游攻略", "来源: 夜游.md"))
    assert "文首标记" not in result and len(result) < 550


async def test_rag_long_vector_uses_title_and_late_intent_together(tmp_path):
    rag = offline_rag(tmp_path)
    rag._vector_store = Mock()
    rag._vector_store.similarity_search.return_value = [Document(
        page_content="南京博物院展厅概况。\n\n" + "背景资料" * 220 + "请通过官方渠道实名预约。",
        metadata={"title": "南京博物院参观指南", "source": "参观说明.md"},
    )]
    result = await rag.search("南京博物院怎么预约")
    assert all(word in result for word in ("参观说明.md", "南京博物院参观指南", "实名预约"))
    assert "展厅概况" not in result


@pytest.mark.parametrize("mode", ["no_embedding", "no_index", "error", "empty", "irrelevant"])
async def test_rag_vector_fallback_modes(tmp_path, mode):
    settings = Settings(embedding_model="" if mode == "no_embedding" else "offline", openai_api_key="offline",
                        _env_file=None)
    rag = TravelRAG(tmp_path / "db", tmp_path, settings)
    (tmp_path / "本地.txt").write_text("# 南京旅游攻略\n南京博物院需实名预约。", encoding="utf8")
    rag._get_embeddings = Mock(side_effect=AssertionError("unexpected embedding request"))
    if mode == "no_embedding":
        rag.persist_directory.mkdir()
        (rag.persist_directory / "chroma.sqlite3").touch()
    elif mode != "no_index":
        rag._vector_store = Mock()
        if mode == "error":
            rag._vector_store.similarity_search.side_effect = ConnectionError()
        else:
            rag._vector_store.similarity_search.return_value = [] if mode == "empty" else [
                Document(page_content="# 北京旅游攻略\n故宫博物院预约"),
                Document(page_content="# 南京旅游攻略\n夫子庙小吃"),
            ]
    result = await rag.search("南京博物院怎么预约")
    assert result.hits == 1 and "来源: 本地.txt" in result and "实名预约" in result
    rag._get_embeddings.assert_not_called()
    if mode in {"error", "empty", "irrelevant"}:
        rag._vector_store.similarity_search.assert_called_once()


async def test_rag_street_is_not_city_and_tool_reports_empty(tmp_path):
    shanghai = "# 上海旅游攻略\n从南京出发，到南京路步行街购物。"
    (tmp_path / "沪.md").write_text(shanghai, encoding="utf8")
    rag = offline_rag(tmp_path)
    rag._vector_store = Mock()
    rag._vector_store.similarity_search.return_value = [Document(page_content=shanghai)]
    query = "南京旅游攻略"
    result = await rag.search(query)
    assert isinstance(result, SearchText) and result.hits == 0 and "未找到" in result
    assert not tool_result_ok(result) and "来源:" not in result
    tool = next(tool for tool in build_travel_tools(Mock(), rag) if tool.name == "rag_search")
    raw = await tool.ainvoke({"query": query})
    assert not tool_result_ok(raw) and json.loads(raw)["code"] == "EMPTY_RESULT"


async def test_rag_merge_deduplicates_before_configured_and_explicit_top_k(tmp_path):
    rag = offline_rag(tmp_path, rag_search_k=2)
    local = "# 南京旅游攻略\n南京博物院须实名预约。"
    (tmp_path / "重复.md").write_text(local, encoding="utf8")
    (tmp_path / "另一份.md").write_text("# 南京旅游攻略\n南京博物院可看特展。", encoding="utf8")
    rag._vector_store = Mock()
    rag._vector_store.similarity_search.return_value = [
        Document(page_content="南京博物院预约放票时间见公告。", metadata={"source": "向量.txt", "city": "南京"}),
        Document(page_content=local.replace("须", " 须 "), metadata={"source": "副本.txt"}),
    ]
    query = "南京博物院怎么预约"
    default = await rag.search(query)
    rag._vector_store.similarity_search.assert_called_once_with(query, k=2)
    assert default.hits == default.count("来源:") == 2 and "特展" not in default
    assert "放票时间" in default and default.count("实名预约") == 1
    for limit in (1, 3, 8):
        result = await rag.search(query, k=limit)
        assert result.hits == result.count("来源:") == min(3, limit)
        assert result.count("实名预约") == 1
        assert ("特展" in result) == (limit > 2)


async def test_rag_file_cache_reuses_and_invalidates_per_file(tmp_path, monkeypatch):
    rag = offline_rag(tmp_path)
    guide, added = tmp_path / "攻略.md", tmp_path / "新增.txt"
    guide.write_text("# 南京旅游攻略\n旧版内容", encoding="utf8")
    reads = []
    original = Path.read_text

    def counted(path, *args, **kwargs):
        if path in (guide, added):
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted)
    assert "旧版内容" in await rag.search("南京")
    assert "旧版内容" in await rag.search("南京攻略")
    assert reads == [guide]
    added.write_text("# 南京旅游攻略\n新增内容", encoding="utf8")
    assert "新增内容" in await rag.search("南京") and reads == [guide, added]
    guide.write_text("# 南京旅游攻略\n新版内容", encoding="utf8")
    updated = await rag.search("南京")
    assert "新版内容" in updated and "旧版内容" not in updated and reads == [guide, added, guide]
    added.unlink()
    remaining = await rag.search("南京")
    assert remaining.hits == 1 and "新增内容" not in remaining and reads == [guide, added, guide]
    guide.unlink()
    assert (await rag.search("南京")).hits == 0


async def test_rag_deadline_and_validation(tmp_path):
    rag = offline_rag(tmp_path)
    for query, limit in [(" ", 2), ("南京", 0), ("南京", True)]:
        with pytest.raises(ValueError):
            await rag.search(query, k=limit)
    started, release = Event(), Event()

    def stalled(query, k):
        started.set()
        release.wait(2)
        return [Document(page_content="南京延迟结果")]

    rag._vector_store = Mock(similarity_search=stalled)
    try:
        with pytest.raises(SourceFailure) as failure:
            await bounded(lambda: rag.search("南京"), seconds=0.2)
        assert started.is_set() and failure.value.code == "TIMEOUT"
    finally:
        release.set()


def test_chroma_incremental_rebuild_and_reopen(tmp_path):
    source = tmp_path / "guides"
    source.mkdir()
    settings = Settings(openai_api_key="offline-test", _env_file=None)

    def open_rag():
        rag = TravelRAG(tmp_path / "db", source, settings)
        rag._embeddings = DeterministicFakeEmbedding(size=8)
        return rag

    original = source / "z.txt"
    original.write_text("北京胡同", encoding="utf8")
    rag = open_rag()
    assert rag.build_knowledge_base() == 1
    (source / "a.txt").write_text("上海外滩", encoding="utf8")
    assert rag.build_knowledge_base() == 1
    assert open_rag().build_knowledge_base() == 0
    original.unlink()
    assert rag.build_knowledge_base(force_recreate=True) == 1
    assert rag.get_stats()["total_chunks"] == 1


async def test_unconfigured_mcp(tmp_path):
    config = tmp_path / "servers.json"
    config.write_text(
        json.dumps({"mcp_servers": [{"name": "Missing"}, {"name": "Off", "enabled": False}]})
    )
    async with MCPManager(config) as manager:
        assert manager.get_statuses()["Off"].status == "disabled"
        error = json.loads(await manager.call_tool("Missing", "sample"))
        assert error["ok"] is False and error["status"] == "unconfigured"
        assert "未配置" in error["error"]


async def test_real_stdio_across_async_tasks(tmp_path):
    script = tmp_path / "echo_server.py"
    script.write_text(
        'from mcp.server.mcpserver import MCPServer\nserver = MCPServer("test")\n'
        "@server.tool()\ndef echo(text: str) -> str:\n    return text\nserver.run()\n"
    )
    cfg = tmp_path / "stdio.json"
    cfg.write_text(
        json.dumps(
            {
                "mcp_servers": [
                    {
                        "name": "echo",
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": [str(script)],
                    },
                    {"name": "broken", "transport": "stdio", "command": str(tmp_path / "absent.exe")},
                ]
            }
        )
    )
    manager = MCPManager(cfg)
    try:
        states = await asyncio.create_task(manager.initialize())
        assert states["echo"].tools == ["echo"], states["echo"].error
        assert states["broken"].status == "failed"
        assert await manager.list_tools("echo") == ["echo"]
        assert await manager.call_tool("echo", "echo", {"text": "hello"}) == "hello"
    finally:
        await asyncio.create_task(manager.aclose())
    assert not manager.is_connected("echo")
