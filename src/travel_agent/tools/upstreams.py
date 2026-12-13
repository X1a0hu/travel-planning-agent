"""Optional read-only stdio bridge. No network on import, startup or tools/list.

Configure a server named "Travel Public Sources" with the project's Python and
args ["-m", "travel_agent.tools.public_mcp"]. After checking terms, opt in via
stdio env OPEN_METEO_ENABLED=1 and/or WIKIDATA_USER_AGENT=App/version (contact).
Use the free Open-Meteo endpoint only for permitted non-commercial usage. Check
current quotas and attribution before enabling. The caller owns all retries.
https://open-meteo.com/en/terms
https://open-meteo.com/en/docs/geocoding-api
https://www.wikidata.org/wiki/Wikidata:Data_access
https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy
"""

from __future__ import annotations

import json
import math
import os
import re
from datetime import date, datetime, timedelta, timezone

import httpx2

from travel_agent.tools.policy import SourceFailure, bounded, classify, remaining, retry_seconds

SERVER = "Travel Public Sources"
WEATHER = "open_meteo_weather"
DESTINATION = "wikidata_destination"
GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
WIKI_URL = "https://www.wikidata.org/w/api.php"


def city_name(city: str) -> str:
    name = city.strip()
    if name.endswith("市") and len(name) > 2:
        name = name[:-1]
    if not re.fullmatch(r"[\u3400-\u9fffA-Za-z· -]{2,40}", name):
        raise SourceFailure("INVALID_ARGUMENT")
    return name


async def _get(client, url, params):
    response = await client.get(url, params=params, timeout=min(15, remaining()))
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise SourceFailure("INVALID_RESPONSE")
    if body.get("error"):
        code = body["error"].get("code") if isinstance(body["error"], dict) else None
        if code in ("maxlag", "ratelimited"):
            delay = retry_seconds(response.headers.get("Retry-After"))
            raise SourceFailure("RATE_LIMITED", retry_after=5 if delay is None else delay)
        raise SourceFailure("INVALID_ARGUMENT")
    return body


def _number(value, minimum, maximum):
    if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum:
        raise SourceFailure("INVALID_RESPONSE")
    return value


async def weather(client, city, target_date, *, today=None):
    city = city_name(city)
    today = today or datetime.now(timezone(timedelta(hours=8))).date()
    try:
        target = date.fromisoformat(target_date)
    except ValueError:
        raise SourceFailure("INVALID_ARGUMENT") from None
    if not 0 <= (target - today).days < 16:
        raise SourceFailure("DATE_OUT_OF_RANGE")
    geo = await _get(client, GEO_URL, dict(name=city, count=10, language="zh", countryCode="CN"))
    if "results" not in geo and "generationtime_ms" not in geo:
        raise SourceFailure("INVALID_RESPONSE")
    matches = [place for place in geo.get("results", [])
               if place.get("country_code") == "CN" and place.get("feature_code", "").startswith("PPL")
               and place.get("name") in (city, city + "市")]
    if len(matches) != 1:
        raise SourceFailure("INVALID_ARGUMENT" if matches else "EMPTY_RESULT")
    place = matches[0]
    forecast = await _get(client, FORECAST_URL, {
        "latitude": _number(place["latitude"], -90, 90),
        "longitude": _number(place["longitude"], -180, 180),
        "timezone": "Asia/Shanghai", "daily": "temperature_2m_max,temperature_2m_min",
        "start_date": target_date, "end_date": target_date,
    })
    daily = forecast["daily"]
    if daily["time"] != [target_date]:
        raise SourceFailure("INVALID_RESPONSE")
    result = {}
    for metric in ("max", "min"):
        field = f"temperature_2m_{metric}"
        if forecast["daily_units"][field] != "°C" or len(daily[field]) != 1:
            raise SourceFailure("INVALID_RESPONSE")
        result[f"temperature_{metric}_c"] = _number(daily[field][0], -100, 70)
    if result["temperature_min_c"] > result["temperature_max_c"]:
        raise SourceFailure("INVALID_RESPONSE")
    return dict(**result, city=city, valid_date=target_date, location_id=str(place["id"]),
                attribution="Weather data by Open-Meteo.com (CC BY 4.0), location by GeoNames",
                url="https://open-meteo.com/")


async def destination(client, city):
    city = city_name(city)
    body = await _get(client, WIKI_URL, dict(action="wbsearchentities", search=city,
                      language="zh", uselang="zh", type="item", limit=10, format="json", maxlag=5))
    if body.get("success") != 1 or not isinstance(body.get("search"), list):
        raise SourceFailure("INVALID_RESPONSE")
    matches = [row for row in body["search"] if row.get("label") in (city, city + "市")
               and re.search(r"城市|地级市|省会|直辖市|首府|首都|副省级市", row.get("description", ""))]
    if len(matches) != 1:
        raise SourceFailure("INVALID_ARGUMENT" if matches else "EMPTY_RESULT")
    item = matches[0]
    if not re.fullmatch(r"Q[1-9]\d*", item["id"]):
        raise SourceFailure("INVALID_RESPONSE")
    return dict(city=city, entity_id=item["id"], label=item["label"], description=item["description"],
                attribution="Wikidata (CC0)", url="https://www.wikidata.org/wiki/" + item["id"])


async def _call(operation, *args):
    async def invoke():
        if operation is weather:
            if os.getenv("OPEN_METEO_ENABLED") != "1":
                raise SourceFailure("DISABLED")
            agent = "TravelPlanningAgent/0.2"
        else:
            agent = os.getenv("WIKIDATA_USER_AGENT", "").strip()
            if not agent or not ("@" in agent or "https://" in agent) or not agent.isascii():
                raise SourceFailure("NOT_CONFIGURED")
        async with httpx2.AsyncClient(headers={"User-Agent": agent}) as client:
            return await operation(client, *args)

    try:
        return json.dumps(await bounded(invoke), ensure_ascii=False, allow_nan=False)
    except Exception as exc:
        return classify(exc).json()
