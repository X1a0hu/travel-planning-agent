"""Validate Gaode MCP responses before they become evidence or legacy cards."""

import math
import re
from datetime import date, datetime

from .policy import SourceFailure


def _rows(value):
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise SourceFailure("INVALID_RESPONSE")
    if not value:
        raise SourceFailure("EMPTY_RESULT")
    return value


def _city(row, expected):
    """Check every supplied city, including the inner forecast and POI labels."""
    for key in ("city", "cityname"):
        if key not in row:
            continue
        value = row[key]
        if not isinstance(value, str) or not value.strip():
            raise SourceFailure("INVALID_RESPONSE")
        value = value.strip().removesuffix("市")
        if not value or (expected and value != expected):
            raise SourceFailure("INVALID_RESPONSE")
        expected = value
    return expected


def check_places(data, city=None):
    rows = _rows(data.get("pois", data.get("results")))
    city = _city(data, city)
    for row in rows:
        _city(row, city)
        if not isinstance(row.get("name"), str) or not row["name"].strip():
            raise SourceFailure("INVALID_RESPONSE")


def _measure(value):
    if isinstance(value, str):
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value.strip()):
            raise SourceFailure("INVALID_RESPONSE")
    elif type(value) not in (int, float):
        raise SourceFailure("INVALID_RESPONSE")
    try:
        number = float(value)
    except OverflowError:
        raise SourceFailure("INVALID_RESPONSE") from None
    if not math.isfinite(number) or number < 0:
        raise SourceFailure("INVALID_RESPONSE")


def check_driving(data):
    """Validate every alternative before forwarding the original payload to cards."""
    if not isinstance(data, dict) or data.get("status") in ("0", 0):
        raise SourceFailure("INVALID_RESPONSE")
    if "paths" not in data and "route" not in data:
        # Older servers can return a summary instead of route alternatives.
        _measure(data.get("distance_km"))
        if "duration_min" in data:
            _measure(data["duration_min"])
        return
    containers = [data] if "paths" in data else []
    if "route" in data:
        containers.append(data["route"])
    for container in containers:
        if not isinstance(container, dict):
            raise SourceFailure("INVALID_RESPONSE")
        for path in _rows(container.get("paths")):
            _measure(path.get("distance"))
            # Distance-only responses are supported. Never infer missing time.
            if "duration" in path:
                _measure(path["duration"])


def _temperature(value):
    if not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", str(value).strip()):
        raise SourceFailure("INVALID_RESPONSE")
    number = float(value)
    if not -100 <= number <= 70:
        raise SourceFailure("INVALID_RESPONSE")
    return number


def _day(row, live):
    try:
        if live:
            day = datetime.fromisoformat(row["reporttime"]).date().isoformat()
        else:
            day = date.fromisoformat(row["date"]).isoformat()
            if day != row["date"]:
                raise ValueError
    except (ValueError, KeyError, TypeError):
        raise SourceFailure("INVALID_RESPONSE") from None
    return day


def _weather_day(row, city, live, day):
    metrics = {}
    fields = (("temperature", "temperature_c"),) if live else (
        ("daytemp", "temperature_max_c"), ("nighttemp", "temperature_min_c"),
    )
    for key, metric in fields:
        if key in row:
            metrics[metric] = _temperature(row[key])
        elif key + "_float" in row:
            metrics[metric] = _temperature(row[key + "_float"])
    if len(metrics) == 2 and metrics["temperature_min_c"] > metrics["temperature_max_c"]:
        raise SourceFailure("INVALID_RESPONSE")
    descriptions = ("dayweather", "nightweather", "weather")
    if not metrics and not any(isinstance(row.get(k), str) and row[k].strip() for k in descriptions):
        raise SourceFailure("INVALID_RESPONSE")
    # Retain only this day's legacy row. Never put an instantaneous observation
    # in the daily high/low fields used for cross-provider comparisons.
    key = "lives" if live else "forecasts"
    return {"city": city, "valid_date": day, key: [row], **metrics}


def weather_days(data, city=None):
    """Map an actual supplier date to its own observation or validation failure."""
    live = "lives" in data and "forecasts" not in data and "casts" not in data
    groups = _rows(data["lives"] if live else data.get("forecasts", data.get("casts")))
    root_city = _city(data, None)
    if root_city and city and root_city != city:
        raise SourceFailure("INVALID_RESPONSE")
    days = {}
    for group in groups:
        rows = _rows(group["casts"]) if "casts" in group else [group]
        group_city = _city(group, root_city) if "casts" in group else root_city
        for row in rows:
            actual = _city(row, group_city)
            if not actual or (city and actual != city):
                raise SourceFailure("INVALID_RESPONSE")
            day = _day(row, live)
            try:
                daily = _weather_day(row, actual, live, day)
                if day in days and days[day] != daily:
                    raise SourceFailure("INVALID_RESPONSE")
                days[day] = daily
            except SourceFailure as failure:
                # Avoid selecting one of two inconsistent forecasts from the
                # same source, without losing the other days in this response.
                days[day] = failure
    return dict(sorted(days.items()))
