import { renderCover, renderDestinationSvg, renderLandingContoursSvg } from "./artwork.js";
import { escapeHtml } from "./markdown.js";
import { Thread } from "./session.js";
import { subscribe } from "./stream.js";
import { board, details, reference, sourceCard, aggregate, conflicts, transportText, validTimeline } from "./itinerary.js";

class WorkbenchThread extends Thread {
  accept(run, event, data, id) {
    if (event === "done" && !run.input.retry_source && !validTimeline(data)) {
      return super.accept(run, "error", {
        ...data, code: "INVALID_ITINERARY", error: "行程结构无效，已保留原有内容。",
      }, id);
    }
    return super.accept(run, event, data, id);
  }

  fail(run, data, status) {
    if (status === 410 && !data.code && !run.input.retry_source) {
      data = { ...data, code: "RUN_EXPIRED" };
    }
    super.fail(run, data, status);
  }
}

const PREFERENCES = ["美食寻味", "老人友好", "亲子慢游", "高性价比", "深度人文", "避开人潮"];

const INSPIRATIONS = [
  {
    badge: "周末高铁",
    cityKey: "南京",
    title: "南京 · 金陵两日慢行",
    desc: "逛南京博物院，穿过老门东，在秦淮河畔等一场暮色。",
    origin: "上海", days: 2, budget: 1500, prefs: ["深度人文", "美食寻味"],
    prompt: "想逛南京博物院和老门东，傍晚去秦淮河散步。",
  },
  {
    badge: "湖畔寻味",
    cityKey: "杭州",
    title: "杭州 · 烟雨西湖寻茶",
    desc: "探索西湖环线、灵隐寺避坑动线、茶山村落与杭帮菜推荐。",
    origin: "上海", days: 3, budget: 1500, prefs: ["美食寻味", "避开人潮"],
    prompt: "想走西湖环线，去龙井村喝茶，尝尝杭帮菜。",
  },
  {
    badge: "双城看海",
    cityKey: "青岛",
    title: "青岛 × 大连 · 海岸五日",
    desc: "沿青岛老城漫步，再去大连看海，留足陪长辈休息的时间。",
    origin: "上海", destinations: "青岛，大连", days: 5, budget: 4000, prefs: ["老人友好"],
    prompt: "先逛青岛老城，再去大连看海，途中给长辈留足休息时间。",
  },
  {
    badge: "巴蜀烟火",
    cityKey: "成都",
    title: "西安 → 成都 · 巴蜀三日",
    desc: "大熊猫基地早场攻略、宽窄巷子与茶馆慢生活，附住宿片区对比。",
    origin: "西安", days: 3, budget: 2500, prefs: ["美食寻味"],
    prompt: "想早起看大熊猫，下午逛宽窄巷子和老茶馆。",
  },
];

const REFINE_PROMPTS = [
  { label: "压缩预算", text: "压缩预算" },
  { label: "补充雨天备选", text: "如果遇到下雨或大风，请帮我给每一天补充室内替代路线" },
  { label: "增加地道美食", text: "帮我补充更多当地人常去的早餐、小吃和正餐推荐，避免纯网红排队店" },
  { label: "查返程高铁", text: "请帮我补充查询返程当天的 12306 高铁车次与购票建议" },
];


const els = Object.fromEntries([...document.querySelectorAll("[id]")].map(node => [node.id, node]));
const state = { maxSteps: 10, selectedPrefs: new Set(), threads: [] };
const mobile = matchMedia("(max-width: 900px)");
const wide = matchMedia("(min-width: 1200px)");
const compact = matchMedia("(max-width: 720px)");
let active = null;
let inStudio = false;
let modal = null;
let opener = null;
let detailTrigger = null;

function showToast(text) {
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = text;
  els.toastRegion.appendChild(el);
  setTimeout(() => el.remove(), 2500);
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

function renderPreferences() {
  els.prefChipsRow.innerHTML =
    `<span class="pref-heading">旅行偏好</span>` +
    PREFERENCES.map((pref) => {
      const sel = state.selectedPrefs.has(pref) ? "is-selected" : "";
      return `<button type="button" aria-pressed="${Boolean(sel)}" class="pref-chip ${sel}" data-pref="${escapeHtml(pref)}">${escapeHtml(pref)}</button>`;
    }).join("");
}

function updateConditions() {
  const origin = els.fieldOrigin.value.trim();
  const dest = els.fieldDest.value.trim();
  const days = els.fieldDays.value;
  const budget = els.fieldBudget.value;
  els.conditionSummary.textContent = [
    origin && dest ? `${origin} → ${dest}` : origin ? `${origin}出发` : dest,
    els.fieldDate.value, days && days + " 天", budget && budget + " 元", ...state.selectedPrefs,
  ].filter(Boolean).join(" · ");
  if (els.heroLandscape.dataset.destination !== dest) {
    els.heroLandscape.dataset.destination = dest;
    els.heroLandscape.innerHTML = dest ? renderDestinationSvg(dest, "hero") : renderCover();
  }
}

function expandConditions(open) {
  els.conditionsToggle.setAttribute("aria-expanded", open);
  els.conditionsToggle.textContent = open ? "收起旅行条件" : "展开旅行条件";
  for (const group of [els.tripConditions, els.prefChipsRow]) {
    group.hidden = !open;
    group.inert = !open;
  }
  els.conditionSummary.hidden = open;
  updateConditions();
}

function applyInspiration(item) {
  els.fieldOrigin.value = item.origin;
  els.fieldDest.value = item.destinations || item.cityKey;
  els.fieldDays.value = item.days;
  els.fieldBudget.value = item.budget;
  els.freeformInput.value = item.prompt;
  state.selectedPrefs = new Set(item.prefs);
  renderPreferences();
  expandConditions(true);
  els.freeformInput.focus({ preventScroll: true });
  els.landingPlannerForm.scrollIntoView({ block: "center" });
  showToast("已填入路线，可修改后开始规划");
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
            <span>${escapeHtml(item.origin)}出发 · ${item.days} 天 · ¥${item.budget}</span>
            <span>填入路线 →</span>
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

// Uploads only update the knowledge base. A pending status or reload response
// can still supply model settings without replacing a newer list of guides.
let settingsRequest = 0;
let appliedStatus = 0;
let appliedKnowledge = 0;

function renderStatus(st, request) {
  if (request < appliedStatus) return;
  if (!appliedStatus && !state.stepsEdited && st.defaults?.max_research_steps) {
    state.maxSteps = Math.min(Math.max(st.defaults.max_research_steps, 3), 20);
    els.maxStepsSlider.value = String(state.maxSteps);
  }
  appliedStatus = request;

  const ready = Boolean(st.ready);
  const connected = Number(st.mcp?.connected_servers || 0);
  const totalTools = Number(st.mcp?.total_tools || 0);

  els.setupBanner.classList.toggle("hidden", ready);

  if (!ready) {
    els.topStatusDot.className = "dot dot-warn";
    els.topStatusText.textContent = "待配置模型";

  } else {
    els.topStatusDot.className = connected > 0 ? "dot dot-ok" : "dot dot-muted";
    els.topStatusText.textContent =
      connected > 0 ? `${connected} 在线` : `本地模式`;

  }

  els.maxStepsValue.textContent = `${state.maxSteps} 轮`;

  els.modelKvBox.innerHTML = `
    <div class="kv-row"><span class="kv-k">主模型</span><span class="kv-v">${escapeHtml(st.model?.chat_model || "未配置")}</span></div>
    <div class="kv-row"><span class="kv-k">主模型端点</span><span class="kv-v">${escapeHtml(st.model?.chat_provider || "—")}</span></div>
    <div class="kv-row"><span class="kv-k">推理模型</span><span class="kv-v">${escapeHtml(st.model?.reasoning_model || "未单独启用")}</span></div>
    <div class="kv-row"><span class="kv-k">向量模型</span><span class="kv-v">${escapeHtml(st.model?.embedding_model || "本地文本匹配")}</span></div>
  `;

  els.mcpSummaryPill.textContent = `${connected} 在线 · ${totalTools} 工具`;
  els.mcpList.innerHTML = (st.mcp?.servers || [])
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

  renderKnowledge(st.kb, request);
  sync();
}

function renderKnowledge(kb, request) {
  if (!kb || request < appliedKnowledge) return;
  appliedKnowledge = request;
  els.kbModePill.textContent = kb.mode === "vector" ? "向量语义" : "本地文本";
  const sources = Array.isArray(kb.sources) ? kb.sources : [];
  els.kbSourceList.innerHTML = sources.length
    ? sources.map((s) => `<span class="pill">${escapeHtml(s)}</span>`).join("")
    : `<span class="almanac-sub">暂无攻略文档</span>`;
}

/* ---------- Network & SSE Execution ---------- */

async function fetchStatus() {
  const request = ++settingsRequest;
  try {
    const resp = await fetch("/api/status");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    renderStatus(await resp.json(), request);
  } catch (err) {
    if (request < appliedStatus) return;
    els.topStatusDot.className = "dot dot-err";
    els.topStatusText.textContent = "后端未响应";
    showToast(`获取服务状态失败：${err.message}`);
  }
}

async function reloadConfig() {
  const request = ++settingsRequest;
  els.reloadConfigBtn.disabled = true;
  els.reloadConfigBtn.textContent = "重载中…";
  try {
    const resp = await fetch("/api/reload", { method: "POST" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const status = await resp.json();
    renderStatus(status, request);
    els.drawerFeedback.classList.toggle("is-error", !status.ready);
    els.drawerFeedback.textContent = status.ready ? "配置与服务已重载" : "模型仍未配置，请检查密钥。";
  } catch (err) {
    els.drawerFeedback.classList.add("is-error");
    els.drawerFeedback.textContent = `重载失败，继续使用原配置。 ${err.message}`;
  } finally {
    els.reloadConfigBtn.disabled = false;
    els.reloadConfigBtn.textContent = "重载配置与 MCP";
  }
}

async function uploadKnowledgeFiles(fileList) {
  if (!fileList?.length || els.uploadZone.disabled) return;
  els.landingUploadBtn.disabled = els.uploadZone.disabled = true;
  const feedback = (text, failed = false) => {
    for (const node of [els.landingUploadStatus, els.uploadFeedback]) {
      node.textContent = text;
      node.classList.toggle("is-error", failed);
    }
  };
  feedback("正在导入攻略…");
  const formData = new FormData();
  for (const f of fileList) formData.append("files", f);
  els.uploadLabel.textContent = "正在导入攻略…";
  try {
    const resp = await fetch("/api/kb/upload", { method: "POST", body: formData });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || `HTTP ${resp.status}`);
    // Uploads are serialized. Commit after all status reads started before success,
    // including a reload started while this upload was in flight.
    renderKnowledge(data.kb, ++settingsRequest);
    feedback(`已导入 ${data.result.files} 份文件，新增 ${data.result.chunks} 分块`);
  } catch (err) {
    feedback(`导入失败，请重新选择文件上传。${err.message}`, true);
  } finally {
    els.uploadLabel.textContent = "点击或拖拽上传攻略（TXT / MD / PDF / CSV）";
    els.landingUploadBtn.disabled = els.uploadZone.disabled = false;
    els.kbFileInput.value = "";
  }
}

const panels = { chat: els.chatMessages, board: els.boardScroll, detail: els.detailScroll };
const hide = (node, hidden) => node.classList.toggle("hidden", hidden);

// A day and several activities can cite the same evidence. A retry keeps
// their order, even when the text and height of each reference change.
function sourceButtons(id) {
  return [...els.boardContent.querySelectorAll("[data-source]")].filter(b => b.dataset.source === id);
}

function readingAnchor(panel, pos) {
  if (pos?.source) return sourceButtons(pos.source)[pos.occurrence];
  if (pos?.id) return [...panel.querySelectorAll("[data-anchor]")].find(node => node.dataset.anchor === pos.id);
}

function settingsFromDetail() {
  return modal === els.settingsDrawer && els.detailPane.contains(opener);
}

function remember(boardSource = null, only = null) {
  if (!inStudio || settingsFromDetail()) return;
  for (const [name, panel] of Object.entries(panels)) {
    if (only && only !== name) continue;
    // The drawer changes the space available to the inactive panels.
    if (modal === els.detailPane && name !== "detail") continue;
    if (!panel.clientHeight) continue;
    const top = panel.getBoundingClientRect().top;
    const pageScroll = mobile.matches && panel.scrollHeight <= panel.clientHeight;
    const source = name === "board" ? boardSource?.dataset.source : undefined;
    const edge = pageScroll ? Math.max(0, top) : top;
    const tabs = panel.querySelector(".board-tabs-bar");
    const start = edge + (tabs && panel.scrollTop ? tabs.offsetHeight : 0);
    const anchor = source ? boardSource : [...panel.querySelectorAll("[data-anchor]")].find(node => {
      const rect = node.getBoundingClientRect();
      // A long day contains many stops. Prefer the first visible stop within it.
      return rect.bottom > start && (!node.hasAttribute("data-day") || rect.top >= start ||
        !node.querySelector(".timeline-slot"));
    });
    active.scroll[name] = {
      top: panel.scrollTop, id: anchor?.dataset.anchor,
      source, occurrence: source ? sourceButtons(source).indexOf(anchor) : undefined,
      offset: anchor ? anchor.getBoundingClientRect().top - top : 0,
      page: window.scrollY, pageScroll,
    };
  }
}

function restore() {
  let page = active.scroll[active.pane]?.page || 0;
  for (const [name, panel] of Object.entries(panels)) {
    if (!panel.clientHeight) continue;
    const pos = active.scroll[name];
    const anchor = readingAnchor(panel, pos);
    const delta = anchor ? anchor.getBoundingClientRect().top -
      panel.getBoundingClientRect().top - pos.offset : 0;
    if (name === active.pane && pos?.pageScroll) page += delta;
    panel.scrollTop = anchor ? panel.scrollTop + delta : pos?.top || 0;
  }
  if (mobile.matches) window.scrollTo(0, page);
  revealDay(els.boardContent.querySelector('[data-select-day][aria-selected="true"]'));
}

function sync() {
  if (!inStudio) return;
  const { run, busy, resetting, draft } = active;
  const blocked = busy || !!run?.interrupted;
  const error = active.notice || (run?.code && `${run.status}（${run.code}）`);
  els.studioView.dataset.errorCode = run?.code || "";
  const status = resetting ? "正在重置…" : error ? "" : run?.status || "";
  els.studioView.dataset.state = active.state;
  els.studioView.dataset.runState = busy ? "loading" : run?.interrupted ? "interrupted" :
    run?.code ? "error" : run?.terminal ? "done" : "idle";
  els.boardContent.setAttribute("aria-busy", busy);
  els.followupForm.setAttribute("aria-busy", busy);
  els.detailContent.setAttribute("aria-busy", busy);
  els.followupSendBtn.disabled = blocked || !draft.trim();
  for (const button of els.refineChips.children) button.disabled = blocked;
  if (els.followupInput.value !== draft) els.followupInput.value = draft;
  for (const panel of [els.chatFeedback, els.boardFeedback, els.detailFeedback]) {
    hide(panel, modal === els.detailPane ? panel !== els.detailFeedback :
      panel !== (mobile.matches && active.pane === "board" ? els.boardFeedback : els.chatFeedback));
    const live = panel.querySelector('[role="status"]');
    const alert = panel.querySelector('[role="alert"]');
    if (live.textContent !== status) live.textContent = status;
    if (alert.textContent !== (error || "")) alert.textContent = error || "";
    hide(panel.querySelector("[data-resume]"), !run?.interrupted);
    hide(panel.querySelector("[data-settings]"), active.state !== "unconfigured");
  }
  for (const button of els.detailContent.querySelectorAll("[data-retry]")) {
    const item = active.result.sources.items.find(i => i.evidence_id === button.dataset.retry);
    button.disabled = blocked;
    hide(button, !active.canRetry(item));
  }
  const log = run?.log.map(e =>
    [e.seq, e.label, e.tools?.join("、"), e.warning].filter(Boolean).join(" · ")).join(" / ") || "暂无日志";
  if (els.traceLog.textContent !== log) els.traceLog.textContent = log;
  els.trace.querySelector("summary").setAttribute("aria-expanded", els.trace.open);
}

function wantsDetails() {
  return inStudio && active.expanded.has("detail");
}

function access() {
  const visible = wantsDetails() && (wide.matches || modal === els.detailPane);
  els.studioView.dataset.detailsOpen = String(visible);
  hide(els.detailPane, !visible);
  document.querySelector(".topbar").inert = !!modal;
  els.landingView.inert = !!modal || inStudio;
  els.studioView.inert = modal === els.settingsDrawer || !inStudio;
  document.querySelector(".mobile-pane-bar").inert = !!modal;
  els.chatPane.inert = !!modal || (mobile.matches && active?.pane !== "chat");
  els.boardPane.inert = !!modal || (mobile.matches && active?.pane !== "board");
  els.detailPane.inert = !visible || modal === els.settingsDrawer;
  els.settingsDrawer.inert = modal !== els.settingsDrawer;
  els.settingsDrawer.setAttribute("aria-hidden", els.settingsDrawer.inert);
  els.detailsBtn.setAttribute("aria-expanded", visible);
  detailTrigger?.setAttribute("aria-expanded", visible);
  hide(els.drawerBackdrop, !modal);
  sync();
}

function setDialog(panel, trigger) {
  modal?.classList.remove("is-open");
  opener?.setAttribute("aria-expanded", "false");
  modal = panel;
  opener = trigger;
  modal?.classList.add("is-open");
  opener?.setAttribute("aria-expanded", "true");
  access();
}

function closeDetails() {
  const trigger = detailTrigger;
  remember(null, "detail");
  active.expanded.delete("detail");
  setDialog(null, null);
  detailTrigger = null;
  restore();
  const target = trigger?.getClientRects().length ? trigger : els.detailsBtn;
  // A new plan clears the old scroll position. Reveal its replacement trigger.
  target.focus({ preventScroll: !!active.scroll.board });
}

function closeDialog(returnFocus = true) {
  if (!modal) return;
  if (modal === els.detailPane && returnFocus) return closeDetails();
  const trigger = opener;
  const fromDetail = settingsFromDetail();
  if (returnFocus && wantsDetails() && !active.resetting && (!wide.matches || fromDetail)) {
    setDialog(wide.matches ? null : els.detailPane, wide.matches ? null : detailTrigger);
    restore();
    const target = fromDetail && trigger.getClientRects().length ? trigger : els.detailScroll;
    target.focus({ preventScroll: true });
    return;
  }
  setDialog(null, null);
  if (returnFocus) {
    const target = trigger?.getClientRects().length && !trigger.closest("[inert]") ? trigger : els.openDrawerBtn;
    target.focus({ preventScroll: true });
  }
}

function openDialog(panel, trigger) {
  // Keep the board's source button and reading anchor while settings takes over.
  if (modal === els.detailPane) remember();
  if (panel === els.settingsDrawer) renderThreads();
  setDialog(panel, trigger);
  if (panel === els.settingsDrawer) panel.querySelector(".drawer-body").scrollTop = 0;
  panel.querySelector("button").focus({ preventScroll: true });
}

function layout() {
  const { pane } = active;
  els.studioView.dataset.mobilePane = pane;
  for (const [name, button] of [["chat", els.mobileShowChatBtn], ["board", els.mobileShowBoardBtn]]) {
    button.classList.toggle("is-active", name === pane);
    button.setAttribute("aria-pressed", name === pane);
  }
  const detail = els.detailPane;
  detail.classList.toggle("drawer", !wide.matches);
  detail.setAttribute("role", wide.matches ? "complementary" : "dialog");
  if (wide.matches) detail.removeAttribute("aria-modal");
  else detail.setAttribute("aria-modal", "true");
  access();
}

function renderThreads() {
  const focusedId = document.activeElement?.dataset.selectThread;
  els.threadList.replaceChildren();
  for (const t of state.threads) {
    const button = document.createElement("button");
    button.className = "thread-btn";
    button.classList.toggle("is-active", t === active);
    button.setAttribute("aria-current", String(t === active));
    button.dataset.selectThread = t.id;
    button.textContent = t.title + (t.busy ? " · 进行中" : t.run?.interrupted ? " · 已中断" : "");
    button.onclick = () => showStudio(t);
    els.threadList.append(button);
    if (t.id === focusedId) button.focus({ preventScroll: true });
  }
  els.resetThreadBtn.disabled = !active || active.resetting;
}

function appendMessages() {
  for (const [index, message] of active.messages.entries()) {
    if (index < els.chatMessages.childElementCount) continue;
    const node = document.createElement("div");
    node.dataset.anchor = "message-" + index;
    if (message.user) {
      node.className = "msg-user-wrap";
      const bubble = document.createElement("div");
      bubble.className = "msg-user-bubble";
      bubble.textContent = message.text;
      node.append(bubble);
    } else {
      node.className = "msg-ai-card";
      const plan = message.result.itinerary;
      if (plan) {
        const summary = document.createElement("summary");
        summary.textContent = plan.day_count + " 天行程 · 查看规划原文";
        const detail = document.createElement("details");
        const key = "answer-" + index;
        detail.open = active.expanded.has(key);
        summary.setAttribute("aria-expanded", detail.open);
        const owner = active;
        detail.ontoggle = () => {
          if (!detail.isConnected) return;
          summary.setAttribute("aria-expanded", detail.open);
          if (detail.open) owner.expanded.add(key);
          else owner.expanded.delete(key);
        };
        detail.append(summary);
        const text = document.createElement("div");
        text.innerHTML = escapeHtml(message.text).replace(/\n/g, "<br>");
        detail.append(text);
        node.append(detail);
      } else node.textContent = message.text;
    }
    els.chatMessages.append(node);
  }
}

function renderResult(anchor = active.scroll.board) {
  els.boardContent.innerHTML = board(active);
  els.detailContent.innerHTML = details(active);
  const buttons = anchor?.source ? sourceButtons(anchor.source) : [];
  detailTrigger = wantsDetails() ? buttons[anchor?.occurrence] || buttons[0] || els.detailsBtn : null;
  if (modal === els.detailPane) opener = detailTrigger;
  detailTrigger?.setAttribute("aria-expanded", els.detailsBtn.getAttribute("aria-expanded"));
  els.studioView.dataset.resultVersion = active.result?.result_version || "";
}

function refreshResult() {
  // Thread.accept has already cleared the old reading anchors. The old DOM
  // still identifies which of several links to the same source opened the pane.
  const source = detailTrigger?.dataset.source;
  const occurrence = source ? sourceButtons(source).indexOf(detailTrigger) : -1;
  const focused = document.activeElement;
  const replacingFocus = els.detailContent.contains(focused);
  const evidenceId = focused.closest("[data-evidence-id]")?.dataset.evidenceId;
  renderResult({ source, occurrence });
  els.boardScroll.scrollTop = els.detailScroll.scrollTop = 0;
  if (replacingFocus && !els.detailPane.inert) {
    const card = evidenceId && evidenceCard(evidenceId);
    card?.scrollIntoView({ block: "nearest" });
    (card || els.closeDetailsBtn).focus({ preventScroll: true });
  }
}

function refreshEvidence(oldSources, id) {
  const focused = document.activeElement.closest("[data-evidence-id]");
  const focusedLink = document.activeElement.closest("[data-source]");
  const triggerRef = detailTrigger?.closest("[data-ref]");
  const prior = active.scroll.board;
  remember(focusedLink || (triggerRef ? detailTrigger : null) ||
    (prior?.source ? readingAnchor(els.boardScroll, prior) : null));
  const { sources } = active.result;
  const changed = new Set([id]);
  for (const c of [...oldSources.conflicts, ...sources.conflicts]) {
    if (c.values.some(v => v.evidence_id === id)) c.values.forEach(v => changed.add(v.evidence_id));
  }
  for (const ref of els.boardContent.querySelectorAll("[data-ref]")) {
    if (changed.has(ref.dataset.ref)) ref.innerHTML = reference(ref.dataset.ref, sources);
  }
  // Keep the reference containers intact so focus and the reading anchor survive.
  for (const day of els.boardContent.querySelectorAll("[data-day]")) {
    const legs = active.result.itinerary.days[Number(day.dataset.day) - 1].transport;
    day.querySelectorAll('[data-slot="交通"]').forEach((slot, index) => {
      const leg = legs[index];
      if (!leg.evidence_ids?.includes(id)) return;
      const { title, description } = transportText(leg, sources);
      slot.querySelector("strong").textContent = title;
      slot.querySelector("[data-slot-description]").textContent = description ?? "";
    });
  }
  const pos = active.scroll.board;
  if (triggerRef) {
    detailTrigger = triggerRef.querySelector("[data-source]");
    detailTrigger?.setAttribute("aria-expanded", els.detailsBtn.getAttribute("aria-expanded"));
    if (modal === els.detailPane) opener = detailTrigger;
  }
  for (const card of els.detailContent.querySelectorAll("[data-evidence-id]")) {
    const key = card.dataset.evidenceId;
    if (changed.has(key)) card.outerHTML = sourceCard(active, sources.items.find(i => i.evidence_id === key));
  }
  for (const el of els.studioView.querySelectorAll("[data-aggregate]")) el.innerHTML = aggregate(sources);
  els.detailContent.querySelector("[data-conflicts]").innerHTML = conflicts(sources);
  els.studioView.dataset.resultVersion = active.result.result_version;
  restore();
  // Restore only the card that still held focus when the response arrived.
  if (focused && !focused.isConnected) {
    evidenceCard(focused.dataset.evidenceId)?.focus({ preventScroll: true });
  } else if (focusedLink && !focusedLink.isConnected) {
    // Escape may have returned to the timeline before the retry completed.
    readingAnchor(els.boardScroll, pos)?.focus({ preventScroll: true });
  }
}

function showStudio(thread) {
  closeDialog(false);
  remember();
  active = thread;
  inStudio = true;
  hide(els.landingView, true);
  hide(els.studioView, false);
  hide(els.viewSwitcher, false);
  els.tabStudioBtn.setAttribute("aria-current", "page");
  els.tabLandingBtn.removeAttribute("aria-current");
  els.tabStudioBtn.classList.add("is-active");
  els.tabLandingBtn.classList.remove("is-active");
  els.studioView.dataset.threadId = thread.id;
  els.chatMessages.replaceChildren();
  appendMessages();
  renderResult();
  els.trace.open = active.expanded.has("trace");
  if (wantsDetails() && !wide.matches) setDialog(els.detailPane, detailTrigger);
  layout();
  restore();
  const target = modal ? els.detailScroll : mobile.matches && active.pane === "board" ? els.boardScroll : els.followupInput;
  target.focus({ preventScroll: true });
}

function home(clear = false) {
  closeDialog(false);
  remember();
  inStudio = false;
  hide(els.landingView, false);
  hide(els.studioView, true);
  els.tabLandingBtn.setAttribute("aria-current", "page");
  els.tabStudioBtn.removeAttribute("aria-current");
  els.tabStudioBtn.classList.remove("is-active");
  els.tabLandingBtn.classList.add("is-active");
  access();
  if (clear) {
    els.landingPlannerForm.reset();
    state.selectedPrefs.clear();
    renderPreferences();
    expandConditions(false);
  }
  els.freeformInput.focus();
}

function listen(thread, run) {
  const previous = thread.result;
  subscribe(thread, run, () => {
    if (active !== thread || !inStudio || thread.run !== run) return;
    if (run.terminal && thread.result !== previous) {
      if (run.input.retry_source) refreshEvidence(previous.sources, run.input.retry_source.evidence_id);
      else {
        const atEnd = els.chatMessages.scrollHeight - els.chatMessages.clientHeight - els.chatMessages.scrollTop < 24;
        appendMessages();
        if (atEnd) els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
        refreshResult();
      }
    }
    sync();
  });
}

function send(message, fresh = false, evidenceId) {
  const thread = fresh ? new WorkbenchThread() : active;
  const priorDraft = thread.draft;
  const run = thread.start(message, state.maxSteps, evidenceId);
  if (!run) return;
  if (!fresh && priorDraft && message !== priorDraft) thread.draft = priorDraft;
  if (fresh) {
    state.threads.unshift(thread);
    showStudio(thread);
  } else if (!evidenceId) {
    appendMessages();
    els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
  }
  listen(thread, run);
}

async function resetThread(thread) {
  if (!thread || !thread.beginReset()) return;
  closeDialog();
  sync();
  try {
    const response = await fetch("/api/threads/reset", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ thread_id: thread.id }),
    });
    if (!response.ok || !(await response.json()).ok) throw Error();
    const clean = new WorkbenchThread(thread.id, thread.generation);
    state.threads[state.threads.indexOf(thread)] = clean;
    if (active === thread) {
      if (inStudio && modal !== els.settingsDrawer) showStudio(clean);
      else {
        active = clean;
        els.chatMessages.replaceChildren();
        renderResult();
        els.trace.open = false;
        // Apply the new thread's pane while settings still owns focus.
        layout();
      }
    }
  } catch {
    thread.resetting = false;
    thread.notice = "重置未确认，请在设置中重新重置。";
    if (active === thread) sync();
  }
  if (modal === els.settingsDrawer) renderThreads();
}
function switchPane(name) {
  remember();
  active.pane = name;
  layout();
  restore();
}

function evidenceCard(id) {
  return [...els.detailContent.querySelectorAll("[data-evidence-id]")]
    .find(el => el.dataset.evidenceId === id);
}

function showDetails(button, evidenceId) {
  remember(button);
  detailTrigger?.setAttribute("aria-expanded", "false");
  detailTrigger = button;
  active.expanded.add("detail");
  active.pane = "board";
  layout();
  if (!wide.matches) openDialog(els.detailPane, button);
  restore();
  const card = evidenceId && evidenceCard(evidenceId);
  if (card) {
    card.scrollIntoView({ block: "nearest" });
    card.focus({ preventScroll: true });
  } else {
    els.detailScroll.focus({ preventScroll: true });
  }
}

function revealDay(button) {
  if (!button || !button.clientWidth) return;
  const bar = button.parentElement;
  const left = button.getBoundingClientRect().left - bar.getBoundingClientRect().left;
  if (left < 4) bar.scrollLeft += left - 4;
  else if (left + button.offsetWidth > bar.clientWidth - 4) {
    bar.scrollLeft += left + button.offsetWidth - bar.clientWidth + 4;
  }
}

function selectDay(button) {
  active.selectedDay = Number(button.dataset.selectDay);
  for (const option of els.boardContent.querySelectorAll("[data-select-day]")) {
    option.setAttribute("aria-selected", option === button);
    option.tabIndex = option === button ? 0 : -1;
    option.classList.toggle("is-active", option === button);
  }
  revealDay(button);
  button.focus({ preventScroll: true });
  const day = document.getElementById("day-" + active.selectedDay);
  day.scrollIntoView({ block: "start" });
  els.boardScroll.scrollTop -= button.parentElement.offsetHeight;
  if (mobile.matches && els.boardScroll.scrollHeight <= els.boardScroll.clientHeight) {
    window.scrollBy(0, -button.parentElement.offsetHeight);
  }
}

async function boardAction(action) {
  if (action === "print") return window.print();
  const text = active.result?.final_answer || els.boardContent.innerText;
  if (action === "copy") {
    try {
      await navigator.clipboard.writeText(text);
      showToast("已复制方案");
    } catch { showToast("无法访问剪贴板，请手动复制。"); }
  } else if (action === "export") {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([text], { type: "text/markdown;charset=utf-8" }));
    link.download = "山海旅途志.md";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
}

let printing = false;
let printFocus = null;
window.addEventListener("beforeprint", () => {
  if (!inStudio || printing) return;
  printing = true;
  remember();
  printFocus = document.activeElement;
  els.studioView.dataset.mobilePane = "board";
  els.boardScroll.append(els.detailContent);
  for (const panel of [els.boardPane, els.detailPane]) {
    for (const node of panel.querySelectorAll(".board-head, .run-feedback, [data-retry]")) {
      if (!node.classList.contains("hidden")) {
        node.dataset.printHidden = "";
        hide(node, true);
      }
    }
  }
  hide(els.detailPane, true);
});
window.addEventListener("afterprint", () => {
  if (!printing) return;
  printing = false;
  els.detailScroll.prepend(els.detailContent);
  for (const node of document.querySelectorAll("[data-print-hidden]")) {
    hide(node, false);
    delete node.dataset.printHidden;
  }
  layout();
  restore();
  printFocus?.focus({ preventScroll: true });
  printFocus = null;
});

function handleKeys(event) {
  const { key, target } = event;
  if (event.isComposing || event.keyCode === 229 || composing) return;
  if (modal) {
    if (key === "Escape") closeDialog();
    if (key !== "Tab" || !modal) return;
    const focusable = [...modal.querySelectorAll("button:enabled, a[href], input:enabled, summary, [tabindex='0']")]
      .filter(el => el.getClientRects().length);
    // A source card (tabindex=-1) is a valid starting point between tab stops.
    // Keep native navigation inside the dialog and wrap only at its edges.
    const direction = event.shiftKey ? Node.DOCUMENT_POSITION_PRECEDING : Node.DOCUMENT_POSITION_FOLLOWING;
    if (modal.contains(target) && focusable.some(el => target.compareDocumentPosition(el) & direction)) return;
    event.preventDefault();
    focusable.at(event.shiftKey ? -1 : 0)?.focus();
    return;
  }
  if (key === "Escape" && wantsDetails()) {
    closeDetails();
  } else if ((event.ctrlKey || event.metaKey) && key.toLowerCase() === "k") {
    event.preventDefault();
    home(true);
  } else if (target.matches("[data-select-day]")) {
    const options = [...target.parentElement.children];
    const i = options.indexOf(target);
    const next = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: options.length - 1 }[key];
    if (Number.isInteger(next)) {
      event.preventDefault();
      selectDay(options[(next + options.length) % options.length]);
    }
  } else if (target.matches("textarea") && key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    target.form.requestSubmit();
  }
}

let composing = false;
document.addEventListener("compositionstart", () => { composing = true; });
document.addEventListener("compositionend", () => { composing = false; });
document.addEventListener("keydown", handleKeys);
els.landingPlannerForm.onsubmit = event => {
  event.preventDefault();
  if (composing || inStudio) return;
  const query = buildQueryFromLandingForm();
  if (query) send(query, true);
  else {
    showToast("请填写旅行条件或描述你的计划。");
    els.freeformInput.focus();
  }
};
els.followupForm.onsubmit = event => {
  event.preventDefault();
  if (!composing) send(els.followupInput.value);
};
els.followupInput.oninput = () => {
  active.draft = els.followupInput.value;
  sync();
};
els.conditionsToggle.onclick = () => expandConditions(els.tripConditions.hidden);
els.tripConditions.oninput = updateConditions;
// Native validation must be able to focus an invalid field even when collapsed.
els.tripConditions.addEventListener("invalid", () => expandConditions(true), true);
els.swapCitiesBtn.onclick = () => {
  [els.fieldOrigin.value, els.fieldDest.value] = [els.fieldDest.value, els.fieldOrigin.value];
  updateConditions();
};
els.brandHomeBtn.onclick = els.tabLandingBtn.onclick = () => home();
els.newTripBtn.onclick = els.drawerNewTripBtn.onclick = () => home(true);
els.tabStudioBtn.onclick = () => showStudio(active);
els.mobileShowChatBtn.onclick = () => switchPane("chat");
els.mobileShowBoardBtn.onclick = () => switchPane("board");
els.resetThreadBtn.onclick = () => {
  if (confirm("清除当前会话的行程和对话？")) resetThread(active);
};
els.trace.ontoggle = () => {
  if (!active) return;
  if (els.trace.open) active.expanded.add("trace");
  else active.expanded.delete("trace");
  els.trace.querySelector("summary").setAttribute("aria-expanded", els.trace.open);
};
els.drawerBackdrop.onclick = els.closeDrawerBtn.onclick = () => closeDialog();
els.closeDetailsBtn.onclick = closeDetails;
for (const trigger of [els.sessionsBtn, els.openDrawerBtn, els.statusChipBtn, els.setupOpenDrawerBtn]) {
  trigger.onclick = () => openDialog(els.settingsDrawer, trigger);
}
els.detailsBtn.onclick = () => wantsDetails() ? closeDetails() : showDetails(els.detailsBtn);
document.addEventListener("click", event => {
  const button = event.target.closest("button");
  if (!button || button.disabled) return;
  const data = button.dataset;
  if (data.pref) {
    const was = state.selectedPrefs.has(data.pref);
    if (was) state.selectedPrefs.delete(data.pref);
    else state.selectedPrefs.add(data.pref);
    button.classList.toggle("is-selected", !was);
    button.setAttribute("aria-pressed", !was);
    updateConditions();
  }
  if (data.inspirationIdx !== undefined && !inStudio) applyInspiration(INSPIRATIONS[data.inspirationIdx]);
  if (data.refineIdx !== undefined) send(REFINE_PROMPTS[data.refineIdx].text);
  if (data.settings !== undefined) openDialog(els.settingsDrawer, button);
  if (data.resume !== undefined && active.run?.interrupted) {
    const panel = button.closest(".run-feedback");
    const target = panel === els.detailFeedback ? els.detailScroll :
      panel === els.boardFeedback ? els.boardScroll : els.followupInput;
    target.focus({ preventScroll: true });
    listen(active, active.run);
  }
  if (data.retry) {
    // Keep a stable keyboard starting point while the action is disabled.
    button.closest("[data-evidence-id]")?.focus({ preventScroll: true });
    send("", false, data.retry);
  }
  if (data.selectDay) selectDay(button);
  if (data.source) showDetails(button, data.source);
  if (data.boardAction) boardAction(data.boardAction);
});
els.reloadConfigBtn.onclick = reloadConfig;
els.maxStepsSlider.oninput = () => {
  state.stepsEdited = true;
  state.maxSteps = Number(els.maxStepsSlider.value);
  els.maxStepsValue.textContent = state.maxSteps + " 轮";
};
els.landingUploadBtn.onclick = els.uploadZone.onclick = () => els.kbFileInput.click();
els.kbFileInput.onchange = () => uploadKnowledgeFiles(els.kbFileInput.files);
els.uploadZone.ondragover = event => {
  event.preventDefault();
  els.uploadZone.classList.add("is-dragover");
};
els.uploadZone.ondragleave = () => els.uploadZone.classList.remove("is-dragover");
els.uploadZone.ondrop = event => {
  event.preventDefault();
  els.uploadZone.classList.remove("is-dragover");
  uploadKnowledgeFiles(event.dataTransfer?.files);
};

// Capture positions while the old width is still in use. A media query change
// fires after reflow, when offsets and even the visible columns have changed.
for (const [name, panel] of Object.entries(panels)) {
  panel.addEventListener("scroll", () => {
    if (printing || matchMedia("print").matches) return;
    const source = name === "board" && detailTrigger?.matches("[data-source]") &&
      els.detailPane.contains(document.activeElement) ? detailTrigger : null;
    remember(source, name);
  });
}

function updateLayout() {
  if (!inStudio || printing || matchMedia("print").matches) return;
  const detail = els.detailPane;
  const focus = document.activeElement;
  if (wide.matches && modal === detail) {
    detail.classList.remove("is-open");
    opener?.setAttribute("aria-expanded", "false");
    modal = opener = null;
  } else if (!wide.matches && !modal && wantsDetails()) {
    active.pane = "board";
    if (!detailTrigger?.isConnected) detailTrigger = els.detailsBtn;
    modal = detail;
    opener = detailTrigger;
    opener.setAttribute("aria-expanded", "true");
    detail.classList.add("is-open");
  }
  layout();
  restore();
  if (focus !== document.body && focus.getClientRects().length && !focus.closest("[inert]") &&
      document.activeElement !== focus) focus.focus({ preventScroll: true });
  if (modal && !modal.contains(document.activeElement)) {
    modal.querySelector("button:enabled")?.focus({ preventScroll: true });
  } else if (!modal && (focus === document.body || !focus.getClientRects().length || focus.closest("[inert]"))) {
    const target = wide.matches && detailTrigger ? els.detailScroll : panels[active.pane];
    target.focus({ preventScroll: true });
  }
}
for (const media of [mobile, wide]) media.addEventListener("change", updateLayout);

// Wrapping can move a stop even if both viewport widths use the same layout.
window.addEventListener("resize", () => {
  if (inStudio && !printing && !matchMedia("print").matches) restore();
});

function fitHeader() {
  hide(els.statusChipBtn, compact.matches);
}
compact.addEventListener("change", fitHeader);
fitHeader();
expandConditions(false);
els.landingContours.innerHTML = renderLandingContoursSvg();
renderPreferences();
renderInspirations();
renderRefineChips();
access();
fetchStatus();
