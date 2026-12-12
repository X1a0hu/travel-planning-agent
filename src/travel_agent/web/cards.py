"""从实时 MCP 工具原始返回中提取结构化 UI 卡片数据（车次、天气、黄历、酒店、景点）。"""

from __future__ import annotations

import json
import re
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
    except json.JSONDecodeError:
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


def parse_weather_card(raw_content: str) -> Optional[dict[str, Any]]:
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
    paths = data.get("paths") or (data.get("route") or {}).get("paths")
    if isinstance(paths, list) and paths and isinstance(paths[0], dict):
        p = paths[0]
        dist_m = float(p.get("distance") or 0)
        dur_s = float(p.get("duration") or 0)
        tolls = str(p.get("tolls", "") or "")
        return {
            "distance_km": round(dist_m / 1000, 1) if dist_m else None,
            "duration_min": round(dur_s / 60) if dur_s else None,
            "tolls": tolls,
        }
    return None


def parse_train_card(raw_content: str) -> Optional[dict[str, Any]]:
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


def merge_tool_card(cards: dict[str, Any], tool_name: str, raw_content: str) -> dict[str, Any]:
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
            if not any(w.get("city") == parsed["city"] for w in existing):
                existing.append(parsed)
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
