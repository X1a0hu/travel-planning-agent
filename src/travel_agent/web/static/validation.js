export const categories = {
  weather: "天气", transport: "交通", accommodation: "住宿", destination: "目的地",
  search: "搜索", knowledge: "攻略", calendar: "日历",
};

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
