import { categories, validTimeline } from "./validation.js";

export function makeId() {
  return globalThis.crypto?.randomUUID?.() ?? crypto.getRandomValues(new Uint32Array(4)).join("-");
}

const progressLabels = {
  stage: "正在规划", planner: "已整理旅行需求", strategy: "已分析路线",
  tool_start: "正在查询资料", tool_result: "已收到查询结果", cards: "已整理资料",
};
const transient = new Set(["TIMEOUT", "NETWORK_ERROR", "RATE_LIMITED", "UNAVAILABLE"]);
const expired = new Set(["RESULT_EXPIRED", "RUN_EXPIRED", "STALE_RESULT", "THREAD_RESET"]);

function sameSource(a, b) {
  return a && b && b.status === "ok" && b.data != null && !b.error && b.target &&
    (b.kind === "reference" || (b.kind === "live" && (!b.target_date || b.target_date === b.valid_date))) &&
    ["evidence_id", "source", "category", "transport", "target_date"].every(k => a[k] === b[k]) &&
    Object.keys(a.target).length === Object.keys(b.target).length &&
    Object.entries(a.target).every(([k, v]) => b.target[k] === v);
}

// No mutable active-thread pointer is used by a subscription.
export class Thread {
  constructor(id = makeId(), generation = 0) {
    this.id = id;
    this.generation = generation;
    this.title = "新行程";
    this.pane = "board";
    this.chatCollapsed = false;
    this.draft = "";
    this.selectedDay = 1;
    this.expanded = new Set();
    this.scroll = {};
    this.messages = [];
    this.run = null;
    this.result = null;
    this.invalid = new Set();
    this.expired = false;
    this.resetting = false;
    this.notice = "";
  }

  get busy() { return this.resetting || Boolean(this.run?.controller); }

  get state() {
    if (this.busy) return "loading";
    if (this.run?.interrupted) return "interrupted";
    if (this.run?.code === "MODEL_NOT_CONFIGURED") return "unconfigured";
    if (this.run?.code || this.notice) return "error";
    if (!this.result) return "empty";
    if (this.result.query_mode === "clarify") return "clarify";
    return ["partial", "conflict", "unavailable"].includes(this.result.sources?.aggregate_status)
      ? "partial" : "ready";
  }

  canRetry(item) {
    return Boolean(this.result?.run_id && this.result.result_version && !this.expired &&
      item?.status === "error" && item.error?.retryable === true && transient.has(item.error.code) &&
      this.result.sources.failed_ids.includes(item.evidence_id) && !this.invalid.has(item.evidence_id));
  }

  start(message, steps, evidenceId) {
    if (this.resetting || (this.run && !this.run.terminal)) return null;
    const input = { thread_id: this.id, run_id: makeId() };
    this.notice = "";
    if (evidenceId) {
      const item = this.result?.sources?.items.find(i => i.evidence_id === evidenceId);
      if (!this.canRetry(item)) return null;
      input.message = "重查" + categories[item.category];
      input.retry_source = {
        base_run_id: this.result.run_id, base_result_version: this.result.result_version,
        evidence_id: evidenceId,
      };
    } else {
      if (!message.trim()) return null;
      input.message = message.trim();
      input.max_research_steps = steps;
      if (!this.messages.length) this.title = input.message.slice(0, 28);
      this.messages.push({ user: true, text: input.message });
      this.draft = message;
    }
    this.run = {
      input, generation: this.generation, seq: 0, log: [], draft: this.draft,
      interrupted: false, terminal: false, controller: null,
    };
    return this.run;
  }

  accept(run, event, data, id) {
    if (run !== this.run || run.terminal || this.generation !== run.generation ||
        this.id !== data.thread_id || run.input.run_id !== data.run_id) return false;
    if (!Number.isSafeInteger(data.seq) || data.seq < 1 ||
        (id !== undefined && String(data.seq) !== id)) throw Error("事件编号无效");
    if (data.seq <= run.seq) return false;
    if (data.seq !== run.seq + 1) throw Error("事件序号不连续");
    if (event === "error") {
      this.fail(run, data);
    } else if (event === "done") {
      if (run.input.retry_source) {
        this.merge(run, data);
      } else {
        this.result = data;
        this.selectedDay = 1;
        this.invalid.clear();
        this.expired = false;
        this.scroll.board = null;
        this.scroll.detail = null;
        this.messages.push({ text: data.final_answer || "逐日安排已生成。", result: data });
      }
      if (!run.code) {
        run.terminal = true;
        run.status = run.input.retry_source ? "已更新来源" :
          data.query_mode === "clarify" ? "请补充旅行条件" : "已完成";
      }
    } else if (Object.hasOwn(progressLabels, event)) {
      run.status = data.label || progressLabels[event];
      run.log.push({ event, seq: data.seq, label: run.status, step: data.step,
        tools: data.tools?.map(tool => tool.name) ?? data.traces?.map(trace => trace.tool),
        cards: data.cards && Object.keys(data.cards).length, warning: data.r1_warning });
    } else {
      throw Error("未知事件");
    }
    if (!run.code && run.seq === 0 && !run.input.retry_source && this.draft === run.draft) this.draft = "";
    run.seq = data.seq;
    return true;
  }

  merge(run, data) {
    const base = this.result;
    const retry = run.input.retry_source;
    const eid = retry.evidence_id;
    if (base?.run_id !== retry.base_run_id || base.result_version !== retry.base_result_version ||
        data.base_result_version !== retry.base_result_version ||
        data.updated_evidence_id !== eid || !data.result_version ||
        data.result_version === base.result_version) {
      this.fail(run, { code: "STALE_RESULT", error: "行程版本已变化，保留当前结果。" });
      return;
    }
    const incoming = data.sources?.items;
    const replacement = Array.isArray(incoming) && incoming.find(item => item?.evidence_id === eid);
    const prior = base.sources.items.find(item => item.evidence_id === eid);
    if (!sameSource(prior, replacement) || !Array.isArray(data.sources.conflicts) ||
        !Array.isArray(data.sources.failed_ids) || data.sources.failed_ids.includes(eid)) {
      this.fail(run, { code: "INVALID_RESPONSE", error: "来源或查询目标不匹配，保留原结果。" });
      return;
    }
    const items = base.sources.items.map(item => item === prior ? replacement : item);
    const candidate = { ...base, run_id: data.run_id, result_version: data.result_version,
      final_answer: data.final_answer ?? base.final_answer, cards: data.cards ?? base.cards,
      sources: { ...data.sources, items } };
    if (incoming.filter(item => item?.evidence_id === eid).length !== 1 ||
        (base.query_mode && !validTimeline(candidate))) {
      this.fail(run, { code: "INVALID_RESPONSE", error: "来源内容无效，保留原结果。" });
      return;
    }
    this.result = candidate;
  }

  fail(run, data, httpStatus) {
    if (this.run !== run || run.terminal || run.generation !== this.generation) return;
    run.terminal = true;
    run.code = httpStatus === 410 && !run.input.retry_source ? "RUN_EXPIRED" :
      data.code || (httpStatus === 503 ? "MODEL_NOT_CONFIGURED" : "REQUEST_FAILED");
    run.status = typeof data.detail === "string" ? data.detail : data.error || "请求失败，请检查输入。";
    if (run.code === "MODEL_NOT_CONFIGURED") {
      run.status = "模型尚未配置。请打开设置，重载配置后再发送。";
    } else if (run.code === "RUN_EXPIRED") {
      run.status = "任务已过期，无法恢复。请在对话中重新发送需求。";
    }
    if (!run.input.retry_source && !this.draft) this.draft = run.draft;
    const retry = run.input.retry_source;
    if (expired.has(run.code) && (!retry || this.result?.result_version === retry.base_result_version)) {
      this.expired = true;
    }
    if (retry && (run.code === "SOURCE_NOT_RETRYABLE" || data.retryable === false) &&
        this.result?.result_version === retry.base_result_version) this.invalid.add(retry.evidence_id);
  }

  beginReset() {
    if (this.resetting) return false;
    this.resetting = true;
    this.generation++;
    this.run?.controller?.abort();
    if (this.run && !this.run.terminal) {
      this.run.controller = null;
      this.run.interrupted = false;
      this.run.terminal = true;
    }
    return true;
  }
}

export class WorkbenchThread extends Thread {
  accept(run, event, data, id) {
    if (event === "done" && !run.input.retry_source && !validTimeline(data)) {
      return super.accept(run, "error", {
        ...data, code: "INVALID_ITINERARY", error: "行程结构无效，已保留原有内容。",
      }, id);
    }
    return super.accept(run, event, data, id);
  }
}
