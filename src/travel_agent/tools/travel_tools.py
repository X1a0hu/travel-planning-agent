"""基于原生 Function Calling（StructuredTool + Pydantic Schema）的旅行工具集。"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from travel_agent.tools.airports import resolve_airport_code
from travel_agent.tools.gaode import check_driving, check_places, weather_days
from travel_agent.tools.mcp_client import MCPManager
from travel_agent.tools.rag import TravelRAG, SearchText
from travel_agent.tools.policy import SourceFailure, classify, timed_tool
from travel_agent.tools.upstreams import SERVER, DESTINATION, WEATHER, city_name

_COORD_PATTERN = re.compile(r"^\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*$")
_PRESALE_DAYS = 15
_NO_TRAINS = re.compile(r"^(?:未(?:查询到|查到|找到)|暂未(?:查询到|查到|找到)|没有|暂无)[^\n。]{0,40}车次")


def tool_result_ok(content: Any) -> bool:
    """检查工具结果，未开售时至少要有一项可用的交通数据。"""
    if isinstance(content, SearchText):
        return content.hits > 0
    data = content
    if isinstance(content, str):
        try:
            data = json.loads(content)
        except ValueError:
            return bool(content.strip())
    if isinstance(data, dict):
        if data.get("presale_status") == "not_yet_on_sale":
            return any(tool_result_ok(data.get(key)) for key in ("reference_train", "driving"))
        if data.get("ok") is False or data.get("error") or data.get("status") in ("empty", "error"):
            return False
        if data.get("status") in ("0", 0) and any(
            key in data for key in ("pois", "forecasts", "casts", "lives", "geocodes", "paths")
        ):
            return False
        try:
            route = data.get("route")
            if "paths" in data or (isinstance(route, dict) and "paths" in route) or data.keys() == {"route"}:
                check_driving(data)
                return True
            if "pois" in data:
                check_places(data)
                return True
            if any(key in data for key in ("forecasts", "casts", "lives")):
                return any(isinstance(value, dict) for value in weather_days(data).values())
        except SourceFailure:
            return False
        for key in ("geocodes", "return", "data", "results", "items", "hits"):
            if key in data:
                return bool(data[key])
        return bool(data)
    return bool(data)


# ---------- 纯函数参数标准化与解析工具（便于单元测试） ----------


def _railway_today() -> date:
    return datetime.now(timezone(timedelta(hours=8))).date()


def is_beyond_12306_presale(
    travel_date: str | date,
    today: date | None = None,
    presale_days: int = _PRESALE_DAYS,
) -> bool:
    """预售期含北京时间当天，第 15 天仍可查询目标日车次。"""
    if presale_days < 1:
        raise ValueError("预售期至少为一天")
    target = date.fromisoformat(travel_date) if isinstance(travel_date, str) else travel_date
    return (target - (today or _railway_today())).days >= presale_days


def pick_reference_train_date(
    travel_date: str | date,
    today: date | None = None,
    presale_days: int = _PRESALE_DAYS,
) -> str:
    """匹配周末或工作日，周末取最近一天，工作日优先取三天后。"""
    if presale_days < 1:
        raise ValueError("预售期至少为一天")
    start = today or _railway_today()
    target = date.fromisoformat(travel_date) if isinstance(travel_date, str) else travel_date
    weekend = target.weekday() >= 5
    preferred = start + timedelta(days=1 if weekend else 3)
    # 七天内已覆盖所有星期，若预售窗口仅含今天则直接使用今天。
    candidates = [start + timedelta(days=n) for n in range(1, min(presale_days, 8))] or [start]
    same_day_type = [day for day in candidates if (day.weekday() >= 5) == weekend]
    return min(same_day_type or candidates, key=lambda day: abs(day - preferred)).isoformat()


def normalize_travel_date(raw_date: str, *, today: Optional[date] = None) -> str:
    """将日期字符串标准化为 YYYY-MM-DD，并将明显早于今年的年份修正为今年。"""
    cleaned = (raw_date or "").strip()
    if not cleaned:
        return ""
    ref_today = today or _railway_today()

    month_day = re.fullmatch(r"(\d{1,2})\s*(?:月|[-/])\s*(\d{1,2})(?:日|号)?", cleaned)
    if month_day:
        month, day = map(int, month_day.groups())
        for year in range(ref_today.year, min(ref_today.year + 9, 10000)):
            try:
                candidate = date(year, month, day)
            except ValueError:
                continue
            if candidate >= ref_today:
                return candidate.isoformat()
        return cleaned

    try:
        parsed = datetime.strptime(cleaned, "%Y-%m-%d").date()
        if parsed.year < ref_today.year:
            try:
                parsed = parsed.replace(year=ref_today.year)
            except ValueError:
                # 闰年 2 月 29 日落到非闰年时回退至 2 月 28 日
                parsed = parsed.replace(year=ref_today.year, day=28)
        return parsed.isoformat()
    except ValueError:
        return cleaned


def normalize_city_name(raw_city: str) -> str:
    """清洗城市名（去除逗号后多余内容及结尾的“市”字）。"""
    cleaned = (raw_city or "").strip()
    if not cleaned:
        return ""
    for sep in (",", "，", " "):
        if sep in cleaned:
            cleaned = cleaned.split(sep, 1)[0].strip()
    if cleaned.endswith("市") and len(cleaned) > 2:
        cleaned = cleaned[:-1]
    return cleaned


def is_coordinate_pair(value: str) -> bool:
    """判断字符串是否为 '经度,纬度' 坐标格式。"""
    if not _COORD_PATTERN.match(value or ""):
        return False
    lon, lat = map(float, value.split(","))
    return abs(lon) <= 180 and abs(lat) <= 90


def select_primary_station_code(raw_result: Any, city: str) -> Optional[str]:
    """从 12306 站点查询结果中挑选最匹配的主站电报码。"""
    if not raw_result:
        return None
    if isinstance(raw_result, str):
        if '"ok": false' in raw_result.lower():
            return None
        try:
            data = json.loads(raw_result)
        except json.JSONDecodeError:
            return None
    else:
        data = raw_result

    # 兼容按城市字典返回：{"上海": {"station_code": "SHH"}} 或 [{"station_name": ...}]
    if isinstance(data, dict):
        if data.get("ok") is False or data.get("error"):
            return None
        if city in data and isinstance(data[city], dict):
            val = data[city]
            return val.get("station_code") or val.get("code") or val.get("telecode")
        direct = data.get("station_code") or data.get("code") or data.get("telecode")
        if direct:
            return str(direct)
        stations = data.get("stations") or data.get("data") or []
    elif isinstance(data, list):
        stations = data
    else:
        return None

    if not isinstance(stations, list) or not stations:
        return None

    target = normalize_city_name(city)

    def _code_of(item: dict[str, Any]) -> Optional[str]:
        return item.get("station_code") or item.get("code") or item.get("telecode")

    # 1. 完全同名主站（上海 -> 上海）
    for st in stations:
        if isinstance(st, dict) and st.get("station_name") == target and _code_of(st):
            return str(_code_of(st))

    # 2. 包含城市名且非东南西北分站
    for st in stations:
        if not isinstance(st, dict):
            continue
        name = str(st.get("station_name", ""))
        if target in name and not any(d in name for d in ("东", "南", "西", "北")) and _code_of(st):
            return str(_code_of(st))

    # 3. 任意包含城市名的首个站点
    for st in stations:
        if isinstance(st, dict) and target in str(st.get("station_name", "")) and _code_of(st):
            return str(_code_of(st))

    return None


def extract_location_from_geo_result(raw_result: Any) -> Optional[str]:
    """从高德 maps_geo 返回结果中提取 '经度,纬度'。"""
    if not raw_result:
        return None
    if isinstance(raw_result, str):
        try:
            data = json.loads(raw_result)
        except json.JSONDecodeError:
            match = re.search(r"(-?\d+\.\d+\s*,\s*-?\d+\.\d+)", raw_result)
            return match.group(1).replace(" ", "") if match else None
    else:
        data = raw_result

    if isinstance(data, dict):
        for key in ("return", "geocodes", "results"):
            items = data.get(key)
            if isinstance(items, list) and items and isinstance(items[0], dict):
                loc = items[0].get("location")
                if loc:
                    return str(loc).strip()
        if data.get("location"):
            return str(data["location"]).strip()
    return None


# ---------- Pydantic 工具入参定义 ----------


class RagSearchInput(BaseModel):
    query: str = Field(description="检索关键词，例如：'杭州 景点'、'成都 美食'")
    k: int = Field(default=4, ge=1, le=10, description="返回片段条数")


class GaodePoiInput(BaseModel):
    keywords: str = Field(description="搜索关键词，例如：'西湖'、'景点'、'老字号美食'")
    city: str = Field(default="", description="目标城市名，例如：'杭州'")


class GaodeHotelInput(BaseModel):
    city: str = Field(description="目标城市名，例如：'杭州'")
    keywords: str = Field(
        default="酒店",
        description="住宿关键词，结合预算选用：'经济型酒店'、'民宿'、'品牌酒店' 或 '高端酒店'",
    )


class GaodeWeatherInput(BaseModel):
    city: str = Field(description="城市名，例如：'青岛'、'杭州'")


class WeatherInput(GaodeWeatherInput):
    target_date: str = Field(description="预报日期 YYYY-MM-DD")


class GaodeGeoInput(BaseModel):
    address: str = Field(description="城市名或详细地址，例如：'上海市'、'北京天安门'")


class GaodeDrivingInput(BaseModel):
    origin: str = Field(description="起点坐标('经度,纬度')或起点城市/地址名")
    destination: str = Field(description="终点坐标('经度,纬度')或终点城市/地址名")


class TrainQueryInput(BaseModel):
    origin: str = Field(description="出发城市名，例如：'上海'")
    destination: str = Field(description="目的城市名，例如：'杭州'")
    date: str = Field(description="出发日期，格式 YYYY-MM-DD")
    include_driving: bool = Field(
        default=True,
        description="是否同时查询高德自驾路线用于交通方案对比",
    )


class FlightQueryInput(BaseModel):
    origin: str = Field(description="出发城市名或三字码，例如：'上海' 或 'SHA'")
    destination: str = Field(description="目的城市名或三字码，例如：'成都' 或 'CTU'")
    date: str = Field(description="出发日期，格式 YYYY-MM-DD")


class LuckyDayInput(BaseModel):
    date: str = Field(description="出行日期，格式 YYYY-MM-DD")


class WebSearchInput(BaseModel):
    query: str = Field(description="实时联网搜索关键词")


# ---------- 工具装配工厂 ----------


def build_travel_tools(
    mcp_manager: MCPManager,
    rag: TravelRAG,
    *,
    include_web_search: bool = False,
) -> list[StructuredTool]:
    """构建全套异步 StructuredTool，供 LangGraph 原生 Tool Calling 绑定。"""

    async def _geocode_if_needed(place: str) -> Optional[str]:
        if is_coordinate_pair(place):
            return place.replace(" ", "")
        if _COORD_PATTERN.fullmatch(place):
            raise SourceFailure("INVALID_ARGUMENT")
        geo_res = await mcp_manager.call_tool("Gaode Server", "maps_geo", {"address": place})
        if not tool_result_ok(geo_res):
            try:
                error = json.loads(geo_res)
            except (ValueError, TypeError):
                error = None
            if isinstance(error, dict) and error.get("code"):
                raise SourceFailure(error["code"], retryable=error.get("retryable", True))
            raise SourceFailure("EMPTY_RESULT")
        coordinates = extract_location_from_geo_result(geo_res)
        if coordinates and not is_coordinate_pair(coordinates):
            raise SourceFailure("INVALID_RESPONSE")
        return coordinates

    async def rag_search(query: str, k: int = 4) -> str:
        result = await rag.search(query=query, k=k)
        if isinstance(result, SearchText) and not result.hits:
            return SourceFailure("EMPTY_RESULT").json()
        return result

    async def gaode_poi_search(keywords: str, city: str = "") -> str:
        args: dict[str, Any] = {"keywords": keywords.strip()}
        norm_city = normalize_city_name(city)
        if norm_city:
            args["city"] = norm_city
        return await mcp_manager.call_tool("Gaode Server", "maps_text_search", args)

    async def gaode_hotel_search(city: str, keywords: str = "酒店") -> str:
        norm_city = normalize_city_name(city)
        kw = (keywords or "酒店").strip()
        if "酒店" not in kw and "民宿" not in kw and "宾馆" not in kw:
            kw = f"{kw} 酒店"
        return await mcp_manager.call_tool(
            "Gaode Server",
            "maps_text_search",
            {"keywords": f"{norm_city} {kw}".strip(), "city": norm_city},
        )

    async def gaode_weather(city: str) -> str:
        norm_city = normalize_city_name(city)
        return await mcp_manager.call_tool("Gaode Server", "maps_weather", {"city": norm_city})

    async def gaode_geo(address: str) -> str:
        return await mcp_manager.call_tool("Gaode Server", "maps_geo", {"address": address.strip()})

    async def gaode_driving(origin: str, destination: str) -> str:
        origin_coords, dest_coords = await asyncio.gather(
            _geocode_if_needed(origin),
            _geocode_if_needed(destination),
            return_exceptions=True,
        )
        for value in (origin_coords, dest_coords):
            if isinstance(value, BaseException):
                raise value
        if not origin_coords or not dest_coords:
            return json.dumps(
                {
                    "ok": False,
                    "code": "EMPTY_RESULT",
                    "error": "无法解析起点或终点坐标，无法规划自驾路线。",
                },
                ensure_ascii=False,
            )
        raw = await mcp_manager.call_tool(
            "Gaode Server",
            "maps_direction_driving",
            {"origin": origin_coords, "destination": dest_coords},
        )
        # The legacy combined tool can forward this response directly to cards.
        # Preserve MCP errors and older plain-text distance summaries.
        try:
            body = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            if raw.lstrip().startswith(("{", "[")):
                raise SourceFailure("INVALID_RESPONSE") from None
            return raw
        if isinstance(body, dict) and (
            body.get("ok") is False or body.get("error") or body.get("status") in ("empty", "error")
        ):
            return raw
        check_driving(body)
        return raw

    async def _lookup_station_code(city: str) -> Optional[str]:
        res = await mcp_manager.call_tool(
            "12306 Server",
            "get-stations-code-in-city",
            {"city": city},
        )
        return select_primary_station_code(res, city)

    async def train_query(
        origin: str,
        destination: str,
        date: str,
        include_driving: bool = True,
    ) -> str:
        norm_origin = normalize_city_name(origin)
        norm_dest = normalize_city_name(destination)
        today = _railway_today()
        norm_date = normalize_travel_date(date, today=today)
        result: dict[str, Any] = {"route": f"{norm_origin} -> {norm_dest}", "date": norm_date}
        try:
            target = datetime.strptime(norm_date, "%Y-%m-%d").date()
        except ValueError:
            return SourceFailure("INVALID_ARGUMENT").json()
        ticket_date = norm_date
        train_key = "train"
        if is_beyond_12306_presale(target, today):
            ticket_date = pick_reference_train_date(target, today)
            sale_date = (target - timedelta(days=_PRESALE_DAYS - 1)).isoformat()
            result.update(
                presale_status="not_yet_on_sale",
                expected_sale_date=sale_date,
                reference_date=ticket_date,
                presale_notice=(
                    f"{norm_date} 尚未开售，预计 {sale_date} 开售。"
                    f"{ticket_date} 同路线的车次时刻和票价仅供参考，实际以开售当日 12306 为准。"
                ),
            )
            train_key = "reference_train"

        async def _query_train() -> str:
            from_code, to_code = await asyncio.gather(
                _lookup_station_code(norm_origin),
                _lookup_station_code(norm_dest),
            )
            return await mcp_manager.call_tool(
                "12306 Server",
                "get-tickets",
                {
                    "fromStation": from_code or norm_origin,
                    "toStation": to_code or norm_dest,
                    "date": ticket_date,
                },
                timeout=90.0,
            )

        queries = {train_key: _query_train()}
        if include_driving:
            queries["driving"] = gaode_driving(norm_origin, norm_dest)
        responses = await asyncio.gather(*queries.values(), return_exceptions=True)
        for key, response in zip(queries, responses):
            if isinstance(response, asyncio.CancelledError):
                raise response
            text = str(response).strip()
            if key == train_key and (
                "cannot read properties of undefined" in text.lower()
                or text in {"", "null", "[]", "{}"}
                or _NO_TRAINS.match(text)
            ):
                message = f"12306 暂未返回 {ticket_date} 从{norm_origin}到{norm_dest}的车次信息，请稍后在 12306 核实。"
                response = json.dumps({"ok": False, "error": message, "code": "EMPTY_RESULT"}, ensure_ascii=False)
            elif isinstance(response, Exception):
                response = classify(response).json()
            result[key] = response
        result["ok"] = any(tool_result_ok(result[key]) for key in queries)
        return json.dumps(result, ensure_ascii=False)

    async def flight_query(origin: str, destination: str, date: str) -> str:
        dep_code = resolve_airport_code(origin)
        arr_code = resolve_airport_code(destination)
        norm_date = normalize_travel_date(date)
        try:
            datetime.strptime(norm_date, "%Y-%m-%d")
        except ValueError:
            return SourceFailure("INVALID_ARGUMENT").json()

        if not dep_code or not arr_code:
            return json.dumps(
                {
                    "ok": False,
                    "code": "INVALID_ARGUMENT",
                    "error": "无法将出发地或目的地解析为有效 IATA 机场三字码，建议改查火车或自驾。",
                },
                ensure_ascii=False,
            )

        return await mcp_manager.call_tool(
            "flight Server",
            "searchFlightsByDepArr",
            {"dep": dep_code, "arr": arr_code, "date": norm_date},
        )

    async def lucky_day(date: str) -> str:
        norm_date = normalize_travel_date(date)
        try:
            datetime.strptime(norm_date, "%Y-%m-%d")
        except ValueError:
            return SourceFailure("INVALID_ARGUMENT").json()
        return await mcp_manager.call_tool(
            "bazi Server",
            "getChineseCalendar",
            {"solarDatetime": f"{norm_date}T12:00:00+08:00"},
        )

    async def web_search(query: str) -> str:
        return await mcp_manager.call_tool("biying Server", "bing_search", {"query": query.strip()})

    async def open_meteo_weather(city: str, target_date: str) -> str:
        try:
            target = date.fromisoformat(target_date)
        except ValueError:
            raise SourceFailure("INVALID_ARGUMENT") from None
        if not 0 <= (target - _railway_today()).days < 16:
            raise SourceFailure("DATE_OUT_OF_RANGE")
        return await mcp_manager.call_tool(SERVER, WEATHER, {"city": city_name(city), "target_date": target.isoformat()})

    async def wikidata_destination(city: str) -> str:
        return await mcp_manager.call_tool(SERVER, DESTINATION, {"city": city_name(city)})

    tools: list[StructuredTool] = [
        StructuredTool.from_function(
            coroutine=open_meteo_weather, name=WEATHER,
            description="查询明确城市及日期的 Open-Meteo 逐日气温。", args_schema=WeatherInput,
        ),
        StructuredTool.from_function(
            coroutine=wikidata_destination, name=DESTINATION,
            description="按城市核对 Wikidata 目的地资料及出处。", args_schema=GaodeWeatherInput,
        ),
        StructuredTool.from_function(
            coroutine=rag_search,
            name="rag_search",
            description="从本地旅游攻略知识库检索景点、美食、交通和住宿经验。",
            args_schema=RagSearchInput,
        ),
        StructuredTool.from_function(
            coroutine=gaode_poi_search,
            name="gaode_poi_search",
            description="通过高德地图搜索实时景点、美食餐厅或兴趣点(POI)信息。",
            args_schema=GaodePoiInput,
        ),
        StructuredTool.from_function(
            coroutine=gaode_hotel_search,
            name="gaode_hotel_search",
            description="通过高德地图按城市和预算档次搜索酒店或民宿推荐。",
            args_schema=GaodeHotelInput,
        ),
        StructuredTool.from_function(
            coroutine=gaode_weather,
            name="gaode_weather",
            description="通过高德地图查询目标城市实时天气和多日天气预报。",
            args_schema=GaodeWeatherInput,
        ),
        StructuredTool.from_function(
            coroutine=gaode_geo,
            name="gaode_geo",
            description="通过高德地图将地名转换为经纬度坐标。",
            args_schema=GaodeGeoInput,
        ),
        StructuredTool.from_function(
            coroutine=gaode_driving,
            name="gaode_driving",
            description="通过高德地图规划自驾路线（距离、耗时、过路费），支持直接传城市名或经纬度。",
            args_schema=GaodeDrivingInput,
        ),
        StructuredTool.from_function(
            coroutine=train_query,
            name="train_query",
            description="查询 12306 火车/高铁车次与票价，超出预售期时返回近期同路线参考车次，可同时查询自驾路线。",
            args_schema=TrainQueryInput,
        ),
        StructuredTool.from_function(
            coroutine=flight_query,
            name="flight_query",
            description="查询两城市间航班时刻与机型（自动转换中文城市名为机场三字码），适合长途出行。",
            args_schema=FlightQueryInput,
        ),
        StructuredTool.from_function(
            coroutine=lucky_day,
            name="lucky_day",
            description="查询出行日期的农历与黄历宜忌信息。",
            args_schema=LuckyDayInput,
        ),
    ]

    if include_web_search:
        tools.append(
            StructuredTool.from_function(
                coroutine=web_search,
                name="web_search",
                description="通过必应搜索 MCP 联网查询最新旅游资讯或门票动态。",
                args_schema=WebSearchInput,
            )
        )

    for tool in tools:
        tool.coroutine = timed_tool(tool.coroutine)
    return tools
