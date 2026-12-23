import { WorkbenchThread } from "./session.js?v=75a0f7ca78";
import { subscribe } from "./stream.js";
import { board, details, reference, sourceCard, aggregate, conflicts, transportText } from "./itinerary.js?v=fde06ad7f8";
import { escapeHtml } from "./escape.js";
import { icon } from "./icons.js?v=4d743eb4c0";
import { connectServices } from "./services.js?v=b5e9c07c80";
import { setupPlanner, REFINE_PROMPTS } from "./planner.js?v=35373212dd";

const els = Object.fromEntries([...document.querySelectorAll("[id]")].map(node => [node.id, node]));
const state = { maxSteps: 10, threads: [] };
const mobile = matchMedia("(max-width: 900px)");
const wide = matchMedia("(min-width: 1200px)");
for (const node of document.querySelectorAll("[data-icon]")) {
  node.insertAdjacentHTML("afterbegin", icon(node.dataset.icon));
}
for (const node of document.querySelectorAll(".run-feedback")) {
  node.append(els.feedback.content.cloneNode(true));
}
const planner = setupPlanner(els, showToast);
let active = null;
let inStudio = false;
let modal = null;
let opener = null;
let detailTrigger = null;

function showToast(text) {
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = text;
  els.toastRegion.replaceChildren(el);
  setTimeout(() => el.remove(), 2500);
}

const panels = { chat: els.chatMessages, board: els.boardScroll, detail: els.detailScroll };
const chatHidden = () => mobile.matches ? active?.pane !== "chat" : active?.chatCollapsed;
const overlayOpen = () => modal === els.settingsDrawer || modal === els.historyView;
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
  const status = resetting ? "正在重置…" : error ? "" : busy && run.log.length ?
    `进度 ${run.log.length} · ${run.status}` : run?.status || "";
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
      panel !== (chatHidden() ? els.boardFeedback : els.chatFeedback));
    const live = panel.querySelector('[role="status"]');
    const alert = panel.querySelector('[role="alert"]');
    if (live.textContent !== status) live.textContent = status;
    if (alert.textContent !== (error || "")) alert.textContent = error || "";
    hide(panel.querySelector("[data-resume]"), !run?.interrupted);
    hide(panel.querySelector("[data-revise]"), !run?.code || active.state === "unconfigured" || !!run.input.retry_source || resetting);
    hide(panel.querySelector("[data-settings]"), active.state !== "unconfigured");
  }
  for (const button of els.detailContent.querySelectorAll("[data-retry]")) {
    const item = active.result.sources.items.find(i => i.evidence_id === button.dataset.retry);
    button.disabled = blocked;
    hide(button, !active.canRetry(item));
  }
  const empty = els.boardContent.querySelector(".empty-plan");
  if (empty) {
    empty.querySelector("h2").textContent = busy ? status : error ? "暂时无法生成行程" :
      run?.interrupted ? "等待恢复连接" : "每日行程";
    empty.querySelector("p").textContent = busy ? active.title :
      run?.interrupted ? "已保留进度，恢复后将继续接收本次规划。" :
      active.state === "unconfigured" ? "请打开设置，配置模型并重载服务后再试。" :
      error ? "可在 AI 对话中修改需求后重试。" : "在 AI 对话中输入旅行需求，开始规划。";
  }
  const log = run?.log.map(e => [
    e.seq, e.label, e.tools?.join("、"), e.cards && e.cards + " 类资料", e.warning,
  ].filter(Boolean).join(" · ")).join("\n") || "暂无调研记录";
  const traces = (Array.isArray(active.result?.tool_trace) ? active.result.tool_trace : []).map(t => [t.tool, t.status].filter(Boolean).join(" · "));
  const trace = [log, active.result?.r1_warning, ...traces].filter(Boolean).join("\n");
  if (els.traceLog.textContent !== trace) els.traceLog.textContent = trace;
  els.trace.querySelector("summary").setAttribute("aria-expanded", els.trace.open);
}

function wantsDetails() {
  return inStudio && active.expanded.has("detail");
}

function access() {
  const visible = wantsDetails() && (wide.matches || modal === els.detailPane);
  els.tabStudioBtn.setAttribute("aria-current", inStudio ? "page" : "false");
  els.newTripBtn.setAttribute("aria-current", inStudio ? "false" : "page");
  els.studioView.dataset.detailsOpen = String(visible);
  hide(els.detailPane, !visible);
  document.querySelector(".topbar").inert = !!modal;
  els.landingView.inert = !!modal || inStudio;
  els.studioView.inert = overlayOpen() || !inStudio;
  document.querySelector(".mobile-pane-bar").inert = !!modal;
  els.studioView.dataset.chatHidden = String(!!chatHidden());
  els.toggleChat.setAttribute("aria-expanded", !chatHidden());
  els.chatPane.inert = !!modal || !!chatHidden();
  els.boardPane.inert = !!modal || (mobile.matches && active?.pane !== "board");
  els.detailPane.inert = !visible || overlayOpen();
  for (const view of [els.historyView, els.settingsDrawer]) {
    view.inert = modal !== view;
    view.setAttribute("aria-hidden", view.inert);
  }
  document.body.classList.toggle("locked", inStudio || !!modal);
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
  if (panel === els.historyView) renderThreads();
  setDialog(panel, trigger);
  if (overlayOpen()) panel.querySelector(".drawer-body").scrollTop = 0;
  panel.querySelector("button").focus({ preventScroll: true });
}

function layout() {
  const { pane } = active;
  els.studioView.dataset.mobilePane = pane;
  for (const [name, button] of [["chat", els.talkBtn], ["board", els.readBtn]]) {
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
  if (!state.threads.length) els.threadList.textContent = "暂无行程，从一次新规划开始吧。";
  for (const t of state.threads) {
    const button = document.createElement("button");
    button.className = "thread-btn";
    button.classList.toggle("is-active", t === active);
    button.setAttribute("aria-current", String(t === active));
    button.dataset.selectThread = t.id;
    const destination = [t.result?.trip_request?.destinations].flat().filter(Boolean).join(" → ");
    const status = t.resetting ? " · 重置中" : t.busy ? " · 进行中" : t.run?.interrupted ? " · 已中断" : "";
    const caption = escapeHtml(t.title) + status;
    const content = destination ? `<strong>${escapeHtml(destination)}</strong><small>${caption}</small>` :
      `<strong>${caption}</strong>`;
    button.innerHTML = `${icon("pin")}<span>${content}</span>`;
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
        const resultLabel = document.createElement("strong");
        resultLabel.textContent = index > 1 ? "行程已更新" : "行程已生成";
        node.append(resultLabel);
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
  const replacingBoardFocus = els.boardContent.contains(focused);
  const replacingFocus = els.detailContent.contains(focused);
  const evidenceId = focused.closest("[data-evidence-id]")?.dataset.evidenceId;
  renderResult({ source, occurrence });
  els.boardScroll.scrollTop = els.detailScroll.scrollTop = 0;
  if (replacingBoardFocus && !els.boardPane.inert) els.boardScroll.focus({ preventScroll: true });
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
    day.querySelectorAll('[data-slot="交通"]').forEach((slot) => {
      const leg = legs[Number(slot.dataset.anchor.split("route")[1]) - 1];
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
  window.scrollTo(0, 0);
  els.studioView.dataset.threadId = thread.id;
  els.chatMessages.replaceChildren();
  appendMessages();
  renderResult();
  els.trace.open = active.expanded.has("trace");
  if (wantsDetails() && !wide.matches) setDialog(els.detailPane, detailTrigger);
  layout();
  restore();
  const target = modal ? els.detailScroll : chatHidden() ? els.boardScroll : els.followupInput;
  target.focus({ preventScroll: true });
}

function home(clear = false) {
  closeDialog(false);
  remember();
  inStudio = false;
  hide(els.landingView, false);
  hide(els.studioView, true);
  access();
  if (clear) planner.reset();
  window.scrollTo(0, 0);
  els.fieldDest.focus({ preventScroll: true });
}

function listen(thread, run) {
  const previous = thread.result;
  subscribe(thread, run, () => {
    if (modal === els.historyView && !run.controller) renderThreads();
    if (active !== thread || !inStudio || thread.run !== run) return;
    if (run.terminal && thread.result !== previous) {
      if (run.input.retry_source) refreshEvidence(previous.sources, run.input.retry_source.evidence_id);
      else {
        const atEnd = els.chatMessages.scrollHeight - els.chatMessages.clientHeight - els.chatMessages.scrollTop < 24;
        appendMessages();
        if (atEnd) els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
        refreshResult();
        if (!modal && mobile.matches && thread.result.query_mode === "clarify") switchPane("chat");
        else if (!modal && mobile.matches && thread.pane === "chat" && !thread.draft && thread.result.itinerary) {
          switchPane("board");
        }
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
    clean.pane = "chat";
    state.threads[state.threads.indexOf(thread)] = clean;
    if (active === thread) {
      if (inStudio && !overlayOpen()) showStudio(clean);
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
    thread.notice = "重置未确认，请在历史记录中重试。";
    if (active === thread) sync();
  }
  if (modal === els.historyView) renderThreads();
}

function switchPane(name) {
  remember();
  active.pane = name;
  if (!mobile.matches) active.chatCollapsed = name !== "chat";
  layout();
  restore();
  const target = name === "chat" ? els.followupInput : mobile.matches ? els.talkBtn : els.toggleChat;
  target.focus({ preventScroll: true });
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
    link.download = "行序旅行计划.md";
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
  if (els.confirmReset.open) return;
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
  } else if (key === "Escape" && inStudio && !chatHidden()) {
    switchPane("board");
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
  const query = planner.query();
  if (query === null) return;
  if (query) send(query, true);
  else {
    els.inputHint.textContent = "请填写旅行条件或描述你的计划。";
    els.freeformInput.setAttribute("aria-invalid", "true");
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
els.brandHomeBtn.onclick = () => home();
els.newTripBtn.onclick = els.drawerNewTripBtn.onclick = () => home(true);
els.tabStudioBtn.onclick = () => {
  if (!active) {
    showToast("暂无行程，请先填写旅行需求。");
    els.fieldDest.focus();
  } else if (inStudio) {
    if (mobile.matches) switchPane("board");
    els.boardScroll.focus({ preventScroll: true });
  } else showStudio(active);
};
els.talkBtn.onclick = () => switchPane("chat");
els.readBtn.onclick = () => {
  switchPane("board");
  els.boardScroll.focus({ preventScroll: true });
};
els.toggleChat.onclick = () => switchPane("chat");
els.closeChat.onclick = () => switchPane("board");
els.sessionsBtn.onclick = () => openDialog(els.historyView, els.sessionsBtn);
els.resetThreadBtn.onclick = () => {
  els.confirmReset.returnValue = "";
  els.confirmReset.showModal();
};
els.confirmReset.onclose = () => {
  if (els.confirmReset.returnValue === "reset") resetThread(active);
};
els.trace.ontoggle = () => {
  if (!active) return;
  if (els.trace.open) active.expanded.add("trace");
  else active.expanded.delete("trace");
  els.trace.querySelector("summary").setAttribute("aria-expanded", els.trace.open);
};
els.closeHistory.onclick = els.drawerBackdrop.onclick = els.closeDrawerBtn.onclick = () => closeDialog();
els.closeDetailsBtn.onclick = closeDetails;
for (const trigger of [els.openDrawerBtn, els.statusChipBtn, els.setupOpenDrawerBtn]) {
  trigger.onclick = () => openDialog(els.settingsDrawer, trigger);
}
els.detailsBtn.onclick = () => wantsDetails() ? closeDetails() : showDetails(els.detailsBtn);
document.addEventListener("click", event => {
  const button = event.target.closest("button");
  if (!button || button.disabled) return;
  const data = button.dataset;
  if (data.revise !== undefined) {
    if (wantsDetails()) closeDetails();
    switchPane("chat");
  }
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

// The virtual keyboard may resize only the visual viewport (iOS Safari).
function viewport() {
  const view = window.visualViewport;
  if (!view || view.scale !== 1) return;
  document.documentElement.classList.toggle("short", view.height <= 530);
  document.documentElement.style.setProperty("--screen", view.height + "px");
  document.documentElement.style.setProperty("--top", view.offsetTop + "px");
}
window.visualViewport?.addEventListener("resize", viewport);
window.visualViewport?.addEventListener("scroll", viewport);
viewport();
access();
connectServices(els, state, showToast);
