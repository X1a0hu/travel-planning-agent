import { escapeHtml as esc } from "./markdown.js";
import { categories } from "./session.js";

const kinds = { generated: "生成建议", live: "实时查询", reference: "参考资料" };
const aggregates = {
  unavailable: "当前信息无法核实", conflict: "来源存在分歧，请核对",
  partial: "部分信息待确认", ok: "已收到查询结果", not_queried: "尚未查询外部资料",
};
const metrics = {
  temperature_max_c: ["最高", "°C"], temperature_min_c: ["最低", "°C"],
  precipitation_mm: ["降水", "mm"], duration_minutes: ["用时", "分钟"], distance_km: ["距离", "km"],
};
const join = parts => parts.filter(v => v != null && v !== "").map(esc).join(" · ");
const money = (amount, currency = "CNY") => amount == null ? "待估算" :
  esc(currency) + " " + esc(amount.toLocaleString("zh-CN", { maximumFractionDigits: 2 }));

export function publicLink(url) {
  try {
    const u = new URL(url);
    if (["https:", "http:"].includes(u.protocol) && !u.username && !u.password &&
        ![...u.searchParams.keys()].some(key => /^(api_?key|token|access_token|password|secret)$/i.test(key))) {
      return `<a href="${esc(u.href)}" target="_blank" rel="noopener noreferrer">查看出处</a>`;
    }
  } catch { /* Invalid URLs stay unlinked. */ }
  return "";
}

function metric(key, value, declaredUnit) {
  const [label, unit] = Object.hasOwn(metrics, key) ? metrics[key] :
    [key, typeof declaredUnit === "string" ? " " + declaredUnit : ""];
  return esc(label) + " " + esc(value) + esc(unit);
}

function location(target) {
  const { origin, destination, city, place, topic, province, country, region } = target;
  return join([country, province, region, city, place, topic,
    origin ? [origin, destination].join(" → ") : destination,
    target.city_id || target.adcode || target.place_id]);
}

function referenceTrain(item) {
  return item.category === "transport" && (item.kind === "reference" ||
    item.data?.availability_verified === false ||
    (item.valid_date && item.target_date && item.valid_date !== item.target_date));
}

function disputedFields(item, sources) {
  return new Set(sources.conflicts
    .filter(c => c.values.some(v => v.evidence_id === item.evidence_id))
    .map(c => c.field));
}

function summary(item, disputed) {
  const label = categories[item.category];
  let info = item.status === "ok" ? label : label + "待确认";
  if (referenceTrain(item)) info += " · 参考车次（目标日余票未核实）";
  if (disputed.size) {
    const fields = [...disputed].map(key => Object.hasOwn(metrics, key) ? metrics[key][0] : key);
    info += " · 来源冲突：" + fields.join("、") + "待确认";
  }
  const data = item.data || {};
  const facts = item.status !== "ok" ? [] : Object.keys(metrics)
    .filter(key => data[key] != null && !disputed.has(key))
    .map(key => metric(key, data[key]));
  return `${location(item.target)} ${esc(item.target_date)} · ${esc(info)} · ${esc(kinds[item.kind])}
    ${facts.join(" · ")}`;
}

export function aggregate(sources) {
  return `<strong data-source-status="${esc(sources.aggregate_status)}">${esc(aggregates[sources.aggregate_status])}</strong>`;
}

export function reference(id, sources) {
  const item = sources.items.find(i => i.evidence_id === id);
  if (!item) return "缺少来源，待确认";
  return `<button type="button" class="drawer-action-btn source-link" data-source="${esc(id)}"
    data-source-kind="${esc(item.kind)}" data-source-status="${esc(item.status)}"
    aria-controls="detailPane" aria-expanded="false">${summary(item, disputedFields(item, sources))}</button>`;
}

function references(ids, sources) {
  return [...new Set(ids)].map(id =>
    `<div class="evidence-ref" data-ref="${esc(id)}">${reference(id, sources)}</div>`
  ).join("");
}

function facts(item, disputed) {
  if (item.status !== "ok") return join([item.error?.message, item.error?.code]);
  const data = item.data || {};
  if (referenceTrain(item)) {
    // Never copy arbitrary seat inventory or unstructured ticket text into the reference view.
    const train = [data.train_number, data.reference_train].find(v =>
      typeof v === "string" && /^[A-Za-z]?\d{1,6}$/.test(v));
    return join([train, data.presale_notice, data.expected_sale_date && "预计开售 " + data.expected_sale_date]);
  }
  const details = typeof data === "object" ? Object.entries(data)
    .filter(([k]) => !disputed.has(k) && !Object.hasOwn(metrics, k) &&
      !["url", "attribution", "valid_date", "city", "units"].includes(k))
    .map(([key, v]) => {
      if (typeof v === "object") return JSON.stringify(v);
      if (["text", "description", "label", "entity_id"].includes(key)) return v;
      const unit = data.units?.[key];
      return key + " " + v + (typeof unit === "string" ? " " + unit : "");
    }) : [data];
  return join(details);
}

export function sourceCard(thread, item) {
  const { sources } = thread.result;
  const disputed = disputedFields(item, sources);
  const id = esc(item.evidence_id);
  const url = item.url || item.data?.url;
  const attribution = item.attribution || item.data?.attribution;
  const retry = thread.canRetry(item) ? `<button type="button" class="nav-btn" data-retry="${id}">
    重查${esc(categories[item.category])}</button>` : "";
  return `<article class="info-card source-card" tabindex="-1" data-anchor="source-${id}"
      data-evidence-id="${id}" data-source-status="${esc(item.status)}" data-source-kind="${esc(item.kind)}">
    <strong>${summary(item, disputed)}</strong>
    <div>${join([item.source, item.transport, attribution])} ${publicLink(url)}</div>
    <div>查询时间 ${esc(item.queried_at)}</div>
    <div>适用日期 ${esc(item.valid_date || "未知")}</div>
    <div>${facts(item, disputed)}</div>${retry}</article>`;
}

export function conflicts(sources) {
  return sources.conflicts.map(c => {
    const values = c.values.map(v => {
      const peer = sources.items.find(i => i.evidence_id === v.evidence_id);
      return `<li>${esc(peer?.source)} · ${metric(c.field, v.value, peer?.data?.units?.[c.field])}</li>`;
    });
    return `<section class="info-card" data-source-status="conflict">
      <strong>${location(c.target)} ${esc(c.valid_date)} · ${esc(categories[c.category])}待确认</strong>
      <ul>${values.join("")}</ul></section>`;
  }).join("");
}

function budgetCard(budget) {
  if (!budget) return "";
  const count = budget.traveler_count ?? budget.travelers;
  return `<section class="info-card" data-anchor="budget"><h3 class="day-title">费用估算</h3>
    <div>预计总额 <strong>${money(budget.estimated_total, budget.currency)}</strong></div>
    <div>预算上限 ${budget.limit > 0 ? money(budget.limit, budget.currency) : "未指定"}</div>
    ${count ? `<div>人数 ${esc(count)}</div>` : ""}
    ${Object.entries(budget.breakdown || budget.items || {}).map(([name, value]) =>
      `<div class="kv-row" data-expense="${esc(name)}">${esc(name)} <span>${money(value, budget.currency)}</span></div>`).join("")}
    </section>`;
}

export function details(thread) {
  const { sources, itinerary } = thread.result || {};
  return budgetCard(itinerary?.budget) + (sources?.items?.length ? `
    <section><h3 class="day-title">资料来源</h3>
      <div data-aggregate>${aggregate(sources)}</div>
      <div data-conflicts>${conflicts(sources)}</div>
      <div class="timeline-days">${sources.items.map(item => sourceCard(thread, item)).join("")}</div>
    </section>` : "<p>暂无来源记录</p>");
}

export function transportText(item, sources) {
  const reference = sources.items.some(source =>
    item.evidence_ids?.includes(source.evidence_id) && referenceTrain(source));
  return reference ? { title: "参考车次", description: "目标日余票未核实" } : item;
}

function slot(item, label, sources, currency, anchor) {
  const route = [item.origin, item.destination].filter(Boolean).join(" → ");
  const time = [item.departure_time, item.arrival_time].filter(Boolean).join(" – ");
  const kind = item.kind || "generated";
  const ids = item.evidence_ids || [];
  const { title, description } = label === "交通" ? transportText(item, sources) : item;
  return `<article class="timeline-slot" data-anchor="${anchor}" data-slot="${label}" data-source-kind="${esc(kind)}">
    <div class="slot-time">${join([item.time || time, label, item.city, kinds[kind]])}</div>
    <strong>${esc(title)}</strong>
    <div class="slot-body">${join([item.mode, route, item.place, item.address])}</div>
    <div class="slot-body" data-slot-description>${esc(description)}</div>
    ${item.estimated_cost == null ? "" : "预计 " + money(item.estimated_cost, currency)}
    ${references(ids, sources)}</article>`;
}

function dayCard(day, sources, currency) {
  const index = esc(day.day_index);
  return `<section class="day-card" id="day-${index}" data-day="${index}" data-anchor="day-${index}" tabindex="-1">
    <header class="day-card-head"><span class="day-badge">第 ${index} 天</span>
      <h3 class="day-title">${join([day.city, day.date || "日期待定"])}</h3></header>
    ${references(day.evidence_ids || [], sources)}
    <div class="timeline-track">
      ${(day.activities || []).map((a, i) => slot(a, "活动", sources, currency, `day${index}-place${i + 1}`)).join("")}
      ${(day.transport || []).map((t, i) => slot(t, "交通", sources, currency, `day${index}-route${i + 1}`)).join("")}
      ${day.accommodation ? slot(day.accommodation, "住宿", sources, currency, `day${index}-stay`) : ""}
    </div></section>`;
}

function calendarDate(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000")) return null;
  const date = new Date(value + "T00:00:00Z");
  // Date can normalize an impossible date (e.g. February 30) into the next month.
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value ? date : null;
}

// Compare calendar dates in UTC so local daylight-saving changes cannot shift a day.
function validDates(days, departure) {
  if (departure == null || departure === "") return days.every(day => day?.date == null);
  const expected = calendarDate(departure);
  if (!expected) return false;
  return days.every(day => {
    if (expected.getUTCFullYear() > 9999 || day?.date !== expected.toISOString().slice(0, 10)) return false;
    expected.setUTCDate(expected.getUTCDate() + 1);
    return true;
  });
}

// Match contracts._resolve. A reference train may have run on a different date.
function resolveReferences({ evidence_ids: ids = [] }, evidence, cities, date) {
  if (!Array.isArray(ids)) return null;
  const refs = [];
  for (const id of ids) {
    const ref = evidence.get(id);
    if (!ref) return null;
    if ("city" in ref.target && !cities.has(ref.target.city.trim())) return null;
    if (ref.target_date != null && ref.target_date !== date) return null;
    if (ref.kind === "live" && date && ref.valid_date && ref.valid_date !== date) return null;
    refs.push(ref);
  }
  return refs;
}

// As in contracts._supports, a single source must substantiate the whole item.
function supportsItem(item, type, ref, city, date, disputed) {
  if (ref.status !== "ok" || ref.kind !== item.kind || disputed.has(ref.evidence_id)) return false;
  if (ref.kind === "live" && (ref.valid_date ?? null) !== (date ?? null)) return false;
  const { category, target } = ref;
  if (type === "transport") {
    if (category !== "transport" || !target.origin || !target.destination) return false;
    if (item.origin && item.origin !== target.origin) return false;
    if (item.destination && item.destination !== target.destination) return false;
    return Boolean(item.origin && item.destination) || city === target.origin || city === target.destination;
  }
  const place = type === "accommodation" ? item.address : item.place;
  if (type === "accommodation") {
    if (category !== "accommodation") return false;
  } else {
    if (!["destination", "search", "knowledge"].includes(category)) return false;
    if (place && "place" in target && target.place !== place) return false;
  }
  if ("destination" in target) return target.destination === city;
  if ("city" in target) return target.city.trim() === city;
  return Boolean(target.place) && (target.place === place || target.place === item.title);
}

function validAmount(value) {
  return value == null || (Number.isFinite(value) && value >= 0);
}

function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function validBudget(budget, requested) {
  if (!Number.isFinite(requested) || requested < 0 || !isRecord(budget) ||
      (budget.limit ?? null) !== (requested || null) || !validAmount(budget.estimated_total)) return false;
  const { currency = "CNY", traveler_count: travelers, breakdown = {} } = budget;
  if (typeof currency !== "string" || !/^[A-Z]{3}$/.test(currency)) return false;
  if (travelers != null && (!Number.isInteger(travelers) || travelers <= 0)) return false;
  return isRecord(breakdown) && Object.entries(breakdown).every(([name, value]) =>
    name.trim() && validAmount(value));
}

function validDay(day, evidence, disputed, stops) {
  const activities = day.activities ?? [];
  const transport = day.transport ?? [];
  if (!validCity(day.city) || !Array.isArray(activities) || !Array.isArray(transport)) return false;
  const groups = [["activity", activities], ["transport", transport]];
  if (day.accommodation != null) groups.push(["accommodation", [day.accommodation]]);
  // Transport endpoints count towards the trip, but do not widen a day's evidence scope.
  const dayCity = day.city.trim();
  const cities = new Set([dayCity]);
  for (const [type, items] of groups) {
    for (const item of items) {
      if (typeof item?.title !== "string" || !/\P{White_Space}/u.test(item.title) ||
          !validAmount(item.estimated_cost) || (item.city != null && !validCity(item.city))) return false;
      const city = item.city?.trim() ?? dayCity;
      cities.add(city);
      const refs = resolveReferences(item, evidence, new Set([city]), day.date);
      if (!refs) return false;
      const { kind = "generated" } = item;
      if (kind !== "generated" && (!["live", "reference"].includes(kind) ||
          !refs.some(ref => supportsItem(item, type, ref, city, day.date, disputed)))) return false;
    }
  }
  for (const city of cities) stops.add(city);
  for (const leg of transport) {
    if (leg.origin) stops.add(leg.origin);
    if (leg.destination) stops.add(leg.destination);
  }
  return resolveReferences(day, evidence, cities, day.date) !== null;
}

// Match contracts._city for requests, itinerary stops and source targets.
function validCity(city) {
  return typeof city === "string" && /\p{L}/u.test(city) && !/[\x00-\x1f@=<>]/.test(city) &&
    !["null", "none", "unknown", "未知", "待定", "未指定"].includes(city.trim().toLowerCase());
}

const targetKeys = new Set([
  "city", "city_id", "adcode", "province", "region", "country", "country_code",
  "place", "place_id", "origin", "origin_id", "destination", "destination_id", "topic", "date",
]);

function validTarget(record) {
  const { category, target } = record ?? {};
  if (typeof category !== "string" || !Object.hasOwn(categories, category) || !isRecord(target)) return false;
  for (const [key, value] of Object.entries(target)) {
    if (!targetKeys.has(key) || typeof value !== "string" || !value.trim() ||
        /[\x00-\x1f@=?&#]|:\/\/|\bBearer\s|\d{11,}/i.test(value)) return false;
  }
  if ("city" in target && !validCity(target.city)) return false;
  if ("date" in target && !calendarDate(target.date)) return false;
  if (category === "transport") return "origin" in target && "destination" in target;
  if (category === "weather") return "city" in target;
  const located = "city" in target || "place" in target || "destination" in target;
  if (category === "accommodation" || category === "destination") return located;
  return located || "topic" in target || "date" in target;
}

function validOutcome({ status, kind, category, data, error, target_date, valid_date }) {
  if (!["live", "reference"].includes(kind)) return false;
  if (status !== "ok") {
    if (!["empty", "error"].includes(status) || data !== null || !isRecord(error) ||
        typeof error.code !== "string" || !/^[A-Z][A-Z0-9_]*$/.test(error.code) ||
        typeof error.message !== "string" || !/\P{White_Space}/u.test(error.message)) return false;
    if (error.retryable !== undefined && typeof error.retryable !== "boolean") return false;
    if (error.retryable && !["TIMEOUT", "NETWORK_ERROR", "RATE_LIMITED", "UNAVAILABLE"].includes(error.code)) return false;
    return (status === "empty") === (error.code === "EMPTY_RESULT");
  }
  // Zero and false are usable JSON results, unlike null, blank text or empty containers.
  if (error !== null || data == null || (typeof data === "string" && !/\P{White_Space}/u.test(data)) ||
      (typeof data === "object" && !Object.keys(data).length)) return false;
  if (kind === "live" && target_date && valid_date && target_date !== valid_date) return false;
  if (category === "transport" && isRecord(data)) {
    if (data.availability_verified && (kind !== "live" || !target_date || target_date !== valid_date)) return false;
    if (kind === "live" && (data.reference_train || data.presale_status === "not_yet_on_sale")) return false;
  }
  return true;
}

function targetKey(target) {
  return JSON.stringify(Object.keys(target).sort().map(key => [key, target[key]]));
}

// Match contracts._conflicts. Only compare normalized metrics for the same query, day and unit.
function validConflicts(items, conflicts) {
  const groups = new Map();
  for (const { status, category, target, target_date, valid_date, evidence_id, data } of items) {
    if (status !== "ok" || !valid_date || !isRecord(data)) continue;
    const location = targetKey(target);
    for (const [field, value] of Object.entries(data)) {
      if (field === "unit" || !["number", "string", "boolean"].includes(typeof value)) continue;
      let unit = isRecord(data.units) ? data.units[field] : null;
      const suffix = field.match(/_(c|f|mm|m|km|kmh|mps|pct|hpa|minutes|cny)$/);
      if (unit == null && suffix) unit = Object.hasOwn(data, "unit") ? data.unit : suffix[1];
      if (typeof unit !== "string" || !unit) continue;
      const key = JSON.stringify([category, location, target_date, valid_date, field, unit]);
      if (!groups.has(key)) groups.set(key, { category, location, valid_date, field, values: [] });
      groups.get(key).values.push({ evidence_id, value });
    }
  }
  let index = 0;
  for (const group of groups.values()) {
    const distinct = new Set(group.values.map(({ value }) => typeof value === "boolean" ? Number(value) : value));
    if (distinct.size < 2) continue;
    const conflict = conflicts[index++];
    if (!validTarget(conflict) || conflict.category !== group.category ||
        targetKey(conflict.target) !== group.location || conflict.valid_date !== group.valid_date ||
        conflict.field !== group.field || conflict.verified_value != null ||
        !Array.isArray(conflict.values) || conflict.values.length !== group.values.length ||
        !group.values.every(({ evidence_id, value }, i) =>
          evidence_id === conflict.values[i]?.evidence_id && value === conflict.values[i].value)) return false;
  }
  return index === conflicts.length;
}

// Check every source, including uncited ones, before using the collection for display or retries.
function sourceIndex(sources) {
  const { items, conflicts, failed_ids, aggregate_status = "not_queried" } = sources;
  if (!Array.isArray(items) || !Array.isArray(conflicts) || !Array.isArray(failed_ids)) return null;
  const evidence = new Map();
  let failed = 0;
  for (const item of items) {
    const id = item?.evidence_id;
    if (typeof id !== "string" || !id.trim() || evidence.has(id) || !validTarget(item) ||
        ("date" in item.target && item.target.date !== item.target_date) || !validOutcome(item)) return null;
    if (item.status !== "ok") {
      if (failed_ids[failed] !== id) return null;
      failed++;
    }
    evidence.set(id, item);
  }
  if (failed_ids.length !== failed || !validConflicts(items, conflicts)) return null;
  const expected = !items.length ? "not_queried" : failed === items.length ? "unavailable" :
    conflicts.length ? "conflict" : failed ? "partial" : "ok";
  if (aggregate_status !== expected) return null;
  const disputed = new Set();
  for (const conflict of conflicts) {
    for (const value of conflict.values) disputed.add(value.evidence_id);
  }
  return { evidence, disputed };
}

// Check the fields used by the timeline before committing a full response.
export function validTimeline(result) {
  const { query_mode: mode, itinerary, trip_request: trip, sources } = result;
  if (mode !== "full") {
    if (itinerary != null) return false;
    if (mode !== "simple" && mode !== "clarify") return false;
    if (sources == null) return true;
    if (sources.items?.length) return mode === "simple" && sourceIndex(sources) !== null;
    return isRecord(sources) && sourceIndex({ items: [], conflicts: [], failed_ids: [], ...sources }) !== null;
  }
  if (!itinerary || !validCity(trip?.origin) || !sources) return false;
  const destinations = typeof trip.destinations === "string" ? [trip.destinations] : trip.destinations;
  if (!Array.isArray(destinations) || !destinations.length || !destinations.every(validCity)) return false;

  const { travel_days: requestedDays = 0, budget: requestedBudget = 0 } = trip;
  const { days, day_count: count, day_count_source: countSource, budget = {} } = itinerary;
  if (!result.result_version || !Array.isArray(days) || !days.length || days.length !== count ||
      (requestedDays !== 0 && requestedDays !== count) ||
      countSource !== (requestedDays ? "user" : "suggested")) return false;
  if (!validBudget(budget, requestedBudget)) return false;
  const index = sourceIndex(sources);
  if (!index) return false;
  const { evidence, disputed } = index;
  const stops = new Set();
  return validDates(days, trip.travel_date) &&
    days.every((day, i) => day?.day_index === i + 1 && validDay(day, evidence, disputed, stops)) &&
    destinations.every(city => stops.has(city.trim()));
}

export function board(thread) {
  const result = thread.result;
  if (!result) return '<div class="board-body empty-plan"><h2 class="day-title">逐日画板</h2><p>行程生成后，在这里查看每天的路线和费用。</p></div>';
  const { itinerary, sources, trip_request: trip = {} } = result;
  const actions = `<div class="cover-actions">
    <button type="button" class="nav-btn" data-board-action="copy">复制方案</button>
    <button type="button" class="nav-btn" data-board-action="export">导出原文</button></div>`;
  const status = sources?.items?.length ? `<div data-aggregate>${aggregate(sources)}</div>` : "";
  if (!itinerary) return `<div class="board-body" data-anchor="answer">${status}
    <div class="slot-body">${esc(result.final_answer).replace(/\n/g, "<br>")}</div>${actions}</div>`;
  const dest = [trip.origin, ...[trip.destinations].flat()].filter(Boolean).join(" → ");
  return `<div class="board-body">
    <header class="trip-cover" data-anchor="overview">
      <p>行程概览 · ${itinerary.day_count_source === "suggested" ? "建议" : ""}${esc(itinerary.day_count)} 天</p>
      <h2 class="day-title">${esc(dest || "我的行程")}</h2>
      <p>预计总额 <strong>${money(itinerary.budget?.estimated_total, itinerary.budget?.currency)}</strong></p>
    </header>${status}
    <div class="board-tabs-bar" role="listbox" aria-label="跳转至指定日期">
      ${itinerary.days.map(day => {
        const selected = thread.selectedDay === day.day_index;
        const i = esc(day.day_index);
        return `<button type="button" class="board-tab${selected ? " is-active" : ""}"
          role="option" aria-selected="${selected}" tabindex="${selected ? 0 : -1}"
          data-select-day="${i}" aria-controls="day-${i}">第 ${i} 天${day.date ?
            ` <time datetime="${esc(day.date)}">${esc(day.date)}</time>` : ""}</button>`;
      }).join("")}
    </div>
    <div class="timeline-days">${itinerary.days.map(day => dayCard(day, sources, itinerary.budget?.currency)).join("")}</div>
    ${actions}</div>`;
}
