import { escapeHtml as esc } from "./escape.js";
import { categories } from "./validation.js";
import { icon } from "./icons.js?v=4d743eb4c0";

const kinds = { generated: "AI 生成建议", live: "实时查询", reference: "参考资料" };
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
  if (item.category !== "transport") return false;
  const data = item.data || {};
  if (item.kind === "reference" || data.availability_verified === false ||
      (item.valid_date && item.target_date && item.valid_date !== item.target_date)) return true;
  if (data.availability_verified === true && item.target_date && item.target_date === item.valid_date) return false;
  return Boolean(data.train_number || data.train || data.trains || data.seats || data.reference_train ||
    /余票|有票|无票|售罄/.test(typeof data === "string" ? data : data.text));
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
  return `<button type="button" class="source-link" data-source="${esc(id)}"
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
    return join([disputed.has("train_number") || disputed.has("reference_train") ? "" : train,
      !disputed.has("presale_notice") ? data.presale_notice : "",
      !disputed.has("expected_sale_date") && data.expected_sale_date ? "预计开售 " + data.expected_sale_date : ""]);
  }
  const details = typeof data === "object" ? Object.entries(data)
    .filter(([k]) => !disputed.has(k) && !Object.hasOwn(metrics, k) &&
      !["url", "attribution", "valid_date", "city", "units"].includes(k))
    .map(([key, v]) => {
      if (v == null || v === "") return key + " 待确认";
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
  const retry = thread.canRetry(item) ? `<button type="button" data-retry="${id}">
    重查${esc(categories[item.category])}</button>` : "";
  return `<article class="info-card source-card" tabindex="-1" data-anchor="source-${id}"
      data-evidence-id="${id}" data-source-status="${esc(item.status)}" data-source-kind="${esc(item.kind)}">
    <strong>${summary(item, disputed)}</strong>
    <div>${join([item.source, item.transport, attribution])} ${publicLink(url)}</div>
    <div>查询时间 ${esc(item.queried_at || "未知")}</div>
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
  budget ??= {};
  const count = budget.traveler_count ?? budget.travelers;
  const expenses = Object.entries(budget.breakdown || budget.items || {});
  return `<section class="info-card" data-anchor="budget"><h3 class="day-title">预算总览</h3>
    <div>预计总额 <strong>${money(budget.estimated_total, budget.currency)}</strong></div>
    <div>预算上限 ${budget.limit > 0 ? money(budget.limit, budget.currency) : "未指定"}</div>
    ${count ? `<div>人数 ${esc(count)}</div>` : ""}
    </section>
    <section class="info-card" data-anchor="expenses"><h3>分类费用</h3>
    ${expenses.map(([name, value]) =>
      `<div class="kv-row" data-expense="${esc(name)}">${esc(name)} <span>${money(value, budget.currency)}</span></div>`).join("") || "暂无分类估算"}
    <p>费用为行程估算，待估算项不代表免费。可从每日安排中的来源标记核对依据。</p>
    </section>`;
}

export function details(thread) {
  const { sources, itinerary } = thread.result || {};
  return budgetCard(itinerary?.budget) + `<section class="sources"><h3 class="day-title">资料来源</h3>
    <p>AI 生成建议不代表实时查询结果。</p>` + (sources?.items?.length ? `
      <div data-aggregate>${aggregate(sources)}</div>
      <div data-conflicts>${conflicts(sources)}</div>
      <div class="timeline-days">${sources.items.map(item => sourceCard(thread, item)).join("")}</div>
    </section>` : "<p>暂无来源记录</p></section>");
}

export function transportText(item, sources) {
  const reference = sources.items.some(source =>
    item.evidence_ids?.includes(source.evidence_id) && referenceTrain(source));
  return reference ? { title: "参考车次", description: "目标日余票未核实" } : item;
}

function slot(item, label, sources, currency, anchor, number) {
  const route = [item.origin, item.destination].filter(Boolean).join(" → ");
  const time = [item.departure_time, item.arrival_time].filter(Boolean).join(" – ");
  const kind = item.kind || "generated";
  const ids = item.evidence_ids || [];
  const { title, description } = label === "交通" ? transportText(item, sources) : item;
  return `<article class="timeline-slot" data-anchor="${anchor}" data-slot="${label}" data-source-kind="${esc(kind)}">
    <span class="stop-number">${number}</span>
    <div class="slot-time"><span>${icon(label === "交通" ? "train" : label === "住宿" ? "stay" : "pin")}
      ${label === "活动" ? "景点与活动" : label}</span>${join([item.time || time, item.city, kinds[kind]])}</div>
    <strong>${esc(title)}</strong>
    <div class="slot-body">${join([item.mode, route, item.place, item.address])}</div>
    <div class="slot-body" data-slot-description>${esc(description)}</div>
    <div class="slot-cost">费用 · ${item.estimated_cost == null ? "待估算" : "预计 " + money(item.estimated_cost, currency)}</div>
    ${references(ids, sources)}</article>`;
}

function dayCard(day, sources, currency) {
  const index = esc(day.day_index);
  const stops = [
    ...(day.activities || []).map((item, i) => ({ item, label: "活动", id: "place" + (i + 1) })),
    ...(day.transport || []).map((item, i) => ({ item, label: "交通", id: "route" + (i + 1) })),
  ];
  // Keep original indices as reading anchors even when chronological order differs.
  const minute = ({ item }) => {
    const time = /^(\d{1,2}):(\d{2})/.exec(item.time || item.departure_time);
    return time ? Number(time[1]) * 60 + Number(time[2]) : Infinity;
  };
  stops.sort((a, b) => minute(a) - minute(b));
  if (day.accommodation) stops.push({ item: day.accommodation, label: "住宿", id: "stay" });
  const route = stops.map(({ item, label }, index) => {
    const name = label === "交通" ? [item.origin, item.destination].filter(Boolean).join(" → ") :
      item.place || item.address || item.title;
    return name ? `<li><b>${index + 1}</b>${esc(name)}</li>` : "";
  }).join("");
  return `<section class="day-card" id="day-${index}" data-day="${index}" data-anchor="day-${index}" tabindex="-1">
    <header class="day-card-head"><span class="day-badge">第 ${index} 天</span>
      <h3 class="day-title">${join([day.city, day.date || "日期待定"])}</h3></header>
    ${route ? `<ol class="route-strip" aria-label="当日路线概览">${route}</ol>` : "<p>暂无路线信息</p>"}
    ${references(day.evidence_ids || [], sources)}
    <div class="timeline-track">
      ${stops.map(({ item, label, id }, indexInDay) =>
        slot(item, label, sources, currency, `day${index}-${id}`, indexInDay + 1)).join("")}
    </div></section>`;
}

export function board(thread) {
  const result = thread.result;
  if (!result) return `<div class="board-body empty-plan">
    <h2 class="day-title">每日行程</h2><p>行程生成后，这里会显示每天的路线、活动和花费。</p>
    <div class="progress-route" aria-hidden="true"><i></i><i></i><i></i></div>
  </div>`;
  const { itinerary, sources, trip_request: trip = {} } = result;
  const actions = `<div class="cover-actions">
    <button type="button" data-board-action="copy">${icon("copy")}复制方案</button>
    <button type="button" data-board-action="export">${icon("download")}导出 Markdown</button></div>`;
  const status = sources?.items?.length ? `<div data-aggregate>${aggregate(sources)}</div>` : "";
  if (!itinerary) return `<div class="board-body" data-anchor="answer">${status}
    <div class="slot-body">${esc(result.final_answer).replace(/\n/g, "<br>")}</div>${actions}</div>`;
  const dest = [trip.origin, ...[trip.destinations].flat()].filter(Boolean).join(" → ");
  const dates = itinerary.days.map(day => day.date).filter(Boolean);
  const period = dates.length ? [...new Set([dates[0], dates.at(-1)])].join(" — ") : "日期待定";
  const budget = itinerary.budget;
  const summary = [budget?.traveler_count && budget.traveler_count + " 人", ...(Array.isArray(trip.preferences) ? trip.preferences : [])];
  return `<div class="board-body">
    <header class="trip-cover" data-anchor="overview">
      <p>行程概览 · ${itinerary.day_count_source === "suggested" ? "建议" : ""}${esc(itinerary.day_count)} 天</p>
      <h2 class="day-title">${esc(dest || "我的行程")}</h2>
      <p>${join([period, ...summary])}</p>
      <div class="totals">
        ${budget?.limit ? `<span>预算 <strong>${money(budget.limit, budget.currency)}</strong></span>` : ""}
        <span>预计总额 <strong>${money(budget?.estimated_total, budget?.currency)}</strong></span>
      </div>
      ${actions}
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
    </div>`;
}
