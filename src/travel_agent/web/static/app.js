import { renderDestinationSvg, renderLandingContoursSvg, resolveCityTheme } from "/static/artwork.js";
import { extractDayTimelines } from "/static/itinerary.js";
import { escapeHtml, renderMarkdown } from "/static/markdown.js";

const PREFERENCES = ["美食寻味", "老人友好", "亲子慢游", "高性价比", "深度人文", "避开人潮"];

const INSPIRATIONS = [
  {
    badge: "周末高铁 · 1.5h",
    cityKey: "南京",
    title: "南京 · 金陵两日慢行",
    desc: "南京博物院、老门东与秦淮河暮色，附实时高铁时刻与黄历参考。",
    meta: "上海出发 · 2 天 · ¥1500",
    prompt: "我想明天从上海去南京玩 2 天，预算 1500 元，喜欢深度人文和地道小吃",
  },
  {
    badge: "快速查景点",
    cityKey: "杭州",
    title: "杭州 · 烟雨西湖寻茶",
    desc: "秒查西湖环线、灵隐寺避坑动线、茶山村落与杭帮菜推荐。",
    meta: "快速模式 · 景点与美食",
    prompt: "杭州有什么好玩的？推荐不踩坑的景点和美食",
  },
  {
    badge: "双城看海连游",
    cityKey: "青岛",
    title: "青岛 × 大连 · 海岸五日",
    desc: "多目的地分段规划、预算拆分与跨海/铁路衔接，照顾长辈体力。",
    meta: "上海出发 · 5 天 · ¥4000",
    prompt: "下周五从上海出发，去青岛玩 3 天再去大连玩 2 天后返程，预算 4000 元，带老人",
  },
  {
    badge: "巴蜀烟火",
    cityKey: "成都",
    title: "西安 → 成都 · 巴蜀三日",
    desc: "大熊猫基地早场攻略、宽窄巷子与茶馆慢生活，附住宿片区对比。",
    meta: "西安出发 · 3 天 · ¥2500",
    prompt: "这周六从西安出发去成都玩 3 天，预算 2500 元，喜欢地道小吃和慢节奏",
  },
];

const REFINE_PROMPTS = [
  { label: "预算压缩 20%", text: "请保持目的地不变，把总预算压缩约 20%，给出更省钱的住宿与交通建议" },
  { label: "补充雨天备选", text: "如果遇到下雨或大风，请帮我给每一天补充室内替代路线" },
  { label: "增加地道美食", text: "帮我补充更多当地人常去的早餐、小吃和正餐推荐，避免纯网红排队店" },
  { label: "查返程高铁", text: "请帮我补充查询返程当天的 12306 高铁车次与购票建议" },
];

const TOOL_LABELS = {
  rag_search: "本地攻略知识库",
  train_query: "12306 火车与自驾",
  flight_query: "国内航班时刻",
  gaode_weather: "高德天气预报",
  gaode_hotel_search: "高德住宿推荐",
  gaode_poi_search: "高德景点 POI",
  gaode_geo: "高德地理编码",
  gaode_driving: "高德自驾路线",
  lucky_day: "农历与黄历吉日",
  web_search: "必应实时搜索",
};

const MODE_LABELS = {
  simple: "快速查景点",
  full: "完整行程规划",
  clarify: "信息补充",
};

const SCENARIO_LABELS = {
  simple: "常规行程",
  complex: "复杂约束优化",
  multi_destination: "多目的地连游",
};

function makeId() {
  if (crypto?.randomUUID) return crypto.randomUUID();
  return `t-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
}

const state = {
  view: "landing", // "landing" | "studio"
  mobilePane: "board", // "chat" | "board"
  boardTab: "overview", // "overview" | "timeline" | "logistics" | "trace"
  status: null,
  isStreaming: false,
  maxSteps: 10,
  selectedPrefs: new Set(),
  threads: [],
  activeThreadId: null,
  focusedMsgId: null,
};

const els = {
  brandHomeBtn: document.getElementById("brandHomeBtn"),
  viewSwitcher: document.getElementById("viewSwitcher"),
  tabLandingBtn: document.getElementById("tabLandingBtn"),
  tabStudioBtn: document.getElementById("tabStudioBtn"),
  statusChipBtn: document.getElementById("statusChipBtn"),
  topStatusDot: document.getElementById("topStatusDot"),
  topStatusText: document.getElementById("topStatusText"),
  newTripBtn: document.getElementById("newTripBtn"),
  openDrawerBtn: document.getElementById("openDrawerBtn"),
  landingView: document.getElementById("landingView"),
  landingContours: document.getElementById("landingContours"),
  setupBanner: document.getElementById("setupBanner"),
  setupOpenDrawerBtn: document.getElementById("setupOpenDrawerBtn"),
  landingPlannerForm: document.getElementById("landingPlannerForm"),
  fieldOrigin: document.getElementById("fieldOrigin"),
  fieldDest: document.getElementById("fieldDest"),
  fieldDate: document.getElementById("fieldDate"),
  fieldDays: document.getElementById("fieldDays"),
  fieldBudget: document.getElementById("fieldBudget"),
  swapCitiesBtn: document.getElementById("swapCitiesBtn"),
  landingSubmitBtn: document.getElementById("landingSubmitBtn"),
  prefChipsRow: document.getElementById("prefChipsRow"),
  freeformInput: document.getElementById("freeformInput"),
  inspirationGrid: document.getElementById("inspirationGrid"),
  studioView: document.getElementById("studioView"),
  mobileShowChatBtn: document.getElementById("mobileShowChatBtn"),
  mobileShowBoardBtn: document.getElementById("mobileShowBoardBtn"),
  chatModelBadge: document.getElementById("chatModelBadge"),
  chatMessages: document.getElementById("chatMessages"),
  refineChips: document.getElementById("refineChips"),
  followupForm: document.getElementById("followupForm"),
  followupInput: document.getElementById("followupInput"),
  followupSendBtn: document.getElementById("followupSendBtn"),
  boardScroll: document.getElementById("boardScroll"),
  boardContent: document.getElementById("boardContent"),
  drawerBackdrop: document.getElementById("drawerBackdrop"),
  settingsDrawer: document.getElementById("settingsDrawer"),
  closeDrawerBtn: document.getElementById("closeDrawerBtn"),
  drawerNewTripBtn: document.getElementById("drawerNewTripBtn"),
  threadList: document.getElementById("threadList"),
  reloadConfigBtn: document.getElementById("reloadConfigBtn"),
  modelKvBox: document.getElementById("modelKvBox"),
  mcpSummaryPill: document.getElementById("mcpSummaryPill"),
  mcpList: document.getElementById("mcpList"),
  maxStepsSlider: document.getElementById("maxStepsSlider"),
  maxStepsValue: document.getElementById("maxStepsValue"),
  kbModePill: document.getElementById("kbModePill"),
  kbSourceList: document.getElementById("kbSourceList"),
  uploadZone: document.getElementById("uploadZone"),
  kbFileInput: document.getElementById("kbFileInput"),
  uploadLabel: document.getElementById("uploadLabel"),
  toastRegion: document.getElementById("toastRegion"),
};

function getActiveThread() {
  return state.threads.find((t) => t.id === state.activeThreadId) || null;
}

function getFocusedAssistantMsg() {
  const thread = getActiveThread();
  if (!thread) return null;
  const aiMsgs = thread.messages.filter((m) => m.role === "assistant");
  if (!aiMsgs.length) return null;
  if (state.focusedMsgId) {
    const found = aiMsgs.find((m) => m.id === state.focusedMsgId);
    if (found) return found;
  }
  return aiMsgs[aiMsgs.length - 1];
}

function showToast(text) {
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = text;
  els.toastRegion.appendChild(el);
  setTimeout(() => el.remove(), 2500);
}

function openDrawer() {
  els.drawerBackdrop.classList.remove("hidden");
  els.settingsDrawer.classList.add("is-open");
  els.settingsDrawer.setAttribute("aria-hidden", "false");
  els.closeDrawerBtn.focus();
}

function closeDrawer() {
  els.drawerBackdrop.classList.add("hidden");
  els.settingsDrawer.classList.remove("is-open");
  els.settingsDrawer.setAttribute("aria-hidden", "true");
}

function setView(nextView) {
  state.view = nextView;
  const hasAnyTrip = state.threads.some((t) => t.messages.length > 0);
  els.viewSwitcher.classList.toggle("hidden", !hasAnyTrip);
  els.landingView.classList.toggle("hidden", nextView !== "landing");
  els.studioView.classList.toggle("hidden", nextView !== "studio");
  els.tabLandingBtn.classList.toggle("is-active", nextView === "landing");
  els.tabStudioBtn.classList.toggle("is-active", nextView === "studio");
}

function setMobilePane(pane) {
  state.mobilePane = pane;
  els.studioView.dataset.mobilePane = pane;
  els.mobileShowChatBtn.classList.toggle("is-active", pane === "chat");
  els.mobileShowBoardBtn.classList.toggle("is-active", pane === "board");
}

function syncButtons() {
  const ready = Boolean(state.status?.ready);
  els.landingSubmitBtn.disabled = state.isStreaming || !ready;
  els.followupSendBtn.disabled = state.isStreaming || !ready || !els.followupInput.value.trim();
  for (const btn of els.refineChips.querySelectorAll("button")) {
    btn.disabled = state.isStreaming || !ready;
  }
}

function buildQueryFromLandingForm() {
  const freeform = els.freeformInput.value.trim();
  const origin = els.fieldOrigin.value.trim();
  const dest = els.fieldDest.value.trim();
  const date = els.fieldDate.value.trim();
  const days = els.fieldDays.value.trim();
  const budget = els.fieldBudget.value.trim();
  const prefs = [...state.selectedPrefs];

  const parts = [];
  if (date) parts.push(`${date}`);
  if (origin && dest) parts.push(`从${origin}出发去${dest}旅游`);
  else if (dest) parts.push(`去${dest}旅游`);
  else if (origin) parts.push(`从${origin}出发`);
  if (days) parts.push(`玩 ${days} 天`);
  if (budget) parts.push(`预算 ${budget} 元`);
  if (prefs.length) parts.push(`偏好：${prefs.join("、")}`);

  if (parts.length && freeform) return `${parts.join("，")}。补充说明：${freeform}`;
  if (parts.length) return parts.join("，");
  return freeform;
}

function formatArgs(args) {
  if (!args || typeof args !== "object" || Object.keys(args).length === 0) return "无参数";
  return Object.entries(args)
    .map(([k, v]) => {
      const s = typeof v === "object" ? JSON.stringify(v) : String(v);
      return `${k}=${s.length > 56 ? `${s.slice(0, 53)}…` : s}`;
    })
    .join(" · ");
}

/* ---------- Landing Renderers ---------- */

function renderPreferences() {
  els.prefChipsRow.innerHTML =
    `<span class="pref-heading">旅行偏好</span>` +
    PREFERENCES.map((pref) => {
      const sel = state.selectedPrefs.has(pref) ? "is-selected" : "";
      return `<button type="button" class="pref-chip ${sel}" data-pref="${escapeHtml(pref)}">${escapeHtml(pref)}</button>`;
    }).join("");
}

function renderInspirations() {
  els.inspirationGrid.innerHTML = INSPIRATIONS.map(
    (item, idx) => `
      <button type="button" class="dest-card" data-inspiration-idx="${idx}">
        <div class="dest-art">
          ${renderDestinationSvg(item.cityKey, `insp-${idx}`)}
          <span class="dest-badge">${escapeHtml(item.badge)}</span>
        </div>
        <div class="dest-body">
          <div class="dest-title">${escapeHtml(item.title)}</div>
          <div class="dest-desc">${escapeHtml(item.desc)}</div>
          <div class="dest-footer">
            <span>${escapeHtml(item.meta)}</span>
            <span>探索 →</span>
          </div>
        </div>
      </button>
    `
  ).join("");
}

function renderRefineChips() {
  els.refineChips.innerHTML = REFINE_PROMPTS.map(
    (item, idx) => `<button type="button" class="refine-chip" data-refine-idx="${idx}">${escapeHtml(item.label)}</button>`
  ).join("");
}

/* ---------- Left Chat Pane Renderer ---------- */

function renderChatPane() {
  const thread = getActiveThread();
  const messages = thread ? thread.messages : [];
  const focused = getFocusedAssistantMsg();

  els.chatMessages.innerHTML = messages
    .map((msg) => {
      if (msg.role === "user") {
        return `<div class="msg-user-wrap"><div class="msg-user-bubble">${escapeHtml(msg.content)}</div></div>`;
      }

      const traces = msg.tool_trace || [];
      const okCount = traces.filter((t) => t.ok).length;
      const isFocused = focused && focused.id === msg.id;

      let statusHtml = "";
      if (msg.streaming) {
        statusHtml = `<span class="msg-ai-status"><span class="pulse-dot" aria-hidden="true"></span>${escapeHtml(msg.stageLabel || "正在规划…")}</span>`;
      } else if (msg.error) {
        statusHtml = `<span class="msg-ai-status" style="color:var(--err-fg);">本次规划失败</span>`;
      } else {
        const label = MODE_LABELS[msg.query_mode] || "规划完成";
        statusHtml = `<span class="msg-ai-status"><span class="dot dot-ok" aria-hidden="true"></span>${escapeHtml(label)}</span>`;
      }

      const timeStr = msg.elapsedMs != null ? `${(msg.elapsedMs / 1000).toFixed(1)}s` : "";

      let bodyHtml = "";
      if (msg.error) {
        bodyHtml = `<div class="msg-ai-snippet" style="color:var(--err-fg);">${escapeHtml(msg.error)}</div>`;
      } else if (msg.streaming) {
        const pending = (msg.pendingTools || []).map(
          (t) => `<span class="pill pill-pine">${escapeHtml(TOOL_LABELS[t.name] || t.name)}…</span>`
        );
        const done = traces.map(
          (t) => `<span class="pill ${t.ok ? "pill-ok" : "pill-err"}">${escapeHtml(TOOL_LABELS[t.tool] || t.tool)}</span>`
        );
        bodyHtml = `<div class="live-steps-pills">${done.join("")}${pending.join("")}</div>`;
      } else if (msg.query_mode === "clarify") {
        bodyHtml = `<div class="msg-ai-snippet">${renderMarkdown(msg.content)}</div>`;
      } else {
        const firstLine = (msg.content || "")
          .split("\n")
          .map((l) => l.replace(/^#+\s*/, "").trim())
          .find(Boolean);
        const summary = firstLine || "已在右侧画板生成完整旅行方案。";
        const toolBadge = traces.length
          ? `<span class="pill ${okCount === traces.length ? "pill-ok" : "pill-warn"}">${okCount}/${traces.length} 项实时数据</span>`
          : "";
        bodyHtml = `
          <div class="msg-ai-snippet"><p>${escapeHtml(summary)}</p></div>
          <div class="live-steps-pills">${toolBadge}</div>
          <button type="button" class="focus-board-btn" data-focus-msg="${escapeHtml(msg.id)}">
            ${isFocused ? "正在右侧画板展示" : "在右侧画板查看方案 →"}
          </button>
        `;
      }

      return `
        <article class="msg-ai-card" data-chat-msg="${escapeHtml(msg.id)}">
          <div class="msg-ai-head">
            ${statusHtml}
            <span class="msg-ai-time">${escapeHtml(timeStr)}</span>
          </div>
          ${bodyHtml}
        </article>
      `;
    })
    .join("");

  els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
}

/* ---------- Right Board Structured Cards Renderers ---------- */

function renderAlmanacCard(almanac) {
  if (!almanac) return "";
  const yi = (almanac.suitable || []).map((x) => `<span class="pill pill-ok">${escapeHtml(x)}</span>`).join("");
  const ji = (almanac.avoid || []).map((x) => `<span class="pill">${escapeHtml(x)}</span>`).join("");
  const sub = [almanac.solar, almanac.ganzhi, almanac.solar_term ? `节气：${almanac.solar_term}` : ""]
    .filter(Boolean)
    .join(" · ");
  return `
    <div class="info-card">
      <div class="info-card-head">
        <span class="info-card-title">出行黄历与宜忌</span>
        <span class="pill pill-pine">实时黄历</span>
      </div>
      <div class="almanac-lunar">${escapeHtml(almanac.lunar || almanac.solar)}</div>
      <div class="almanac-sub">${escapeHtml(sub)}</div>
      <div class="almanac-rows">
        ${yi ? `<div class="almanac-row"><span class="almanac-stamp stamp-yi">宜</span><div class="almanac-tags">${yi}</div></div>` : ""}
        ${ji ? `<div class="almanac-row"><span class="almanac-stamp stamp-ji">忌</span><div class="almanac-tags">${ji}</div></div>` : ""}
      </div>
    </div>
  `;
}

function renderWeatherCard(weatherList) {
  if (!Array.isArray(weatherList) || weatherList.length === 0) return "";
  return weatherList
    .map((w) => {
      const daysHtml = (w.days || [])
        .map((d) => {
          const temp =
            d.nighttemp && d.daytemp
              ? `${d.nighttemp}° ~ ${d.daytemp}°C`
              : d.daytemp
                ? `${d.daytemp}°C`
                : "—";
          return `
            <div class="weather-day">
              <div class="weather-date">${escapeHtml(d.date.slice(5) || d.date)}</div>
              <div class="weather-cond">${escapeHtml(d.dayweather || "—")}</div>
              <div class="weather-temp">${escapeHtml(temp)}</div>
            </div>
          `;
        })
        .join("");
      return `
        <div class="info-card">
          <div class="info-card-head">
            <span class="info-card-title">${escapeHtml(w.city)}天气预报</span>
            <span class="pill pill-ok">高德实时</span>
          </div>
          <div class="weather-days">${daysHtml}</div>
        </div>
      `;
    })
    .join("");
}

function renderTransportSection(transportList) {
  if (!Array.isArray(transportList) || transportList.length === 0) return "";
  return transportList
    .map((item) => {
      const presaleHtml = item.presale_notice
        ? `<div class="presale-banner"><strong>预售期提醒：</strong>${escapeHtml(item.presale_notice)}</div>`
        : "";
      const drivingHtml = item.driving
        ? `<div style="margin-bottom:12px;" class="pill pill-pine">高德自驾参考：约 ${escapeHtml(item.driving.distance_km ?? "—")} km · ${escapeHtml(item.driving.duration_min ?? "—")} 分钟${item.driving.tolls ? ` · 过路费约 ¥${escapeHtml(item.driving.tolls)}` : ""}</div>`
        : "";
      const ticketsHtml = (item.trains || [])
        .slice(0, 6)
        .map((tr) => {
          const seatsHtml = (tr.seats || [])
            .slice(0, 4)
            .map(
              (s) =>
                `<span class="seat-pill">${escapeHtml(s.seat)} ${escapeHtml(s.status)}${s.price ? `<strong>${escapeHtml(s.price)}</strong>` : ""}</span>`
            )
            .join("");
          return `
            <div class="rail-ticket">
              <div class="rail-top">
                <span class="rail-code">${escapeHtml(tr.code)}</span>
                <span class="rail-dur">${tr.duration ? `历时 ${escapeHtml(tr.duration)}` : ""}</span>
              </div>
              <div class="rail-times">
                <div class="rail-point">
                  <span class="rail-clock">${escapeHtml(tr.depart)}</span>
                  <span class="rail-station">${escapeHtml(tr.from_station)}</span>
                </div>
                <div class="rail-line" aria-hidden="true"></div>
                <div class="rail-point is-end">
                  <span class="rail-clock">${escapeHtml(tr.arrive)}</span>
                  <span class="rail-station">${escapeHtml(tr.to_station)}</span>
                </div>
              </div>
              <div class="rail-seats">${seatsHtml}</div>
            </div>
          `;
        })
        .join("");
      const badgeText = item.is_reference ? `参考日 ${item.reference_date}` : `实查 ${item.date}`;
      return `
        <div class="info-card">
          <div class="info-card-head">
            <span class="info-card-title">12306 高铁车次 · ${escapeHtml(item.route)}</span>
            <span class="pill ${item.is_reference ? "pill-warn" : "pill-ok"}">${escapeHtml(badgeText)}</span>
          </div>
          ${presaleHtml}
          ${drivingHtml}
          ${ticketsHtml ? `<div class="ticket-grid">${ticketsHtml}</div>` : `<div class="almanac-sub">暂无可展示的车次明细。</div>`}
        </div>
      `;
    })
    .join("");
}

function renderPlacesCard(title, badge, items) {
  if (!Array.isArray(items) || items.length === 0) return "";
  return `
    <div class="info-card">
      <div class="info-card-head">
        <span class="info-card-title">${escapeHtml(title)}</span>
        <span class="pill pill-ok">${escapeHtml(badge)}</span>
      </div>
      <div class="place-grid">
        ${items
          .map(
            (p) => `
              <div class="place-card">
                <div class="place-name">${escapeHtml(p.name)}</div>
                ${p.address ? `<div class="place-addr">${escapeHtml(p.address)}</div>` : ""}
              </div>
            `
          )
          .join("")}
      </div>
    </div>
  `;
}

function renderTimelineView(days) {
  if (!days.length) {
    return `<div class="info-card"><div class="almanac-sub">当前回复未包含按天拆分的日程，请在「完整总览」中阅读完整方案。</div></div>`;
  }
  return `
    <div class="timeline-days">
      ${days
        .map(
          (day) => `
            <section class="day-card">
              <div class="day-card-head">
                <span class="day-badge">${escapeHtml(day.badge)}</span>
                <h3 class="day-title">${escapeHtml(day.title)}</h3>
              </div>
              <div class="timeline-track">
                ${day.slots
                  .map(
                    (slot) => `
                      <div class="timeline-slot">
                        <div class="slot-time">${escapeHtml(slot.time)}</div>
                        <div class="slot-body">${renderMarkdown(slot.text)}</div>
                      </div>
                    `
                  )
                  .join("")}
              </div>
            </section>
          `
        )
        .join("")}
    </div>
  `;
}

function renderTraceView(msg) {
  const traces = msg.tool_trace || [];
  const strategy = msg.r1_strategy;
  const parts = [];

  if (msg.r1_warning) {
    parts.push(`<div class="presale-banner">${escapeHtml(msg.r1_warning)}</div>`);
  }
  if (strategy && typeof strategy === "object") {
    const segs = (strategy.travel_segments || [])
      .map(
        (s) =>
          `<li>${escapeHtml(s.origin || "")} → ${escapeHtml(s.destination || "")}（${s.is_return ? "返程" : `${s.days || 0}天`}${s.date_start ? ` · ${escapeHtml(s.date_start)}` : ""}）</li>`
      )
      .join("");
    parts.push(`
      <div class="info-card">
        <div class="info-card-head">
          <span class="info-card-title">深度路线战略规划</span>
          <span class="pill pill-pine">推理模型</span>
        </div>
        ${strategy.strategy_summary ? `<p style="margin:0 0 8px 0;font-size:0.9rem;">${escapeHtml(strategy.strategy_summary)}</p>` : ""}
        ${segs ? `<ul style="margin:0;padding-left:18px;font-size:0.85rem;color:var(--ink-secondary);">${segs}</ul>` : ""}
      </div>
    `);
  }

  if (!traces.length) {
    parts.push(`<div class="info-card"><div class="almanac-sub">本轮未调用外部实时工具。</div></div>`);
    return parts.join("");
  }

  parts.push(`
    <div class="trace-list">
      ${traces
        .map((t) => {
          const label = TOOL_LABELS[t.tool] || t.tool;
          const preview = t.preview
            ? `<details><summary>查看原始返回摘要</summary><pre>${escapeHtml(t.preview)}</pre></details>`
            : "";
          return `
            <div class="trace-card">
              <div class="trace-card-head">
                <span class="trace-card-name">${escapeHtml(label)}</span>
                <div style="display:inline-flex;align-items:center;gap:8px;">
                  <span class="msg-ai-time">${Number(t.duration_ms || 0)} ms</span>
                  <span class="pill ${t.ok ? "pill-ok" : "pill-err"}">${t.ok ? "成功" : "失败"}</span>
                </div>
              </div>
              <div class="trace-card-args">${escapeHtml(formatArgs(t.args))}</div>
              ${preview}
            </div>
          `;
        })
        .join("")}
    </div>
  `);

  return parts.join("");
}

/* ---------- Right Board Master Renderer ---------- */

function renderBoardPane() {
  const msg = getFocusedAssistantMsg();
  if (!msg) {
    els.boardContent.innerHTML = `<div class="live-board-placeholder"><div class="almanac-sub">提交旅行需求后，这里将实时生成可视化旅途志画板。</div></div>`;
    return;
  }

  const req = msg.trip_request || {};
  const dests = Array.isArray(req.destinations) ? req.destinations.filter(Boolean) : [];
  const origin = req.origin || "";
  const theme = resolveCityTheme(dests.length ? dests : msg.content);

  const routeLabel =
    origin && dests.length
      ? `${origin} → ${dests.join(" → ")}`
      : dests.length
        ? dests.join(" · ")
        : "定制旅行规划";

  const coverTitle = dests.length
    ? `${dests.join(" × ")} · ${req.travel_days > 0 ? `${req.travel_days}日旅途志` : "旅行灵感指南"}`
    : theme.subtitle;

  const metrics = [];
  if (req.travel_date) metrics.push(`出发 ${req.travel_date}`);
  if (req.travel_days > 0) metrics.push(`${req.travel_days} 天`);
  if (req.budget > 0) metrics.push(`预算 ¥${req.budget}`);
  if (msg.scenario_type) metrics.push(SCENARIO_LABELS[msg.scenario_type] || msg.scenario_type);
  const traces = msg.tool_trace || [];
  if (traces.length) {
    const okCount = traces.filter((t) => t.ok).length;
    metrics.push(`实时服务 ${okCount}/${traces.length}`);
  }

  const actionsHtml =
    !msg.streaming && msg.content
      ? `
        <div class="cover-actions">
          <button type="button" class="cover-action-btn" data-board-action="copy">复制方案</button>
          <button type="button" class="cover-action-btn" data-board-action="export">导出 .md</button>
          <button type="button" class="cover-action-btn" data-board-action="print">打印 / PDF</button>
        </div>
      `
      : "";

  const coverHtml = `
    <header class="board-cover">
      <div class="board-cover-art">${renderDestinationSvg(dests, `cover-${msg.id.slice(0, 8)}`)}</div>
      <div class="board-cover-content">
        <div class="cover-top-row">
          <span class="cover-route-badge">${escapeHtml(routeLabel)}</span>
          ${actionsHtml}
        </div>
        <h2 class="cover-title">${escapeHtml(coverTitle)}</h2>
        <div class="cover-metrics">
          ${metrics.map((m) => `<span class="cover-metric-pill">${escapeHtml(m)}</span>`).join("")}
        </div>
      </div>
    </header>
  `;

  // 流式进行中：实时展示进度 + 已提前返回的结构化卡片
  if (msg.streaming) {
    const pendingChips = (msg.pendingTools || []).map(
      (t) => `<div class="live-tool-chip"><span>${escapeHtml(TOOL_LABELS[t.name] || t.name)}</span><span class="pill pill-pine">查询中…</span></div>`
    );
    const doneChips = traces.map(
      (t) => `<div class="live-tool-chip"><span>${escapeHtml(TOOL_LABELS[t.tool] || t.tool)}</span><span class="pill ${t.ok ? "pill-ok" : "pill-err"}">${t.ok ? `${t.duration_ms}ms` : "无数据"}</span></div>`
    );
    const cards = msg.cards || {};
    const earlyCardsHtml = [
      renderWeatherCard(cards.weather),
      renderAlmanacCard(cards.almanac),
      renderTransportSection(cards.transport),
    ]
      .filter(Boolean)
      .join("");

    els.boardContent.innerHTML = `
      ${coverHtml}
      <div class="live-board-placeholder">
        <div class="live-stage-banner">
          <span class="pulse-dot" aria-hidden="true"></span>
          <span>${escapeHtml(msg.stageLabel || "正在并发调研实时旅行数据…")}</span>
        </div>
        ${doneChips.length || pendingChips.length ? `<div class="live-tool-grid">${doneChips.join("")}${pendingChips.join("")}</div>` : ""}
        ${earlyCardsHtml}
      </div>
    `;
    return;
  }

  if (msg.error) {
    els.boardContent.innerHTML = `
      ${coverHtml}
      <div class="board-body">
        <div class="presale-banner" style="border-color:var(--err-border);background:var(--err-bg);color:var(--err-fg);">
          ${escapeHtml(msg.error)}
        </div>
      </div>
    `;
    return;
  }

  const cards = msg.cards || {};
  const timelineDays = extractDayTimelines(msg.content);
  const logisticsCount =
    (cards.transport || []).reduce((n, x) => n + (x.trains?.length || 0), 0) + (cards.hotels || []).length;

  const tabs = [
    { id: "overview", label: "完整总览", count: null },
    ...(timelineDays.length ? [{ id: "timeline", label: "每日时间轴", count: `${timelineDays.length}天` }] : []),
    ...(logisticsCount > 0 || (cards.transport || []).length > 0
      ? [{ id: "logistics", label: "车票与住宿", count: logisticsCount || null }]
      : []),
    { id: "trace", label: "实时调研溯源", count: traces.length || null },
  ];

  if (!tabs.some((t) => t.id === state.boardTab)) {
    state.boardTab = "overview";
  }

  const tabsHtml = `
    <div class="board-tabs-bar" role="tablist">
      ${tabs
        .map(
          (t) => `
            <button type="button" role="tab" class="board-tab ${state.boardTab === t.id ? "is-active" : ""}" data-board-tab="${t.id}" aria-selected="${state.boardTab === t.id ? "true" : "false"}">
              <span>${t.label}</span>
              ${t.count ? `<span class="tab-count">${escapeHtml(t.count)}</span>` : ""}
            </button>
          `
        )
        .join("")}
    </div>
  `;

  let bodyInner = "";
  if (state.boardTab === "overview") {
    const topCards = [renderWeatherCard(cards.weather), renderAlmanacCard(cards.almanac)].filter(Boolean);
    const topGrid = topCards.length ? `<div class="quick-cards-grid">${topCards.join("")}</div>` : "";
    const transportPreview = renderTransportSection(cards.transport);
    const poisPreview = renderPlacesCard("高德实查热门地点", "实时 POI", cards.pois);
    bodyInner = `
      ${topGrid}
      ${transportPreview}
      <article class="editorial-prose">${renderMarkdown(msg.content)}</article>
      ${poisPreview}
    `;
  } else if (state.boardTab === "timeline") {
    bodyInner = renderTimelineView(timelineDays);
  } else if (state.boardTab === "logistics") {
    bodyInner = `
      ${renderTransportSection(cards.transport)}
      ${renderPlacesCard("高德实查酒店与民宿", "实时住宿", cards.hotels)}
      ${renderPlacesCard("高德实查热门地点", "实时 POI", cards.pois)}
    `;
  } else if (state.boardTab === "trace") {
    bodyInner = renderTraceView(msg);
  }

  els.boardContent.innerHTML = `${coverHtml}${tabsHtml}<div class="board-body">${bodyInner}</div>`;
}

/* ---------- Drawer & Status Renderers ---------- */

function renderThreads() {
  if (!state.threads.length) {
    els.threadList.innerHTML = `<div class="almanac-sub">暂无历史会话</div>`;
    return;
  }
  els.threadList.innerHTML = state.threads
    .map((t) => {
      const active = t.id === state.activeThreadId ? "is-active" : "";
      const turns = Math.ceil(t.messages.length / 2);
      return `
        <button type="button" class="thread-btn ${active}" data-select-thread="${escapeHtml(t.id)}">
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(t.title)}</span>
          <span class="pill">${turns} 轮</span>
        </button>
      `;
    })
    .join("");
}

function renderStatus() {
  const st = state.status;
  if (!st) return;

  const ready = Boolean(st.ready);
  const connected = st.mcp.connected_servers;
  const totalTools = st.mcp.total_tools;

  els.setupBanner.classList.toggle("hidden", ready);

  if (!ready) {
    els.topStatusDot.className = "dot dot-warn";
    els.topStatusText.textContent = "待配置模型";
    els.chatModelBadge.textContent = "未配置";
  } else {
    els.topStatusDot.className = connected > 0 ? "dot dot-ok" : "dot dot-muted";
    els.topStatusText.textContent =
      connected > 0 ? `${connected} 实时服务 · ${totalTools} 工具` : `${st.model.chat_model} · 本地模式`;
    els.chatModelBadge.textContent = st.model.chat_model || "就绪";
  }

  els.maxStepsValue.textContent = `${state.maxSteps} 轮`;

  els.modelKvBox.innerHTML = `
    <div class="kv-row"><span class="kv-k">主模型</span><span class="kv-v">${escapeHtml(st.model.chat_model || "未配置")}</span></div>
    <div class="kv-row"><span class="kv-k">主模型端点</span><span class="kv-v">${escapeHtml(st.model.chat_provider || "—")}</span></div>
    <div class="kv-row"><span class="kv-k">推理模型</span><span class="kv-v">${escapeHtml(st.model.reasoning_model || "未单独启用")}</span></div>
    <div class="kv-row"><span class="kv-k">向量模型</span><span class="kv-v">${escapeHtml(st.model.embedding_model || "本地文本匹配")}</span></div>
  `;

  els.mcpSummaryPill.textContent = `${connected} 在线 · ${totalTools} 工具`;
  els.mcpList.innerHTML = st.mcp.servers
    .map((srv) => {
      const clsMap = { connected: "pill-ok", unconfigured: "pill-warn", failed: "pill-err", disabled: "" };
      const err = srv.status === "failed" && srv.error ? `<div class="mcp-row-err">${escapeHtml(srv.error)}</div>` : "";
      const meta = srv.status === "connected" ? `${srv.transport} · ${srv.tools_count} 个工具` : srv.transport;
      return `
        <div class="mcp-row">
          <div class="mcp-row-head">
            <span>${escapeHtml(srv.name)}</span>
            <span class="pill ${clsMap[srv.status] || ""}">${escapeHtml(srv.status_label)}</span>
          </div>
          <div class="mcp-row-meta">${escapeHtml(meta)}</div>
          ${err}
        </div>
      `;
    })
    .join("");

  const kb = st.kb || {};
  els.kbModePill.textContent = kb.mode === "vector" ? "向量语义" : "本地文本";
  const sources = Array.isArray(kb.sources) ? kb.sources : [];
  els.kbSourceList.innerHTML = sources.length
    ? sources.map((s) => `<span class="pill">${escapeHtml(s)}</span>`).join("")
    : `<span class="almanac-sub">暂无攻略文档</span>`;

  syncButtons();
}

/* ---------- Network & SSE Execution ---------- */

async function fetchStatus() {
  try {
    const resp = await fetch("/api/status");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    state.status = await resp.json();
    if (state.status?.defaults?.max_research_steps) {
      const def = Math.min(Math.max(state.status.defaults.max_research_steps, 3), 20);
      state.maxSteps = def;
      els.maxStepsSlider.value = String(def);
    }
    renderStatus();
  } catch (err) {
    els.topStatusDot.className = "dot dot-err";
    els.topStatusText.textContent = "后端未响应";
    showToast(`获取服务状态失败：${err.message}`);
  }
}

async function reloadConfig() {
  els.reloadConfigBtn.disabled = true;
  els.reloadConfigBtn.textContent = "重载中…";
  try {
    const resp = await fetch("/api/reload", { method: "POST" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    state.status = await resp.json();
    renderStatus();
    showToast("已热重载模型配置与 MCP 实时服务");
  } catch (err) {
    showToast(`重载失败：${err.message}`);
  } finally {
    els.reloadConfigBtn.disabled = false;
    els.reloadConfigBtn.textContent = "重载配置与 MCP";
  }
}

async function uploadKnowledgeFiles(fileList) {
  if (!fileList || !fileList.length) return;
  const formData = new FormData();
  for (const f of fileList) formData.append("files", f);
  els.uploadLabel.textContent = "正在导入攻略…";
  try {
    const resp = await fetch("/api/kb/upload", { method: "POST", body: formData });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || `HTTP ${resp.status}`);
    if (state.status) {
      state.status.kb = data.kb;
      renderStatus();
    }
    showToast(`已导入 ${data.result.files} 份文件，新增 ${data.result.chunks} 分块`);
  } catch (err) {
    showToast(`导入失败：${err.message}`);
  } finally {
    els.uploadLabel.textContent = "点击或拖拽上传攻略（TXT / MD / PDF / CSV）";
    els.kbFileInput.value = "";
  }
}

async function sendTripMessage(rawQuery, { freshThread = false } = {}) {
  const query = String(rawQuery || "").trim();
  if (!query || state.isStreaming) return;
  if (!state.status?.ready) {
    openDrawer();
    showToast("请先配置 .env 中的模型密钥并重载配置");
    return;
  }

  let thread = freshThread ? null : getActiveThread();
  if (!thread) {
    thread = {
      id: makeId(),
      title: query.length > 18 ? `${query.slice(0, 18)}…` : query,
      messages: [],
    };
    state.threads.unshift(thread);
    state.activeThreadId = thread.id;
  }

  const userMsg = { id: makeId(), role: "user", content: query };
  const assistantMsg = {
    id: makeId(),
    role: "assistant",
    content: "",
    streaming: true,
    stageLabel: "正在理解出行需求与约束…",
    query_mode: "",
    scenario_type: "",
    trip_request: {},
    r1_strategy: null,
    r1_warning: null,
    research_steps: 0,
    tool_trace: [],
    pendingTools: [],
    cards: {},
    error: null,
    elapsedMs: null,
  };

  thread.messages.push(userMsg, assistantMsg);
  state.focusedMsgId = assistantMsg.id;
  state.boardTab = "overview";
  state.isStreaming = true;

  els.followupInput.value = "";
  setView("studio");
  setMobilePane("board");
  renderThreads();
  renderChatPane();
  renderBoardPane();
  syncButtons();

  const startedAt = performance.now();

  try {
    const resp = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: query,
        thread_id: thread.id,
        max_research_steps: state.maxSteps,
      }),
    });
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const errBody = await resp.json();
        detail = errBody.detail || detail;
      } catch {
        // ignore
      }
      throw new Error(detail);
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    const handleEvent = (eventName, payload) => {
      if (eventName === "stage") {
        assistantMsg.stageLabel = payload.label || assistantMsg.stageLabel;
      } else if (eventName === "planner") {
        assistantMsg.query_mode = payload.query_mode || "";
        assistantMsg.scenario_type = payload.scenario_type || "";
        assistantMsg.trip_request = payload.trip_request || {};
        const dests = assistantMsg.trip_request.destinations || [];
        if (dests.length && thread.messages.length <= 2) {
          thread.title = `${assistantMsg.trip_request.origin ? `${assistantMsg.trip_request.origin}→` : ""}${dests.join("·")}`;
        }
      } else if (eventName === "strategy") {
        assistantMsg.r1_strategy = payload.r1_strategy || null;
        assistantMsg.r1_warning = payload.r1_warning || null;
      } else if (eventName === "tool_start") {
        assistantMsg.research_steps = payload.step || assistantMsg.research_steps;
        assistantMsg.pendingTools = payload.tools || [];
        const names = assistantMsg.pendingTools.map((t) => TOOL_LABELS[t.name] || t.name).slice(0, 3).join("、");
        assistantMsg.stageLabel = names ? `正在并发查询：${names}…` : "正在调度实时服务…";
      } else if (eventName === "tool_result") {
        assistantMsg.pendingTools = [];
        assistantMsg.tool_trace = [...assistantMsg.tool_trace, ...(payload.traces || [])];
      } else if (eventName === "cards") {
        assistantMsg.cards = payload.cards || assistantMsg.cards;
      } else if (eventName === "done") {
        assistantMsg.streaming = false;
        assistantMsg.pendingTools = [];
        assistantMsg.elapsedMs = Math.round(performance.now() - startedAt);
        assistantMsg.content = payload.final_answer || "";
        assistantMsg.query_mode = payload.query_mode || assistantMsg.query_mode;
        assistantMsg.scenario_type = payload.scenario_type || assistantMsg.scenario_type;
        assistantMsg.trip_request = payload.trip_request || assistantMsg.trip_request;
        assistantMsg.research_steps = payload.research_steps ?? assistantMsg.research_steps;
        assistantMsg.r1_strategy = payload.r1_strategy ?? assistantMsg.r1_strategy;
        assistantMsg.r1_warning = payload.r1_warning ?? assistantMsg.r1_warning;
        assistantMsg.tool_trace = payload.tool_trace || assistantMsg.tool_trace;
        assistantMsg.cards = payload.cards || assistantMsg.cards;
      } else if (eventName === "error") {
        assistantMsg.streaming = false;
        assistantMsg.pendingTools = [];
        assistantMsg.elapsedMs = Math.round(performance.now() - startedAt);
        assistantMsg.error = payload.error || "未知规划错误";
      }
      renderChatPane();
      renderBoardPane();
    };

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split("\n\n");
      buffer = frames.pop() || "";

      for (const frame of frames) {
        if (!frame.trim()) continue;
        let eventName = "message";
        const dataLines = [];
        for (const line of frame.split("\n")) {
          if (line.startsWith("event:")) eventName = line.slice(6).trim();
          else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
        }
        if (dataLines.length) {
          handleEvent(eventName, JSON.parse(dataLines.join("\n")));
        }
      }
    }

    if (assistantMsg.streaming) {
      assistantMsg.streaming = false;
      assistantMsg.pendingTools = [];
      assistantMsg.elapsedMs = Math.round(performance.now() - startedAt);
      if (!assistantMsg.content && !assistantMsg.error) {
        assistantMsg.error = "连接中断，未收到完整回复。";
      }
    }
  } catch (err) {
    assistantMsg.streaming = false;
    assistantMsg.pendingTools = [];
    assistantMsg.elapsedMs = Math.round(performance.now() - startedAt);
    assistantMsg.error = `本次规划失败：${err.message}`;
  } finally {
    state.isStreaming = false;
    renderThreads();
    renderChatPane();
    renderBoardPane();
    syncButtons();
  }
}

/* ---------- Event Wiring ---------- */

function bindEvents() {
  els.landingPlannerForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const query = buildQueryFromLandingForm();
    if (!query) {
      els.fieldDest.focus();
      showToast("请先输入目的地，或在下方输入你的旅行想法");
      return;
    }
    sendTripMessage(query, { freshThread: true });
  });

  els.swapCitiesBtn.addEventListener("click", () => {
    const tmp = els.fieldOrigin.value;
    els.fieldOrigin.value = els.fieldDest.value;
    els.fieldDest.value = tmp;
  });

  els.prefChipsRow.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-pref]");
    if (!btn) return;
    const pref = btn.dataset.pref;
    if (state.selectedPrefs.has(pref)) state.selectedPrefs.delete(pref);
    else state.selectedPrefs.add(pref);
    renderPreferences();
  });

  els.freeformInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      els.landingPlannerForm.requestSubmit();
    }
  });

  els.inspirationGrid.addEventListener("click", (e) => {
    const card = e.target.closest("[data-inspiration-idx]");
    if (!card) return;
    const item = INSPIRATIONS[Number(card.dataset.inspirationIdx)];
    if (item) sendTripMessage(item.prompt, { freshThread: true });
  });

  els.followupForm.addEventListener("submit", (e) => {
    e.preventDefault();
    sendTripMessage(els.followupInput.value, { freshThread: false });
  });

  els.followupInput.addEventListener("input", () => {
    els.followupInput.style.height = "auto";
    els.followupInput.style.height = `${Math.min(els.followupInput.scrollHeight, 120)}px`;
    syncButtons();
  });

  els.followupInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      sendTripMessage(els.followupInput.value, { freshThread: false });
    }
  });

  els.refineChips.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-refine-idx]");
    if (!btn) return;
    const item = REFINE_PROMPTS[Number(btn.dataset.refineIdx)];
    if (item) sendTripMessage(item.text, { freshThread: false });
  });

  els.chatMessages.addEventListener("click", (e) => {
    const focusBtn = e.target.closest("[data-focus-msg]");
    if (!focusBtn) return;
    state.focusedMsgId = focusBtn.dataset.focusMsg;
    state.boardTab = "overview";
    renderChatPane();
    renderBoardPane();
    setMobilePane("board");
  });

  els.boardContent.addEventListener("click", async (e) => {
    const tabBtn = e.target.closest("[data-board-tab]");
    if (tabBtn) {
      state.boardTab = tabBtn.dataset.boardTab;
      renderBoardPane();
      return;
    }

    const actionBtn = e.target.closest("[data-board-action]");
    if (!actionBtn) return;
    const msg = getFocusedAssistantMsg();
    if (!msg?.content) return;

    const action = actionBtn.dataset.boardAction;
    if (action === "copy") {
      await navigator.clipboard.writeText(msg.content);
      showToast("已复制完整 Markdown 方案");
    } else if (action === "export") {
      const dests = msg.trip_request?.destinations || [];
      const filename = dests.length ? `山海旅途志-${dests.join("-")}.md` : "山海旅途志.md";
      const blob = new Blob([msg.content], { type: "text/markdown;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
      showToast(`已导出 ${filename}`);
    } else if (action === "print") {
      window.print();
    }
  });

  els.brandHomeBtn.addEventListener("click", () => setView("landing"));
  els.tabLandingBtn.addEventListener("click", () => setView("landing"));
  els.tabStudioBtn.addEventListener("click", () => setView("studio"));
  els.newTripBtn.addEventListener("click", () => {
    setView("landing");
    els.fieldDest.focus();
  });
  els.drawerNewTripBtn.addEventListener("click", () => {
    closeDrawer();
    setView("landing");
    els.fieldDest.focus();
  });

  els.mobileShowChatBtn.addEventListener("click", () => setMobilePane("chat"));
  els.mobileShowBoardBtn.addEventListener("click", () => setMobilePane("board"));

  els.openDrawerBtn.addEventListener("click", openDrawer);
  els.statusChipBtn.addEventListener("click", openDrawer);
  els.setupOpenDrawerBtn.addEventListener("click", openDrawer);
  els.closeDrawerBtn.addEventListener("click", closeDrawer);
  els.drawerBackdrop.addEventListener("click", closeDrawer);
  els.reloadConfigBtn.addEventListener("click", reloadConfig);

  els.maxStepsSlider.addEventListener("input", () => {
    state.maxSteps = Number(els.maxStepsSlider.value);
    els.maxStepsValue.textContent = `${state.maxSteps} 轮`;
  });

  els.threadList.addEventListener("click", (e) => {
    if (state.isStreaming) return;
    const btn = e.target.closest("[data-select-thread]");
    if (!btn) return;
    state.activeThreadId = btn.dataset.selectThread;
    state.focusedMsgId = null;
    state.boardTab = "overview";
    setView("studio");
    renderThreads();
    renderChatPane();
    renderBoardPane();
    closeDrawer();
  });

  els.kbFileInput.addEventListener("change", (e) => uploadKnowledgeFiles(e.target.files));
  els.uploadZone.addEventListener("dragover", (e) => {
    e.preventDefault();
    els.uploadZone.classList.add("is-dragover");
  });
  els.uploadZone.addEventListener("dragleave", () => els.uploadZone.classList.remove("is-dragover"));
  els.uploadZone.addEventListener("drop", (e) => {
    e.preventDefault();
    els.uploadZone.classList.remove("is-dragover");
    uploadKnowledgeFiles(e.dataTransfer?.files);
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && els.settingsDrawer.classList.contains("is-open")) {
      closeDrawer();
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      setView("landing");
      els.fieldDest.focus();
    }
  });
}

// 初始化渲染
els.landingContours.innerHTML = renderLandingContoursSvg();
renderPreferences();
renderInspirations();
renderRefineChips();
renderThreads();
bindEvents();
fetchStatus();
