"""从实时 MCP 工具原始返回中提取结构化 UI 卡片数据（车次、天气、黄历、酒店、景点）。"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Optional

_TRAIN_LINE_RE = re.compile(
    r"^(?P<code>[A-Z]\d+)\s+(?P<from_station>.+?)(?:\(telecode:[^)]+\))?\s*->\s*"
    r"(?P<to_station>.+?)(?:\(telecode:[^)]+\))?\s+"
    r"(?P<depart>\d{1,2}:\d{2})\s*->\s*(?P<arrive>\d{1,2}:\d{2})"
    r"(?:\s+历时[：:]\s*(?P<duration>\S+))?"
)
_SEAT_LINE_RE = re.compile(r"^-\s*(?P<seat>[^:：]+)[：:]\s*(?P<status>\S+)(?:\s+(?P<price>[\d.]+元?))?")


def _try_json(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or text[0] not in "{[":
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def parse_almanac_card(raw_content: str) -> Optional[dict[str, Any]]:
    """解析 bazi Server getChineseCalendar 返回的农历与宜忌。"""
    data = _try_json(raw_content)
    if not isinstance(data, dict) or data.get("ok") is False:
        return None
    if not any(k in data for k in ("公历", "农历", "宜", "忌")):
        return None

    def _split_items(val: Any) -> list[str]:
        if isinstance(val, list):
            return [str(x).strip() for x in val if str(x).strip()]
        if isinstance(val, str):
            return [x.strip() for x in re.split(r"[,，、\s]+", val) if x.strip()]
        return []

    return {
        "solar": str(data.get("公历", "")),
        "lunar": str(data.get("农历", "")),
        "ganzhi": str(data.get("干支", "")),
        "solar_term": str(data.get("节气", "")),
        "zodiac": str(data.get("生肖", "")),
        "suitable": _split_items(data.get("宜"))[:8],
        "avoid": _split_items(data.get("忌"))[:8],
        "clash": str(data.get("冲煞", "")),
    }


def parse_weather_card(raw_content: str | dict) -> Optional[dict[str, Any]]:
    """解析高德 maps_weather 返回的城市天气预报。"""
    data = _try_json(raw_content)
    if not isinstance(data, dict) or data.get("ok") is False:
        return None

    city = str(data.get("city", "") or "")
    forecasts = data.get("forecasts")
    if isinstance(forecasts, list) and forecasts:
        # 兼容高德原生结构 [{"city":..., "casts":[...]}] 或直接列表 [{"date":..., "dayweather":...}]
        first = forecasts[0]
        if isinstance(first, dict) and isinstance(first.get("casts"), list):
            city = city or str(first.get("city", ""))
            casts = first["casts"]
        else:
            casts = forecasts
        days = []
        for item in casts[:5]:
            if not isinstance(item, dict):
                continue
            days.append(
                {
                    "date": str(item.get("date", "")),
                    "week": str(item.get("week", "")),
                    "dayweather": str(item.get("dayweather", item.get("weather", ""))),
                    "nightweather": str(item.get("nightweather", "")),
                    "daytemp": str(item.get("daytemp", item.get("temperature", ""))),
                    "nighttemp": str(item.get("nighttemp", "")),
                    "wind": str(item.get("daywind", "")),
                    "power": str(item.get("daypower", "")),
                }
            )
        if days:
            return {"city": city or "目的地", "days": days}

    lives = data.get("lives")
    if isinstance(lives, list) and lives and isinstance(lives[0], dict):
        live = lives[0]
        return {
            "city": str(live.get("city", city or "目的地")),
            "days": [
                {
                    "date": str(live.get("reporttime", "实时")),
                    "week": "",
                    "dayweather": str(live.get("weather", "")),
                    "nightweather": "",
                    "daytemp": str(live.get("temperature", "")),
                    "nighttemp": "",
                    "wind": str(live.get("winddirection", "")),
                    "power": str(live.get("windpower", "")),
                }
            ],
        }
    return None


def parse_12306_tickets_text(raw_text: str, limit: int = 8) -> list[dict[str, Any]]:
    """从 12306-mcp 文本表格提取结构化车次与票价列表。"""
    if not raw_text or not isinstance(raw_text, str):
        return []
    nested = _try_json(raw_text)
    if isinstance(nested, dict) and nested.get("ok") is False:
        return []

    trains: list[dict[str, Any]] = []
    current: Optional[dict[str, Any]] = None
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_train = _TRAIN_LINE_RE.match(line)
        if m_train:
            if current is not None:
                trains.append(current)
                if len(trains) >= limit:
                    return trains
            current = {
                "code": m_train.group("code"),
                "from_station": m_train.group("from_station").strip(),
                "to_station": m_train.group("to_station").strip(),
                "depart": m_train.group("depart"),
                "arrive": m_train.group("arrive"),
                "duration": (m_train.group("duration") or "").strip(),
                "seats": [],
            }
            continue
        if current is not None:
            m_seat = _SEAT_LINE_RE.match(line)
            if m_seat:
                current["seats"].append(
                    {
                        "seat": m_seat.group("seat").strip(),
                        "status": m_seat.group("status").strip(),
                        "price": (m_seat.group("price") or "").strip(),
                    }
                )
    if current is not None and len(trains) < limit:
        trains.append(current)
    return trains


def parse_driving_summary(raw_driving: Any) -> Optional[dict[str, Any]]:
    data = _try_json(raw_driving)
    if not isinstance(data, dict) or data.get("ok") is False:
        return None
    route = data.get("route")
    paths = data.get("paths") or (route.get("paths") if isinstance(route, dict) else None)
    if "paths" not in data and "route" not in data and "distance_km" in data:
        path = data
        values = (path["distance_km"], path.get("duration_min", 0))
        distance_unit, duration_unit = 1, 1
    elif isinstance(paths, list) and paths and isinstance(paths[0], dict):
        path = paths[0]
        values = (path.get("distance", 0), path.get("duration", 0))
        distance_unit, duration_unit = 1000, 60
    else:
        return None
    # 自驾是组合卡片的可选项，解析失败不能丢掉同一条消息中的车次。
    if any(isinstance(value, bool) for value in values):
        return None
    try:
        distance, duration = map(float, values)
    except (TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(v) and v >= 0 for v in (distance, duration)) or not (distance or duration):
        return None
    return {
        "distance_km": round(distance / distance_unit, 1) if distance else None,
        "duration_min": round(duration / duration_unit) if duration else None,
        "tolls": str(path.get("tolls") or ""),
    }


def parse_train_card(raw_content: str | dict) -> Optional[dict[str, Any]]:
    """解析 train_query 返回的实时车次、预售参考车次与自驾信息。"""
    data = _try_json(raw_content)
    if not isinstance(data, dict):
        return None
    is_presale = bool(data.get("presale_notice"))
    train_source = data.get("reference_train") if is_presale else data.get("train")
    trains = parse_12306_tickets_text(str(train_source or ""))
    driving = parse_driving_summary(data.get("driving"))

    if not trains and not driving and not is_presale:
        return None

    return {
        "route": str(data.get("route", "")),
        "date": str(data.get("date", "")),
        "is_reference": is_presale,
        "presale_notice": str(data.get("presale_notice", "") or ""),
        "reference_date": str(data.get("reference_date", "") or ""),
        "trains": trains,
        "driving": driving,
    }


@dataclass(frozen=True)
class TransportLink:
    """原组合查询和卡片的对应关系。两项均失败时，首次成功后才有卡片。"""
    rail_id: str
    driving_id: str | None
    index: int | None


def _route(item):
    target = item["target"]
    return f'{target["origin"]} -> {target["destination"]}'


def link_transport(links: list[TransportLink], raw, items, index: int | None):
    """自驾证据不带日期，须在原工具消息中确认哪些铁路查询包含自驾。"""
    data = _try_json(raw)
    if not isinstance(data, dict):
        return
    matches = [item for item in items if item["category"] == "transport" and _route(item) == data.get("route")]
    rail = next((item for item in matches if item["source"] == "12306"
                 and item["target_date"] == data.get("date")), None)
    if rail is None:
        return
    driving_id = None
    if "driving" in data:
        driving_id = next((item["evidence_id"] for item in matches if item["source"] == "gaode"
                           and item["target"] == rail["target"] and item["target_date"] is None), None)
    links.append(TransportLink(rail["evidence_id"], driving_id, index))


def _refresh_transport(cards, items, fresh, links: list[TransportLink]):
    eid = fresh["evidence_id"]
    if not links:
        # 注入流可直接提供旧卡片，未经过 merge_card。无日期的自驾只关联唯一匹配的卡片。
        transport = cards.get("transport")
        if not isinstance(transport, list):
            return
        matches = [(i, card) for i, card in enumerate(transport)
                   if isinstance(card, dict) and card.get("route") == _route(fresh)
                   and (not fresh["target_date"] or fresh["target_date"] == card.get("date"))]
        if len(matches) != 1:
            return
        index, card = matches[0]
        links = []
        link_transport(links, card, items, index)
    by_id = {item["evidence_id"]: item for item in items}
    for pos, link in enumerate(links):
        if eid not in (link.rail_id, link.driving_id):
            continue
        rail = by_id[link.rail_id]
        drive = by_id.get(link.driving_id)
        raw = {"route": _route(rail), "date": rail["target_date"], "driving": drive and drive["data"]}
        data = rail["data"] or {}
        if not isinstance(data, dict):
            data = {"text": data}
        if rail["kind"] == "reference":
            raw.update(reference_train=data.get("text", data.get("reference_train")),
                       reference_date=rail["valid_date"] or "",
                       presale_notice=data.get("presale_notice") or "参考车次，不代表目标日余票。")
        else:
            raw["train"] = data.get("text", data.get("train"))
        parsed = parse_train_card(raw)
        if not parsed:
            continue
        transport = cards.setdefault("transport", [])
        if link.index is None:
            links[pos] = TransportLink(link.rail_id, link.driving_id, len(transport))
            transport.append(parsed)
        elif eid == link.driving_id:
            transport[link.index]["driving"] = parsed["driving"]
        else:
            parsed.pop("driving")
            transport[link.index].update(parsed)


def refresh_retry_card(cards, items, fresh, links):
    """仅投影本次成功的来源，保留其他工具的卡片和排列顺序。"""
    key = fresh["source"], fresh["category"]
    if key in {("12306", "transport"), ("gaode", "transport")}:
        _refresh_transport(cards, items, fresh, links)
        return
    data = fresh["data"]
    if not isinstance(data, dict):
        return
    if key == ("gaode", "weather"):
        # 原来整座城市查询超时，单槽重查会把逐日预报放在 days 中。
        days = data.get("days", [data])
        if isinstance(days, list):
            for day in days:
                if isinstance(day, dict):
                    merge_tool_card(cards, "gaode_weather", day)
    elif key == ("gaode", "accommodation"):
        merge_tool_card(cards, "gaode_hotel_search", data)
    elif key == ("gaode", "destination") and ("pois" in data or "results" in data):
        merge_tool_card(cards, "gaode_poi_search", data)
    elif key == ("bazi", "calendar") and "almanac" not in cards:
        merge_tool_card(cards, "lucky_day", data)


def parse_poi_list(raw_content: str, limit: int = 8) -> list[dict[str, str]]:
    """解析高德 maps_text_search 返回的酒店或景点列表。"""
    data = _try_json(raw_content)
    if not isinstance(data, dict) or data.get("ok") is False:
        return []
    pois = data.get("pois") or data.get("results")
    if not isinstance(pois, list):
        return []
    items: list[dict[str, str]] = []
    for p in pois[:limit]:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name", "")).strip()
        if not name:
            continue
        items.append(
            {
                "name": name,
                "address": str(p.get("address", "") or ""),
                "type": str(p.get("type", p.get("typecode", "")) or ""),
                "city": str(p.get("cityname", p.get("city", "")) or ""),
            }
        )
    return items


def merge_tool_card(cards: dict[str, Any], tool_name: str, raw_content: str | dict) -> dict[str, Any]:
    """根据工具名称将单条原始结果合入结构化卡片集合，返回本条增量变化。"""
    delta: dict[str, Any] = {}
    if tool_name == "lucky_day":
        parsed = parse_almanac_card(raw_content)
        if parsed:
            cards["almanac"] = parsed
            delta["almanac"] = parsed
    elif tool_name == "gaode_weather":
        parsed = parse_weather_card(raw_content)
        if parsed:
            existing = cards.setdefault("weather", [])
            current = next((w for w in existing if w["city"] == parsed["city"]), None)
            if current is None:
                existing.append(parsed)
                delta["weather"] = existing
            else:
                # 同城逐日证据和多日工具消息可能重叠，原有日期只展示一次。
                days = {day["date"]: day for day in current["days"]}
                for day in parsed["days"]:
                    days.setdefault(day["date"], day)
                if len(days) > len(current["days"]):
                    current["days"] = [days[key] for key in sorted(days)[:5]]
                    delta["weather"] = existing
    elif tool_name == "train_query":
        parsed = parse_train_card(raw_content)
        if parsed:
            existing = cards.setdefault("transport", [])
            existing.append(parsed)
            delta["transport"] = existing
    elif tool_name == "gaode_hotel_search":
        items = parse_poi_list(raw_content, limit=6)
        if items:
            existing = cards.setdefault("hotels", [])
            seen = {h["name"] for h in existing}
            for item in items:
                if item["name"] not in seen:
                    seen.add(item["name"])
                    existing.append(item)
            delta["hotels"] = existing
    elif tool_name == "gaode_poi_search":
        items = parse_poi_list(raw_content, limit=8)
        if items:
            existing = cards.setdefault("pois", [])
            seen = {h["name"] for h in existing}
            for item in items:
                if item["name"] not in seen:
                    seen.add(item["name"])
                    existing.append(item)
            delta["pois"] = existing
    return delta
