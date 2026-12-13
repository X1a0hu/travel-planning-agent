"""完整规划的模型输出、行程校验和兼容文本投影。"""

from decimal import Decimal

from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI
from pydantic import ValidationError

from travel_agent.contracts import Budget, Itinerary, PlanningResult, itinerary_structure_fields
from travel_agent.graph.requirements import as_json, json_object, text


class InvalidPlan(ValueError):
    def __init__(self, *fields, legacy_text=""):
        super().__init__("行程未通过校验，未保存本次方案。")
        self.fields = list(fields)
        self.legacy_text = legacy_text

    @classmethod
    def from_validation(cls, exc: ValidationError, *, sources=None, travel_days=0):
        fields = []
        for error in exc.errors():
            # 结构化生成器可能在返回前就因日序错误抛出异常。此时仅用本轮来源
            # 检查异常携带的原草案，避免把上次方案的证据当成本次有效引用。
            draft = error.get("input")
            if sources is not None and (
                isinstance(draft, Itinerary) or isinstance(draft, dict) and "days" in draft
            ):
                fields.extend(itinerary_structure_fields(draft, sources, travel_days=travel_days))
            # 未声明的键可能来自模型自由文本，不将其写入错误事件。
            loc = error["loc"]
            location = str(loc[-1]) if loc and error["type"] != "extra_forbidden" else "itinerary"
            fields.extend(error.get("ctx", {}).get("fields") or [location])
        return cls(*dict.fromkeys(fields))


async def propose(model, prompt):
    """保留原草案，由 PlanningResult 一并校验需求、行程和本轮来源。"""
    options = {}
    if isinstance(model, ChatOpenAI):
        # The budget breakdown has dynamic keys. OpenAI's strict JSON schema
        # rejects propertyNames. Keep validation in Itinerary and PlanningResult.
        options = {"method": "function_calling", "strict": False}
        prompt += (
            "\n结构化字段约束：未指定日期时每天 date 为 null，不引用限定了其他日期的来源。"
            "evidence_ids 只用本轮城市和日期均匹配的编号，无匹配时填空数组。"
            "budget.breakdown 填规划估算，不是实时报价。依据所选方案估算交通、住宿、餐饮、活动，"
            "在相应项目中说明估算依据，确实无法估算的项保留 null。已知分项合计须与总额一致。"
        )
    messages = [HumanMessage(prompt)]
    try:
        generator = model.with_structured_output(Itinerary, **options)
    except (NotImplementedError, AttributeError, TypeError, ValueError, AssertionError):
        generator = None
    if generator is not None:
        try:
            result = await generator.ainvoke(messages)
        except (NotImplementedError, TypeError):
            pass
        else:
            return result
    schema = as_json(Itinerary.model_json_schema())
    reply = await model.ainvoke([HumanMessage(prompt + "\n仅输出以下结构的 JSON 对象。\n" + schema)])
    raw = text(reply)
    try:
        result = json_object(raw)
    except ValueError as exc:
        # 旧文本只作兼容展示，不作为结构化成功结果。
        raise InvalidPlan("itinerary", legacy_text=raw if raw.startswith("#") else "") from exc
    return result.get("itinerary", result)


def link_sources(plan, sources):
    """把城市和日期相符的来源关联到对应日，失败记录也可用于定位。"""
    for day in plan["days"]:
        entries = [day, *day["activities"], *day["transport"]]
        if day["accommodation"]:
            entries.append(day["accommodation"])
        for record in sources["items"]:
            city = record["target"].get("city")
            if not city or (record["target_date"] and record["target_date"] != day["date"]):
                continue
            if (record["kind"] == "live" and day["date"] and record["valid_date"]
                    and record["valid_date"] != day["date"]):
                continue
            matched = []
            for entry in entries:
                if (entry.get("city") or day["city"]) == city:
                    matched.append(entry)
            if matched:
                ref = record["evidence_id"]
                if ref not in day["evidence_ids"]:
                    day["evidence_ids"].append(ref)
                for entry in matched:
                    if entry.get("kind") == "generated" and record["category"] in ("weather", "destination"):
                        refs = entry.setdefault("evidence_ids", [])
                        if ref not in refs:
                            refs.append(ref)


def _check_budget(budget: Budget):
    costs = budget.breakdown
    if costs and budget.estimated_total is not None:
        if (None in costs.values()
                or sum(Decimal(str(v)) for v in costs.values()) != Decimal(str(budget.estimated_total))):
            raise InvalidPlan("budget.estimated_total", "budget.breakdown")


def validate_result(state, **updates):
    """只在公共模型校验通过后发布。图的工作区、版本和节省明细不属于 PlanningResult。"""
    data = {**state, **updates}
    public = {key: data[key] for key in PlanningResult.model_fields if key in data}
    try:
        result = PlanningResult.model_validate(public)
    except ValidationError as exc:
        raise InvalidPlan.from_validation(exc) from exc
    if result.itinerary:
        _check_budget(result.itinerary.budget)
    return result.model_dump(mode="json")


def compare_budget(previous, adjusted):
    """比较同口径费用。返回净节省和可复核的分项变化，未知费用始终保留未知。"""
    if not previous or previous["day_count"] != adjusted["day_count"]:
        raise InvalidPlan("budget", "day_count")
    try:
        old, new = (Budget.model_validate(p["budget"]) for p in (previous, adjusted))
    except ValidationError as exc:
        raise InvalidPlan("budget") from exc
    for budget in (old, new):
        _check_budget(budget)
    for key in ("currency", "limit", "traveler_count"):
        if getattr(old, key) != getattr(new, key):
            raise InvalidPlan("budget", key)
    if old.traveler_count is None:
        raise InvalidPlan("budget.traveler_count")
    before, after = old.breakdown, new.breakdown
    if not before or before.keys() != after.keys():
        raise InvalidPlan("budget.breakdown")
    changes = []
    savings = Decimal(0)
    for key, amount in before.items():
        replacement = after[key]
        if amount is None or replacement is None:
            if amount != replacement:
                raise InvalidPlan("budget.breakdown")
            continue
        delta = Decimal(str(amount)) - Decimal(str(replacement))
        if delta:
            changes.append({"category": key, "before": amount, "after": replacement, "delta": float(delta)})
            savings += delta
    if old.estimated_total is not None:
        if (new.estimated_total is None
                or Decimal(str(old.estimated_total)) - Decimal(str(new.estimated_total)) != savings):
            raise InvalidPlan("budget.estimated_total")
    if savings <= 0:
        raise InvalidPlan("budget.breakdown")
    return float(savings), changes


def render_plan(plan, sources, savings, changes):
    label = "建议" if plan["day_count_source"] == "suggested" else "共"
    lines = [f'{label} {plan["day_count"]} 天']
    if sources["aggregate_status"] in ("not_queried", "unavailable"):
        lines.append("当前信息无法核实，以下为生成建议。")
    for day in plan["days"]:
        lines.append(f'### Day {day["day_index"]} · {day["city"]} {day["date"] or ""}')
        for label, entries in (("活动", day["activities"]), ("交通", day["transport"]),
                               ("住宿", [day["accommodation"]] if day["accommodation"] else [])):
            for item in entries:
                title = item.get("title") or item.get("name") or item.get("mode") or ""
                lines.append(f'- {label} · {title} {item.get("description", "")}')
    budget = plan["budget"]
    total = budget["estimated_total"]
    lines.append("预算估算待确认" if total is None else f'估算合计 {total} {budget["currency"]}')
    if budget["traveler_count"] is not None:
        lines.append(f'按 {budget["traveler_count"]} 人估算')
    if budget["limit"] is not None:
        lines.append(f'预算上限 {budget["limit"]} {budget["currency"]}')
    for category, value in budget["breakdown"].items():
        lines.append(f'- {category} · {value if value is not None else "待确认"}')
    if savings:
        lines.append(f'可比项目预计净省 {savings} {budget["currency"]}')
        lines.extend(f'- {c["category"]} · {c["before"]} → {c["after"]}' for c in changes)
    if sources["conflicts"]:
        lines.append("来源信息有冲突，相关内容待确认。")
    for item in sources["items"]:
        place = item["target"].get("city", "")
        if item["status"] != "ok":
            lines.append(f'- {place} {item["source"]} · 待确认')
        elif item["kind"] == "reference" and item["category"] == "transport":
            lines.append(f'- 参考车次 · {item["valid_date"]}，不代表目标日余票。')
            if isinstance(item["data"], dict) and item["data"].get("presale_notice"):
                lines.append(item["data"]["presale_notice"])
        else:
            kind = "参考资料" if item["kind"] == "reference" else "实时查询"
            lines.append(f'- {place} {item["source"]} · {kind} · {item["valid_date"] or "日期待定"}')
    return "\n".join(lines)
