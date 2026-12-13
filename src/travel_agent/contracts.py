"""规划、来源及事件的公共契约。发布前用 PlanningResult 校验同一版本的完整投影。

跨模块传递用 model_dump(mode="json")，保留未知日期、费用和失败数据的 null。
补丁中省略表示沿用，null 表示清除，只有 is_new_trip=True 表示新行程。

>>> TripPatch(budget=None, is_round_trip=False).model_dump()
{'budget': None, 'is_round_trip': False}
>>> request = TripRequest(origin="上海", destinations="杭州", has_special_needs=True)
>>> plan = Itinerary(day_count=1, day_count_source="suggested",
...                  days=[{"day_index": 1, "city": "杭州"}])
>>> result = PlanningResult(query_mode="full", scenario_type="complex",
...                         trip_request=request, itinerary=plan)
>>> result.trip_request.travel_days, result.itinerary.day_count
(0, 1)
>>> try:
...     plan.validate_for(TripRequest(origin="上海", destinations="杭州", travel_days=3),
...                       SourceCollection())
... except ValueError as exc:
...     print(exc)
INVALID_ITINERARY: day_count, days
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from datetime import date as Date, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    HttpUrl,
    JsonValue,
    StrictBool,
    StringConstraints,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic_core import PydanticCustomError

QueryMode = Literal["simple", "full", "clarify"]
ScenarioType = Literal["simple", "complex", "multi_destination"]
DayCountSource = Literal["user", "suggested"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
PositiveCount = Annotated[int, Field(strict=True, gt=0)]
Count = Annotated[int, Field(strict=True, ge=0)]
Amount = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]
ErrorCode = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]*$")]


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, revalidate_instances="always")


def _date(value: object) -> Date:
    # Pydantic 的宽松日期转换也接受 Unix 时间戳和午夜时间，可能改变当地日历日。
    if type(value) is Date:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return Date.fromisoformat(value)
    raise ValueError("日期必须为 YYYY-MM-DD")


def _city(value: object) -> str:
    if not isinstance(value, str) or not any(c.isalpha() for c in value):
        raise ValueError("城市名不能为空或纯数字")
    if re.search(r"[\x00-\x1f@=<>]", value) or value.strip().lower() in {
        "null", "none", "unknown", "未知", "待定", "未指定"
    }:
        raise ValueError("城市名包含非法字符")
    return value.strip()


def _destinations(value: object) -> object:
    return [value] if isinstance(value, str) else value


def _request_date(value: str) -> str:
    """允许提取阶段的无年份日期，不在 Schema 内读取时钟或推算出行年份。"""
    value = value.strip()
    if not value:
        return ""
    partial = re.fullmatch(r"(\d{1,2})\s*(?:月|[-/])\s*(\d{1,2})(?:日|号)?", value)
    if partial:
        Date(2000, int(partial[1]), int(partial[2]))  # 闰日可由引擎解析到下一闰年
        return value
    return datetime.strptime(value, "%Y-%m-%d").date().isoformat()


LocalDate = Annotated[Date, BeforeValidator(_date)]
RequestDate = Annotated[str, AfterValidator(_request_date)]
City = Annotated[str, BeforeValidator(_city)]
Destinations = Annotated[list[City], BeforeValidator(_destinations)]


class TripRequest(BaseModel):
    """兼容图的需求输入。城市拆分及相对日期解析由引擎在发布前完成。"""

    model_config = ConfigDict(revalidate_instances="always")

    origin: City | Literal[""] = ""
    destinations: Destinations = Field(default_factory=list)
    travel_days: Count = 0
    budget: Amount = 0.0
    travel_date: RequestDate = ""
    preferences: list[str] = Field(default_factory=list)
    is_round_trip: bool = True
    has_special_needs: bool = False
    needs_deep_analysis: bool = False
    is_new_trip: bool = False


class TripPatch(_Contract):
    """显式修改的字段由 model_fields_set 标识，序列化时也仅输出这些字段。"""

    origin: City | Literal[""] | None = None
    destinations: Destinations | None = None
    travel_days: Count | None = None
    budget: Amount | None = None
    travel_date: RequestDate | None = None
    preferences: list[str] | None = None
    is_round_trip: StrictBool | None = None
    has_special_needs: StrictBool | None = None
    needs_deep_analysis: StrictBool | None = None
    is_new_trip: StrictBool = False

    @model_serializer(mode="wrap")
    def _provided_fields(self, handler):
        return {k: v for k, v in handler(self).items() if k in self.model_fields_set}


class MissingFieldCode(StrEnum):
    ORIGIN = "origin"
    DESTINATIONS = "destinations"
    TRAVEL_DAYS = "travel_days"
    TRAVEL_DATE = "travel_date"
    BUDGET = "budget"


_LABELS = {
    MissingFieldCode.ORIGIN: "出发地",
    MissingFieldCode.DESTINATIONS: "目的地",
    MissingFieldCode.TRAVEL_DAYS: "旅行天数",
    MissingFieldCode.TRAVEL_DATE: "出发日期",
    MissingFieldCode.BUDGET: "预算",
}
_CODES = {label: code for code, label in _LABELS.items()}


class PlannerResult(_Contract):
    trip_request: TripRequest
    query_mode: QueryMode
    scenario_type: ScenarioType = "simple"
    missing_field_codes: list[MissingFieldCode] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _missing(self) -> Self:
        if self.trip_request.travel_date:
            _date(self.trip_request.travel_date)
        if "missing_field_codes" not in self.model_fields_set:
            try:
                self.missing_field_codes = [_CODES[name] for name in self.missing_fields]
            except KeyError as exc:
                raise ValueError("未知的缺失字段") from exc
        labels = [_LABELS[code] for code in self.missing_field_codes]
        if "missing_fields" in self.model_fields_set and self.missing_fields != labels:
            raise ValueError("missing_fields 与 missing_field_codes 不一致")
        if bool(labels) != (self.query_mode == "clarify"):
            raise ValueError("仅 clarify 应提供缺失字段")
        self.missing_fields = labels
        return self


class Budget(_Contract):
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] = "CNY"
    limit: Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)] | None = None
    estimated_total: Amount | None = None
    breakdown: dict[Text, Amount | None] = Field(default_factory=dict)
    traveler_count: PositiveCount | None = None


class ItineraryItem(_Contract):
    title: Text
    city: City | None = None
    kind: Literal["generated", "live", "reference"] = "generated"
    evidence_ids: list[Text] = Field(default_factory=list)
    description: str = ""
    estimated_cost: Amount | None = None


class Activity(ItineraryItem):
    time: Text | None = None
    place: Text | None = None


class Transport(ItineraryItem):
    mode: Text | None = None
    origin: Text | None = None
    destination: Text | None = None
    departure_time: Text | None = None
    arrival_time: Text | None = None


class Accommodation(ItineraryItem):
    address: Text | None = None


class ItineraryDay(_Contract):
    day_index: PositiveCount
    city: City
    date: LocalDate | None = None
    activities: list[Activity] = Field(default_factory=list)
    transport: list[Transport] = Field(default_factory=list)
    accommodation: Accommodation | None = None
    evidence_ids: list[Text] = Field(default_factory=list)

    def items(self) -> Iterator[ItineraryItem]:
        yield from self.activities
        yield from self.transport
        if self.accommodation is not None:
            yield self.accommodation


class SourceCategory(StrEnum):
    WEATHER = "weather"
    TRANSPORT = "transport"
    ACCOMMODATION = "accommodation"
    DESTINATION = "destination"
    SEARCH = "search"
    KNOWLEDGE = "knowledge"
    CALENDAR = "calendar"


class SourceStatus(StrEnum):
    OK = "ok"
    EMPTY = "empty"
    ERROR = "error"


class AggregateStatus(StrEnum):
    NOT_QUERIED = "not_queried"
    UNAVAILABLE = "unavailable"
    CONFLICT = "conflict"
    PARTIAL = "partial"
    OK = "ok"


class ContractError(_Contract):
    """message 仅接收适配层提供的脱敏文案，重试资格不代表还有时间重试。"""

    code: ErrorCode
    message: Text
    retryable: StrictBool = False

    @model_validator(mode="after")
    def _retry_policy(self) -> Self:
        if self.retryable and self.code not in {
            "TIMEOUT", "NETWORK_ERROR", "RATE_LIMITED", "UNAVAILABLE"
        }:
            raise ValueError("此错误不允许重试")
        return self


# 只允许定位所需的公共字段。topic 是脱敏主题，不能传原始消息、请求参数或连接信息。
TargetKey = Literal[
    "city", "city_id", "adcode", "province", "region", "country", "country_code",
    "place", "place_id", "origin", "origin_id", "destination", "destination_id",
    "topic", "date",
]
SourceTarget = dict[TargetKey, Text]


class SourceEvidence(_Contract):
    """一个查询目标的公开出处。失败记录保留同样的定位信息。"""

    evidence_id: Text
    category: SourceCategory
    target: SourceTarget
    source: Text
    transport: Literal["mcp", "http", "local"]
    kind: Literal["live", "reference"]
    queried_at: AwareDatetime
    target_date: LocalDate | None
    valid_date: LocalDate | None
    url: HttpUrl | None = None
    attribution: Text | None = None

    @field_validator("queried_at", mode="before")
    @classmethod
    def _timestamp(cls, value):
        if isinstance(value, datetime) or (isinstance(value, str) and "T" in value):
            return value
        raise ValueError("queried_at 必须为带时区的时间")

    @model_validator(mode="after")
    def _location(self) -> Self:
        target = self.target
        if any(
            re.search(r"[\x00-\x1f@=?&#]|://|\bBearer\s|\d{11,}", v, re.I)
            for v in target.values()
        ):
            raise ValueError("target 只能包含脱敏的规范目标")
        if self.url and (
            self.url.username
            or self.url.password
            or re.search(
                r"(?:^|&)(?:api_?key|token|access_token|password|secret)=",
                self.url.query or "",
                re.I,
            )
        ):
            raise ValueError("公开出处不能包含凭据")
        if "city" in target:
            _city(target["city"])
        if "date" in target and _date(target["date"]) != self.target_date:
            raise ValueError("target.date 与 target_date 不一致")
        if self.category == "transport":
            if not {"origin", "destination"} <= target.keys():
                raise ValueError("交通目标缺少起讫地")
        elif self.category == "weather":
            if "city" not in target:
                raise ValueError("天气目标缺少城市")
        elif self.category in {"accommodation", "destination"}:
            if not {"city", "place", "destination"} & target.keys():
                raise ValueError("目标缺少城市或地点")
        elif not {"city", "place", "destination", "topic", "date"} & target.keys():
            raise ValueError("缺少可定位的查询目标")
        return self


class SourceResult(SourceEvidence):
    status: SourceStatus
    data: JsonValue
    error: ContractError | None

    @model_validator(mode="after")
    def _outcome(self) -> Self:
        if self.status == "ok":
            if self.error is not None or self.data is None or self.data in ([], {}):
                raise ValueError("成功来源必须包含数据且没有错误")
            if isinstance(self.data, str) and not self.data.strip():
                raise ValueError("空文本不是成功结果")
            if self.kind == "live" and self.target_date and self.valid_date:
                if self.target_date != self.valid_date:
                    raise ValueError("非目标日数据只能标记为 reference")
            if self.category == "transport" and isinstance(self.data, dict):
                if self.data.get("availability_verified") and (
                    self.kind != "live" or not self.target_date or self.target_date != self.valid_date
                ):
                    raise ValueError("只有目标日实况可以证明余票")
                if self.kind == "live" and (
                    self.data.get("reference_train")
                    or self.data.get("presale_status") == "not_yet_on_sale"
                ):
                    raise ValueError("参考车次不能标记为 live")
        elif self.data is not None or self.error is None:
            raise ValueError("失败来源必须保留错误且 data 为 null")
        elif (self.status == "empty") != (self.error.code == "EMPTY_RESULT"):
            raise ValueError("empty 与 EMPTY_RESULT 必须一致")
        return self


class ConflictValue(_Contract):
    evidence_id: Text
    value: int | float | str | bool


class Conflict(_Contract):
    category: SourceCategory
    target: SourceTarget
    valid_date: LocalDate
    field: Text
    values: list[ConflictValue] = Field(min_length=2)
    verified_value: None = None

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if len({v.evidence_id for v in self.values}) != len(self.values):
            raise ValueError("冲突证据不能重复")
        if len({v.value for v in self.values}) < 2:
            raise ValueError("冲突至少需要两个不同的值")
        return self


def _conflicts(items: list[SourceResult]) -> list[Conflict]:
    """只比较已规范的指标。单位可编码在字段名中，其他指标用 data.units 声明。

    例如 temperature_max_c 或 {"wind_speed": 8, "units": {"wind_speed": "m/s"}}。
    不推断自由文本、供应商标识或未知适用日的数据是否冲突。
    """
    groups = {}
    for item in items:
        if item.status != "ok" or item.valid_date is None or not isinstance(item.data, dict):
            continue
        target = tuple(sorted(item.target.items()))
        units = item.data.get("units", {})
        for field, value in item.data.items():
            if field == "unit" or not isinstance(value, (int, float, str, bool)):
                continue
            unit = units.get(field) if isinstance(units, dict) else None
            if unit is None and re.search(r"_(c|f|mm|m|km|kmh|mps|pct|hpa|minutes|cny)$", field):
                unit = item.data.get("unit", field.rsplit("_", 1)[1])
            if not isinstance(unit, str) or not unit:
                continue
            key = (item.category, target, item.target_date, item.valid_date, field, unit)
            groups.setdefault(key, []).append(ConflictValue(evidence_id=item.evidence_id, value=value))

    return [
        Conflict(
            category=category, target=dict(target), valid_date=valid_date, field=field, values=values
        )
        for (category, target, _, valid_date, field, _unit), values in groups.items()
        if len({v.value for v in values}) > 1
    ]


class SourceCollection(_Contract):
    """由当前版本的 items 派生汇总。重查后以新 items 重新构造，避免沿用旧汇总。

    >>> weather = dict(category="weather", target={"city": "杭州"}, transport="mcp",
    ...                kind="live", queried_at="2026-12-12T10:00:00+08:00",
    ...                target_date="2026-12-13")
    >>> def forecast(key, value):
    ...     return SourceResult(**weather, evidence_id=key, source=key, status="ok",
    ...                         valid_date="2026-12-13",
    ...                         data={"temperature_max_c": value, "temperature_min_c": 6},
    ...                         error=None)
    >>> str(SourceCollection(items=[forecast("e1", 12)]).aggregate_status)
    'ok'
    >>> timeout = SourceResult(**weather, evidence_id="e2", source="weather", status="error",
    ...                        valid_date=None, data=None,
    ...                        error={"code": "TIMEOUT", "message": "超时", "retryable": True})
    >>> sources = SourceCollection(items=[forecast("e1", 12), forecast("e4", 18), timeout])
    >>> str(sources.aggregate_status), sources.failed_ids, sources.conflicts[0].verified_value
    ('conflict', ['e2'], None)
    >>> sorted(sources.disputed_ids("temperature_max_c")), sources.disputed_ids("temperature_min_c")
    (['e1', 'e4'], set())
    >>> SourceCollection.model_validate_json(sources.model_dump_json()) == sources
    True
    >>> str(SourceCollection(items=[timeout]).aggregate_status)
    'unavailable'
    >>> other = SourceResult.model_validate({**forecast("e4", 18).model_dump(),
    ...                                      "target": {"city": "南京"}})
    >>> str(SourceCollection(items=[forecast("e1", 12), other, timeout]).aggregate_status)
    'partial'

    交通证据有效时，天气冲突不影响交通。若票价有冲突，正常天气不能证明票价。

    >>> rail = dict(weather, category="transport", target={"origin": "上海", "destination": "杭州"},
    ...             valid_date="2026-12-13", status="ok", error=None)
    >>> def fare(key, value):
    ...     return SourceResult(**rail, evidence_id=key, source=key, data={"price_cny": value})
    >>> trip = TripRequest(origin="上海", destinations="杭州", travel_days=1, travel_date="2026-12-13")
    >>> leg = Transport(title="列车", origin="上海", destination="杭州", kind="live",
    ...                 evidence_ids=["t1", "e1"])
    >>> plan = Itinerary(day_count=1, day_count_source="user", days=[
    ...     {"day_index": 1, "city": "杭州", "date": trip.travel_date, "transport": [leg]}])
    >>> plan.validate_for(trip, SourceCollection(items=[fare("t1", 50), *sources.items])).day_count
    1
    >>> try:
    ...     plan.validate_for(trip, SourceCollection(items=[
    ...         fare("t1", 50), fare("t2", 60), forecast("e1", 12)]))
    ... except ValueError as exc:
    ...     print(exc)
    INVALID_ITINERARY: kind, evidence_ids
    """

    items: list[SourceResult] = Field(default_factory=list)
    aggregate_status: AggregateStatus = AggregateStatus.NOT_QUERIED
    failed_ids: list[Text] = Field(default_factory=list)
    conflicts: list[Conflict] = Field(default_factory=list)

    def disputed_ids(self, field: str | None = None) -> set[str]:
        """按指标定位冲突。行程项仅声明证据编号，校验整项时须排除含冲突的证据。"""
        return {
            value.evidence_id
            for conflict in self.conflicts if field is None or conflict.field == field
            for value in conflict.values
        }

    @model_validator(mode="after")
    def _aggregate(self) -> Self:
        if len({item.evidence_id for item in self.items}) != len(self.items):
            raise ValueError("同一结果版本中 evidence_id 必须唯一")
        failed = [item.evidence_id for item in self.items if item.status != "ok"]
        conflicts = _conflicts(self.items)
        if not self.items:
            status = AggregateStatus.NOT_QUERIED
        elif len(failed) == len(self.items):
            status = AggregateStatus.UNAVAILABLE
        elif conflicts:
            status = AggregateStatus.CONFLICT
        elif failed:
            status = AggregateStatus.PARTIAL
        else:
            status = AggregateStatus.OK
        for name, value in (
            ("aggregate_status", status), ("failed_ids", failed), ("conflicts", conflicts)
        ):
            if name in self.model_fields_set and getattr(self, name) != value:
                raise ValueError(f"{name} 与当前版本来源不一致")
            setattr(self, name, value)
        return self


def _invalid(*fields: str) -> PydanticCustomError:
    return PydanticCustomError(
        "INVALID_ITINERARY", "INVALID_ITINERARY: {names}",
        {"fields": list(fields), "names": ", ".join(fields)},
    )


def _member(record: object, key: str):
    # 嵌套校验失败时可能同时有原始字典和已构造的模型。只读取公开字段。
    if isinstance(record, Mapping):
        return record.get(key)
    if isinstance(record, BaseModel):
        return getattr(record, key, None)
    return None


def _entries(record: object, key: str) -> list | tuple:
    values = _member(record, key)
    return values if isinstance(values, (list, tuple)) else ()


def _day_fields(days: list | tuple, count: object, travel_days: int = 0) -> list[str]:
    fields = []
    if not days or type(count) is not int or count != len(days) or (travel_days and travel_days != count):
        fields.extend(("day_count", "days"))
    for i, day in enumerate(days, 1):
        index = _member(day, "day_index")
        if type(index) is not int or index != i:
            fields.extend(("days", "day_index"))
            break
    return list(dict.fromkeys(fields))


def itinerary_structure_fields(
    itinerary: Itinerary | Mapping, sources: SourceCollection | Mapping, *, travel_days: int = 0
) -> list[str]:
    """补全未能构造 Itinerary 的草案诊断。只读本版来源，不能代替完整结果校验。

    引擎在结构化输出阶段遇到 ValidationError 时也可传入原草案和本次来源。
    """
    days = _entries(itinerary, "days")
    fields = _day_fields(days, _member(itinerary, "day_count"), travel_days)
    known = {
        key.strip() for source in _entries(sources, "items")
        if isinstance(key := _member(source, "evidence_id"), str) and key.strip()
    }
    for day in days:
        records = (
            day, *_entries(day, "activities"), *_entries(day, "transport"),
            _member(day, "accommodation"),
        )
        for record in records:
            if any(
                not isinstance(key, str) or key.strip() not in known
                for key in _entries(record, "evidence_ids")
            ):
                return [*fields, "evidence_ids"]
    return fields


class Itinerary(_Contract):
    """日序和日期先在行程内部校验，发布时再与需求、来源核对。

    >>> request = TripRequest(origin="上海", destinations="杭州", travel_days=2,
    ...                       travel_date="2028-02-28")
    >>> days = [{"day_index": i, "city": "杭州", "date": d}
    ...         for i, d in enumerate(["2028-02-28", "2028-02-29"], 1)]
    >>> plan = Itinerary(day_count=2, day_count_source="user", days=days)
    >>> plan.validate_for(request, SourceCollection()).day_count
    2
    >>> days[1]["activities"] = [{"title": "西湖", "evidence_ids": ["absent"]}]
    >>> try:
    ...     invalid = Itinerary(day_count=2, day_count_source="user", days=days)
    ...     invalid.validate_for(request, SourceCollection())
    ... except ValueError as exc:
    ...     print(exc)
    INVALID_ITINERARY: evidence_ids
    """

    day_count: PositiveCount
    day_count_source: DayCountSource
    days: list[ItineraryDay] = Field(min_length=1)
    budget: Budget = Field(default_factory=Budget)

    @model_validator(mode="after")
    def _sequence(self) -> Self:
        fields = _day_fields(self.days, self.day_count)
        if fields:
            raise _invalid(*fields)
        first = self.days[0].date
        for index, day in enumerate(self.days, 1):
            if (day.date is None) != (first is None):
                raise _invalid("days", "date")
            if first and day.date and (day.date - first).days != index - 1:
                raise _invalid("days", "date")
        return self

    def validate_for(self, request: TripRequest, sources: SourceCollection) -> Self:
        """校验请求和同版证据，不修改请求或上次结果。"""
        expected = "user" if request.travel_days else "suggested"
        if _day_fields(self.days, self.day_count, request.travel_days):
            raise _invalid(*itinerary_structure_fields(self, sources, travel_days=request.travel_days))
        if self.day_count_source != expected:
            raise _invalid("day_count_source")
        if self.days[0].date != (_date(request.travel_date) if request.travel_date else None):
            raise _invalid("travel_date", "days", "date")
        if self.budget.limit != (request.budget or None):
            raise _invalid("budget", "limit")

        evidence = {item.evidence_id: item for item in sources.items}
        disputed = sources.disputed_ids()
        stops = set()
        for day in self.days:
            cities = {day.city}
            cities.update(item.city for item in day.items() if item.city)
            stops.update(cities)
            for leg in day.transport:
                if leg.origin:
                    stops.add(leg.origin)
                if leg.destination:
                    stops.add(leg.destination)
            _resolve(day.evidence_ids, evidence, cities, day.date)
            for item in day.items():
                refs = _resolve(item.evidence_ids, evidence, {item.city or day.city}, day.date)
                # 失败项可以定位到建议或同行的其他证据，但自身不能支撑实况或参考资料。
                if item.kind != "generated" and not any(
                    _supports(item, ref, day, disputed) for ref in refs
                ):
                    raise _invalid("kind", "evidence_ids")
        # 允许中转、同日多城及返程，不能遗漏已经规范化的目的地。
        if not stops.issuperset(request.destinations):
            raise _invalid("destinations", "city")
        return self


def _resolve(
    ids: list[str], evidence: dict[str, SourceResult], cities: set[str], day: Date | None
) -> list[SourceResult]:
    refs = []
    for key in ids:
        ref = evidence.get(key)
        if ref is None:
            raise _invalid("evidence_ids")
        if "city" in ref.target and ref.target["city"] not in cities:
            raise _invalid("city", "evidence_ids")
        # 参考车次按查询目标日定位，不能把参考日期作为用户出行日。
        if ref.target_date is not None and ref.target_date != day:
            raise _invalid("date", "evidence_ids")
        if ref.kind == "live" and day and ref.valid_date and ref.valid_date != day:
            raise _invalid("date", "evidence_ids")
        refs.append(ref)
    return refs


def _supports(
    item: ItineraryItem, ref: SourceResult, day: ItineraryDay, disputed: set[str]
) -> bool:
    """_resolve 已逐条核对城市和查询日期。其余事实条件也必须由同一条引用满足。"""
    if ref.status != "ok" or ref.kind != item.kind or ref.evidence_id in disputed:
        return False
    if ref.kind == "live" and ref.valid_date != day.date:
        return False
    city = item.city or day.city
    target = ref.target
    if isinstance(item, Transport):
        if ref.category != "transport":
            return False
        if item.origin and target["origin"] != item.origin:
            return False
        if item.destination and target["destination"] != item.destination:
            return False
        # 未声明完整起讫地时，不能让任意两座城市间的车次证明本地交通。
        return bool(item.origin and item.destination) or city in (target["origin"], target["destination"])
    if isinstance(item, Accommodation):
        if ref.category != "accommodation":
            return False
        place = item.address
    elif isinstance(item, Activity):
        if ref.category not in {"destination", "search", "knowledge"}:
            return False
        place = item.place
        if place and "place" in target and target["place"] != place:
            return False
    else:
        return False
    if "destination" in target:
        return target["destination"] == city
    if "city" in target:
        return target["city"] == city
    return "place" in target and target["place"] in (place, item.title)


class PlanningResult(PlannerResult):
    """完整结果的结构校验入口。兼容文本及卡片不参与推导行程。

    >>> draft = {"day_count": 3, "day_count_source": "user", "days": [
    ...     {"day_index": 1, "city": "杭州", "evidence_ids": ["absent"]},
    ...     {"day_index": 3, "city": "杭州"}]}
    >>> try:
    ...     PlanningResult(query_mode="full", itinerary=draft, sources={"items": []},
    ...                    trip_request={"origin": "上海", "destinations": "杭州", "travel_days": 3})
    ... except ValidationError as exc:
    ...     issue = exc.errors()[0]
    ...     print(issue["type"], issue["ctx"]["fields"])
    INVALID_ITINERARY ['day_count', 'days', 'day_index', 'evidence_ids']
    """

    itinerary: Itinerary | None = None
    sources: SourceCollection = Field(default_factory=SourceCollection)
    final_answer: str = ""
    research_steps: Count = 0
    r1_strategy: dict[str, JsonValue] | None = None
    r1_warning: str | None = None
    tool_trace: list[dict[str, JsonValue]] = Field(default_factory=list)
    cards: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.query_mode == "full":
            if self.itinerary is None:
                raise _invalid("itinerary")
            if not self.trip_request.origin or not self.trip_request.destinations:
                raise _invalid("origin", "destinations")
            self.itinerary.validate_for(self.trip_request, self.sources)
        elif self.itinerary is not None:
            raise _invalid("query_mode", "itinerary")
        if self.query_mode == "clarify" and self.sources.items:
            raise ValueError("clarify 不应包含查询结果")
        return self

    @model_validator(mode="wrap")
    @classmethod
    def _draft_errors(cls, value, handler) -> Self:
        try:
            return handler(value)
        except ValidationError as exc:
            # 子模型日序错误会阻止 _consistent 执行。只在失败路径检查原草案的同版引用。
            draft = _member(value, "itinerary")
            if not isinstance(_member(draft, "days"), (list, tuple)):
                raise
            requested = _member(_member(value, "trip_request"), "travel_days")
            fields = itinerary_structure_fields(
                draft, _member(value, "sources") or {}, travel_days=requested or 0
            )
            if "days" in fields:
                raise _invalid(*fields) from exc
            raise


class RetrySource(_Contract):
    """客户端仅指定原证据槽位，查询目标由服务端保存。"""

    base_run_id: Text
    base_result_version: Text
    evidence_id: Text


class _EventData(_Contract):
    thread_id: Text
    run_id: Text
    seq: PositiveCount


class StageData(_EventData):
    stage: Text
    label: str = ""


class PlannerData(_EventData, PlannerResult):
    pass


class StrategyData(_EventData):
    r1_strategy: dict[str, JsonValue] | None
    r1_warning: str | None


class ToolStartData(_EventData):
    step: Count
    tools: list[dict[str, JsonValue]]


class ToolResultData(_EventData):
    traces: list[dict[str, JsonValue]]


class CardsData(_EventData):
    cards: dict[str, JsonValue]


class DoneData(_EventData, PlanningResult):
    result_version: Text | None
    base_result_version: Text | None = None
    updated_evidence_id: Text | None = None

    @model_validator(mode="after")
    def _version(self) -> Self:
        if self.query_mode == "full" and self.result_version is None:
            raise ValueError("完整行程必须有结果版本")
        if (self.base_result_version is None) != (self.updated_evidence_id is None):
            raise ValueError("重查结果必须同时提供原版本和更新的证据编号")
        if self.updated_evidence_id is not None:
            if not self.result_version or self.result_version == self.base_result_version:
                raise ValueError("重查成功必须提供新版本")
            if not any(
                item.evidence_id == self.updated_evidence_id and item.status == "ok"
                for item in self.sources.items
            ):
                raise ValueError("重查成功的证据不在当前版本中")
        return self


class ErrorData(_EventData):
    code: ErrorCode
    error: Text
    evidence_id: Text | None = None
    retryable: StrictBool = False
    fields: list[Text] = Field(default_factory=list)


class RunEvent(_Contract):
    """单帧事件，SSE id 取 data.seq。心跳、登记、顺序和唯一终态由服务层负责。

    >>> identity = {"thread_id": "t1", "run_id": "r1", "seq": 1}
    >>> RunEvent(event="stage", data={**identity, "stage": "planner"}).data.seq
    1
    >>> frame = RunEvent(event="done", data={**identity, "seq": 2, "query_mode": "clarify",
    ...                  "trip_request": {"destinations": "杭州", "travel_days": 3},
    ...                  "missing_field_codes": ["origin"], "result_version": None})
    >>> frame.data.missing_fields, frame.model_dump(mode="json")["data"]["sources"]
    (['出发地'], {'items': [], 'aggregate_status': 'not_queried', 'failed_ids': [], 'conflicts': []})
    >>> RunEvent(event="error", data={**identity, "run_id": "r2", "code": "THREAD_RESET",
    ...                               "error": "会话已重置"}).data.code
    'THREAD_RESET'
    """

    event: Literal[
        "stage", "planner", "strategy", "tool_start", "tool_result", "cards", "done", "error"
    ]
    data: (
        StageData | PlannerData | StrategyData | ToolStartData | ToolResultData | CardsData
        | DoneData | ErrorData
    )

    @model_validator(mode="after")
    def _event_payload(self) -> Self:
        payload = {
            "stage": StageData,
            "planner": PlannerData,
            "strategy": StrategyData,
            "tool_start": ToolStartData,
            "tool_result": ToolResultData,
            "cards": CardsData,
            "done": DoneData,
            "error": ErrorData,
        }
        if not isinstance(self.data, payload[self.event]):
            raise ValueError("事件名与 data 结构不匹配")
        return self
