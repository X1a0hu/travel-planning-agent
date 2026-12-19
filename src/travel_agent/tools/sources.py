"""Per-execution source calls and JSON projections for C-02.

Create one SourceRun(tools) per planning execution, shared across research
steps. query() yields a list of SourceResult dictionaries. query_collection()
returns the same call as a SourceCollection dictionary for graph.research.source_payload.
Use open_meteo_weather(city, target_date) and wikidata_destination(city).

Pass one graph.SourceSession as source_session to stream_travel_graph. On done,
keep session.run.retry_context() (when session.run exists) only on the server
with the committed thread, run and result version. Pass
lookup=context.bind(current_tools) to graph.retry_source. The same immutable
snapshot can serve the other unchanged failures in the new result version.
Discard the context on eviction/reset. The runtime owns version checks and
commit. Neither tool handles nor private arguments belong in graph state/SSE.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from hashlib import blake2b
from secrets import token_bytes
from uuid import uuid4

from travel_agent.contracts import SourceCollection, SourceResult

from .airports import CITY_TO_AIRPORT_CODE, resolve_airport_code
from .gaode import check_driving, check_places, weather_days
from .policy import MAX_SECONDS, SourceFailure, bounded, classify, remaining
from .upstreams import DESTINATION, WEATHER
from .travel_tools import normalize_city_name, normalize_travel_date, tool_result_ok

_TOOLS = {
    WEATHER: ("open_meteo", "weather"),
    DESTINATION: ("wikidata", "destination"),
    "rag_search": ("local", "knowledge"),
    "gaode_weather": ("gaode", "weather"),
    "gaode_hotel_search": ("gaode", "accommodation"),
    "gaode_poi_search": ("gaode", "destination"),
    "gaode_geo": ("gaode", "destination"),
    "gaode_driving": ("gaode", "transport"),
    "train_query": ("12306", "transport"),
    "flight_query": ("flight", "transport"),
    "lucky_day": ("bazi", "calendar"),
    "web_search": ("biying", "search"),
}


def aggregate_sources(items):
    return SourceCollection(items=list(items)).model_dump(mode="json")


# Private queries can be short enough to guess from an unkeyed digest. Keep the
# key in this process, just like the in-memory replay and retry contexts.
_TARGET_KEY = token_bytes(32)
_TOPICS = ("景点", "门票", "美食", "交通", "住宿", "酒店", "民宿", "天气", "攻略", "开放时间")


def _label(category, value):
    """Expose only a public topic and a stable, opaque discriminator."""
    text = value.strip() if isinstance(value, str) else ""
    digest = blake2b(text.encode("utf-8", "replace"), key=_TARGET_KEY, digest_size=8).hexdigest()
    city = next((name for name in CITY_TO_AIRPORT_CODE if text.startswith(name)), "")
    topic = next((word for word in _TOPICS if word in text), "")
    return f"{city}{topic or category}·{digest[:8]}-{digest[8:]}"


def _place(value, *, address=False):
    text = value.strip() if isinstance(value, str) else ""
    if text in CITY_TO_AIRPORT_CODE or text.removesuffix("市") in CITY_TO_AIRPORT_CODE:
        return text
    if (not address and re.fullmatch(r"[\u3400-\u9fffA-Za-z· -]{1,40}", text)
            and any(c.isalpha() for c in text)
            and text.lower() not in {"null", "none", "unknown", "未知", "待定", "未指定"}
            and not re.search(r"bearer|token|secret|password|api[- ]?key|密码|密钥|住址", text, re.I)):
        return text
    return _label("地点" if address else "城市参数", text)


def _target(name, args):
    category = _TOOLS[name][1]
    if category == "transport":
        return {key: _place(args.get(key), address=name == "gaode_driving")
                for key in ("origin", "destination")}
    if category in ("knowledge", "search"):
        return {"topic": _label("攻略检索" if category == "knowledge" else "网页检索", args.get("query"))}
    if category == "calendar":
        return {"date": args["date"]} if args.get("date") else {"topic": _label("日期参数", args.get("invalid_date"))}
    if name == "gaode_geo":
        return {"place": _place(args.get("address"), address=True)}
    if name in ("gaode_poi_search", "gaode_hotel_search"):
        target = {"place": _label("住宿" if category == "accommodation" else "兴趣点", args.get("keywords"))}
        if args.get("city"):
            target["city"] = _place(args["city"])
        return target
    return {"city": _place(args.get("city"))}


def _payload(raw):
    if isinstance(raw, str):
        text = raw.strip()
        try:
            raw = json.loads(text)
        except ValueError:
            if text.startswith(("{", "[")) or "cannot read properties of undefined" in text.lower():
                raise SourceFailure("INVALID_RESPONSE") from None
    if isinstance(raw, dict):
        if raw.get("ok") is False or raw.get("error") or raw.get("status") == "error":
            raise SourceFailure(raw.get("code"), retryable=raw.get("retryable", True))
        if raw.get("status") == "empty":
            raise SourceFailure("EMPTY_RESULT")
    if raw is None or raw == [] or raw == {} or (isinstance(raw, str) and not raw.strip()):
        raise SourceFailure("EMPTY_RESULT")
    if not isinstance(raw, (str, dict, list)):
        raise SourceFailure("INVALID_RESPONSE")
    json.dumps(raw, allow_nan=False)
    return raw


_FLIGHT_ALIASES = {
    alias: field
    for field, aliases in {
        "dep": ("dep", "depcode", "depairport", "depairportcode", "depcity", "depcitycode", "departure",
                "departurecode", "departureairport", "departureairportcode", "departurecity",
                "origin", "origincode", "from", "fromcity"),
        "arr": ("arr", "arrcode", "arrairport", "arrairportcode", "arrcity", "arrcitycode", "arrival",
                "arrivalcode", "arrivalairport", "arrivalairportcode", "arrivalcity",
                "destination", "destinationcode", "to", "tocity"),
        "date": ("date", "depdate", "departdate", "departuredate", "flightdate", "validdate", "traveldate"),
        "number": ("flightno", "flightnumber", "flightnum", "flightcode", "flight", "number", "no", "航班号"),
    }.items()
    for alias in aliases
}
_FLIGHT_NUMBER = re.compile(r"(?:[A-Z][A-Z0-9]|[0-9][A-Z]) ?(?!0+$)[0-9]{1,4}", re.ASCII | re.I)


def _flight_fields(record, expected):
    if (not isinstance(record, dict) or record.get("error") or record.get("ok") is False
            or record.get("success") is False
            or str(record.get("status")).strip().lower() in ("error", "failed", "empty")):
        raise SourceFailure("INVALID_RESPONSE")
    fields = {}
    for key, value in record.items():
        field = _FLIGHT_ALIASES.get(key.replace("_", "").lower())
        if not field:
            continue
        if not isinstance(value, str) or not value.strip():
            raise SourceFailure("INVALID_RESPONSE")
        value = value.strip()
        if field == "number":
            if not _FLIGHT_NUMBER.fullmatch(value):
                raise SourceFailure("INVALID_RESPONSE")
            value = value.upper().replace(" ", "")
        elif field in ("dep", "arr"):
            # The resolver accepts city prefixes. Reject mixed text before resolving.
            if not re.fullmatch(r"[A-Za-z]{3}|[\u3400-\u9fff]+", value):
                raise SourceFailure("INVALID_RESPONSE")
            value = resolve_airport_code(value)
        if not value or value != expected.get(field, value) or value != fields.get(field, value):
            raise SourceFailure("INVALID_RESPONSE")
        fields[field] = value
    return fields


def _check_flights(raw, args):
    flights = raw.get("flights") if isinstance(raw, dict) else None
    if not isinstance(flights, list):
        raise SourceFailure("INVALID_RESPONSE")
    if not flights:
        raise SourceFailure("EMPTY_RESULT")
    expected = {"dep": resolve_airport_code(args["origin"]), "arr": resolve_airport_code(args["destination"]),
                "date": args["date"]}

    # Route and date can be shared, but each row must identify its own flight.
    shared = _flight_fields(raw, expected)
    required = (expected.keys() - shared.keys()) | {"number"}
    constraints = expected | shared
    for flight in flights:
        fields = _flight_fields(flight, constraints)
        if not required <= fields.keys():
            raise SourceFailure("INVALID_RESPONSE")


def _decode(raw, name, args):
    raw = _payload(raw)
    if name == "flight_query":
        _check_flights(raw, args)
        return raw
    if name == "gaode_driving" and not isinstance(raw, str):
        check_driving(raw)
        return raw
    if name in ("gaode_poi_search", "gaode_hotel_search"):
        if isinstance(raw, dict):
            if raw.get("status") in ("0", 0):
                raise SourceFailure("INVALID_RESPONSE")
            check_places(raw, args.get("city"))
            return raw
        # Some older MCP servers return labelled POI summaries as plain text.
        if not isinstance(raw, str) or not re.search(r"(?:景点|酒店|民宿|兴趣点)\s*[:：]\s*\S", raw):
            raise SourceFailure("INVALID_RESPONSE")
    if not tool_result_ok(raw):
        raise SourceFailure("EMPTY_RESULT")
    if isinstance(raw, dict):
        return raw
    return {"items": raw} if isinstance(raw, list) else {"text": raw}


def _project(name, args, raw, *, reference_date=None):
    source, category = _TOOLS[name]
    day = args.get("target_date") or args.get("date")
    item = dict(evidence_id=uuid4().hex, category=category, target=_target(name, args), source=source,
                transport="local" if name == "rag_search" else "mcp",
                kind="reference" if reference_date or name in ("rag_search", DESTINATION) else "live",
                queried_at=datetime.now(timezone.utc).isoformat(), target_date=day,
                valid_date=None, status="ok", data=None, error=None)
    try:
        if name == "rag_search" and isinstance(raw, str) and not raw.lstrip().startswith("{"):
            if not tool_result_ok(raw):
                raise SourceFailure("EMPTY_RESULT")
            data = {"text": str(raw)}
        else:
            data = _decode(raw, name, args)
        if name in (WEATHER, DESTINATION) and data.get("city") != args["city"]:
            raise SourceFailure("INVALID_RESPONSE")
        if name == WEATHER:
            if data.get("valid_date") != day or type(data.get("temperature_max_c")) not in (int, float):
                raise SourceFailure("INVALID_RESPONSE")
        if name == DESTINATION and not re.fullmatch(r"Q[1-9]\d*", str(data.get("entity_id", ""))):
            raise SourceFailure("INVALID_RESPONSE")
        valid = reference_date or data.get("valid_date") or day
        if valid:
            valid = date.fromisoformat(valid).isoformat()
        if day and valid != day and not reference_date:
            raise SourceFailure("INVALID_RESPONSE")
        if reference_date:
            data.update(availability_verified=False, label="参考车次")
        if name in (WEATHER, DESTINATION):
            item.update(url=data.get("url"), attribution=data.get("attribution"))
        item.update(data=data, valid_date=valid)
        return SourceResult.model_validate(item).model_dump(mode="json")
    except Exception as exc:
        failure = classify(exc)
        item.update(status="empty" if failure.code == "EMPTY_RESULT" else "error", error=failure.detail(),
                    valid_date=None, data=None, url=None, attribution=None)
        return SourceResult.model_validate(item).model_dump(mode="json")


def _gaode_weather(args, raw, *, single_slot):
    """Split the city forecast by the supplier's dates, never by itinerary position."""
    name = "gaode_weather"
    try:
        body = _payload(raw)
        if isinstance(body, str) and body.startswith(args["city"]) and "天气" in body:
            # Legacy display text has no comparable observation or applicable date.
            return [dict(_project(name, args, body), kind="reference")]
        if not isinstance(body, dict) or body.get("status") in ("0", 0):
            raise SourceFailure("INVALID_RESPONSE")
        days = weather_days(body, args["city"])
        if single_slot:
            # A failed city-wide call has just one undated slot. A retry may
            # neither add slots nor make the first day's high apply to all days.
            for value in days.values():
                if isinstance(value, SourceFailure):
                    raise value
            summary = {"city": args["city"], "days": list(days.values())}
            return [dict(_project(name, args, summary), kind="reference")]
        return [
            _project(name, dict(args, target_date=day), value.json() if isinstance(value, SourceFailure) else value)
            for day, value in days.items()
        ]
    except (SourceFailure, ValueError, TypeError) as exc:
        return [_project(name, args, classify(exc).json())]


def _invalid_args(tool, arguments):
    """Retain valid location/date components even when a sibling field is invalid."""
    args = {}
    if isinstance(arguments, dict):
        for key in tool.args_schema.model_fields:
            value = arguments.get(key)
            if not isinstance(value, str):
                continue
            value = value.strip()
            if key in ("target_date", "date"):
                try:
                    value = date.fromisoformat(normalize_travel_date(value) if key == "date" else value).isoformat()
                except ValueError:
                    args["invalid_date"] = value
                    continue
            if key == "city" or (key in ("origin", "destination") and tool.name == "train_query"):
                value = normalize_city_name(value)
            args[key] = value
    return args


def _normalize(tool, arguments):
    if not isinstance(arguments, dict) or arguments.keys() - tool.args_schema.model_fields.keys():
        raise SourceFailure("INVALID_ARGUMENT")
    args = tool.args_schema.model_validate(arguments).model_dump()
    for key, value in args.items():
        if isinstance(value, str):
            value = value.strip()
            if not value and not (tool.name == "gaode_poi_search" and key == "city"):
                raise SourceFailure("INVALID_ARGUMENT")
            if key == "city" or (key in ("origin", "destination") and tool.name == "train_query"):
                value = normalize_city_name(value)
                if not value and tool.name != "gaode_poi_search":
                    raise SourceFailure("INVALID_ARGUMENT")
            if key in ("date", "target_date"):
                value = date.fromisoformat(normalize_travel_date(value) if key == "date" else value).isoformat()
            args[key] = value
    return args


@dataclass(frozen=True, slots=True, repr=False)
class _SavedQuery:
    name: str
    arguments: str
    evidence: str

    @classmethod
    def capture(cls, name, args, item):
        # Narrow the invocation at capture time. The lookup never has the
        # option to repeat the other half of a combined transport request.
        if name == "train_query":
            if item["source"] == "gaode":
                name = "gaode_driving"
                args = {key: args[key] for key in ("origin", "destination")}
            else:
                args = dict(args, include_driving=False)
        return cls(name, json.dumps(args), json.dumps(item))


@dataclass(frozen=True, slots=True)
class SourceRetryContext:
    """Private, in-memory snapshot. No source sessions, tasks or mutable results."""

    _queries: tuple[tuple[str, _SavedQuery], ...] = field(repr=False)

    def bind(self, tools):
        """Bind the runtime's active tools to the graph's lookup(saved_item, *, deadline)."""
        queries = dict(self._queries)
        run = SourceRun(tools)

        async def lookup(saved_item, *, deadline):
            item = SourceResult.model_validate(saved_item).model_dump(mode="json")
            saved = queries.get(item["evidence_id"])
            if not saved or json.loads(saved.evidence) != item:
                raise ValueError("SOURCE_NOT_RETRYABLE")
            if not math.isfinite(deadline) or deadline <= asyncio.get_running_loop().time():
                raise TimeoutError
            args = json.loads(saved.arguments)
            tool = run.tools.get(saved.name)
            if tool is None:
                candidate = _project(saved.name, args, SourceFailure("NOT_CONFIGURED").json())
            elif "date" in args and normalize_travel_date(args["date"]) != args["date"]:
                # The legacy date normalizer may roll an old year forward.
                candidate = _project(saved.name, args, SourceFailure("DATE_OUT_OF_RANGE").json())
            else:
                results = await run._execute(tool, args, deadline, single_slot=True)
                candidate, = results
            remaining()
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError
            for key in ("category", "source", "transport", "target", "target_date"):
                if candidate[key] != item[key]:
                    raise SourceFailure("INVALID_RESPONSE")
            return dict(candidate, evidence_id=item["evidence_id"])

        return lookup


class SourceRun:
    """Run-local deduplication. A retry is an isolated query with no implicit commit."""

    def __init__(self, tools):
        if isinstance(tools, Mapping):
            tools = tools.values()
        self.tools = {tool.name: tool for tool in tools}
        self._calls = {}
        self._items = {}
        self._retry = {}

    @property
    def sources(self):
        return aggregate_sources(self._items.values())

    def retry_context(self) -> SourceRetryContext:
        return SourceRetryContext(tuple(self._retry.items()))

    async def lookup(self, saved_item, *, deadline):
        """Use directly while the original tools are still leased."""
        return await self.retry_context().bind(self.tools)(saved_item, deadline=deadline)

    async def query_collection(self, name, arguments, *, timeout=MAX_SECONDS):
        """One call as a C-02 collection, including empty and failed evidence."""
        return aggregate_sources(await self.query(name, arguments, timeout=timeout))

    async def query(self, name, arguments, *, timeout=MAX_SECONDS):
        remaining()
        deadline = asyncio.get_running_loop().time() + min(timeout, MAX_SECONDS)
        if name not in _TOOLS or name not in self.tools:
            raise SourceFailure("INVALID_ARGUMENT")
        tool = self.tools[name]
        try:
            args = _normalize(tool, arguments)
        except (ValueError, TypeError, SourceFailure):
            item = _project(name, _invalid_args(tool, arguments), SourceFailure("INVALID_ARGUMENT").json())
            self._items[item["evidence_id"]] = item
            return [deepcopy(item)]
        # Keep the raw StructuredTool's combined interface intact. At the
        # evidence boundary each upstream has its own slot and cache entry.
        # A deadline on one branch must not discard the other's result.
        calls = [(name, args)]
        if name == "train_query" and args.get("include_driving") and "gaode_driving" in self.tools:
            calls = [
                (name, dict(args, include_driving=False)),
                ("gaode_driving", {key: args[key] for key in ("origin", "destination")}),
            ]
        tasks = []
        for tool_name, params in calls:
            key = (tool_name, json.dumps(params, sort_keys=True))
            if key not in self._calls:
                self._calls[key] = asyncio.create_task(self._execute(self.tools[tool_name], params, deadline))
            tasks.append(self._calls[key])
        groups = await asyncio.gather(*tasks)
        remaining()
        results = []
        for (tool_name, params), group in zip(calls, groups, strict=True):
            for item in group:
                eid = item["evidence_id"]
                self._items[eid] = item
                if item["error"] and item["error"]["retryable"]:
                    self._retry[eid] = _SavedQuery.capture(tool_name, params, item)
                results.append(item)
        return deepcopy(results)

    async def _execute(self, tool, args, deadline, *, single_slot=False):
        name = tool.name
        try:
            raw = await bounded(lambda: tool.ainvoke(args), deadline - asyncio.get_running_loop().time())
        except Exception as exc:
            raw = classify(exc).json()
        if name == "gaode_weather":
            return _gaode_weather(args, raw, single_slot=single_slot)
        if name != "train_query":
            return [_project(name, args, raw)]
        try:
            combo = json.loads(raw)
        except (TypeError, ValueError):
            combo = {}
        if not isinstance(combo, dict) or not ("train" in combo or "reference_train" in combo):
            return [_project(name, args, raw)]
        train = _project(name, args, combo.get("reference_train", combo.get("train")),
                         reference_date=combo.get("reference_date"))
        if train["data"] and combo.get("reference_date"):
            for key in ("presale_status", "expected_sale_date", "presale_notice"):
                train["data"][key] = combo.get(key)
        results = [train]
        if "driving" in combo:
            route_args = {key: args[key] for key in ("origin", "destination")}
            results.append(_project("gaode_driving", route_args, combo["driving"]))
        return results

    async def collect_required(self, trip_request, *, query_mode="full", days=(), timeout=MAX_SECONDS):
        """Call before synthesis, even with one research step. Pass dated itinerary days when known."""
        if query_mode != "full":
            return self.sources
        if hasattr(trip_request, "model_dump"):
            trip_request = trip_request.model_dump(mode="json")
        cities = trip_request.get("destinations") or []
        cities = [cities] if isinstance(cities, str) else cities
        calls = [(DESTINATION, {"city": city}) for city in cities]
        if days:
            for day in days:
                if hasattr(day, "model_dump"):
                    day = day.model_dump(mode="json")
                if not day.get("date"):
                    continue
                entries = [*day.get("activities", []), *day.get("transport", []), day.get("accommodation")]
                places = [day.get("city"), *(entry.get("city") for entry in entries if entry)]
                calls.extend((WEATHER, dict(city=city, target_date=str(day["date"]))) for city in places if city)
        elif trip_request.get("travel_date"):
            raw_date = trip_request["travel_date"]
            try:
                start = date.fromisoformat(raw_date)
            except ValueError:
                start = date.fromisoformat(normalize_travel_date(raw_date))
            # Query the known date for each destination. Attach evidence only
            # to a matching itinerary city and date once the route is known.
            count = max(1, trip_request.get("travel_days", 0)) if len(cities) == 1 else 1
            for offset in range(min(count, 16)):
                calls.extend((WEATHER, dict(city=city, target_date=(start + timedelta(days=offset)).isoformat()))
                             for city in cities)
        await asyncio.gather(*(self.query(name, args, timeout=timeout) for name, args in calls if name in self.tools))
        return self.sources

    async def retry_source(self, evidence_id, *, timeout=MAX_SECONDS):
        """Only use a saved target. Returns one candidate slot, leaving the previous version intact."""
        if evidence_id not in self._retry:
            raise ValueError("SOURCE_NOT_RETRYABLE")
        deadline = asyncio.get_running_loop().time() + min(timeout, MAX_SECONDS)
        return await self.lookup(self._items[evidence_id], deadline=deadline)
