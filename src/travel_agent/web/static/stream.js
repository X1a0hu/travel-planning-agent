// Dispatch only complete SSE frames. A partial frame is never a replay cursor.
export async function readEvents(body, receive) {
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let pending = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      pending += decoder.decode(value, { stream: !done });
      let boundary;
      while ((boundary = /\r?\n\r?\n/.exec(pending))) {
        const frame = pending.slice(0, boundary.index);
        pending = pending.slice(boundary.index + boundary[0].length);
        let event, id;
        const lines = [];
        for (const line of frame.split(/\r?\n/)) {
          const split = line.indexOf(":");
          const field = split < 0 ? line : line.slice(0, split);
          const content = split < 0 ? "" : line.slice(split + 1).replace(/^ /, "");
          if (field === "event") event = content;
          if (field === "id") id = content;
          if (field === "data") lines.push(content);
        }
        if (receive(event, lines.length ? JSON.parse(lines.join("\n")) : null, id)) return;
      }
      if (done) return;
    }
  } finally {
    reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export const IDLE_MS = 45_000;
export const STALL_MS = 125_000;

// A subscription can end without terminating its server-side execution.
export async function subscribe(thread, run, change, request = fetch) {
  if (thread.run !== run || run.terminal || run.controller || thread.resetting) return;
  const controller = new AbortController();
  const current = () => thread.run === run && run.controller === controller &&
    thread.generation === run.generation && !run.terminal;
  const resume = run.interrupted;
  const { thread_id, run_id } = run.input;
  const payload = resume ? { thread_id, run_id, after_seq: run.seq } : run.input;
  run.controller = controller;
  run.interrupted = false;
  run.status = resume ? "正在恢复连接…" : "正在提交…";
  let idle, stall;
  function stop() {
    clearTimeout(idle);
    clearTimeout(stall);
    if (run.controller === controller) run.controller = null;
    controller.abort();
  }
  function interrupt() {
    if (!current()) return;
    run.interrupted = true;
    run.status = "连接中断，已保留收到的内容。";
    stop();
    change();
  }
  function frame() {
    clearTimeout(idle);
    idle = setTimeout(interrupt, IDLE_MS);
  }
  function progress() {
    clearTimeout(stall);
    stall = setTimeout(interrupt, STALL_MS);
  }
  controller.signal.addEventListener("abort", () => {
    clearTimeout(idle);
    clearTimeout(stall);
  }, { once: true });
  frame();
  progress();
  change();
  try {
    const response = await request("/api/chat/stream", {
      method: "POST", signal: controller.signal,
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify(payload),
    });
    if (!current()) return;
    if (!response.ok) {
      // Do not let a stalled error body keep a known HTTP failure busy.
      clearTimeout(idle);
      clearTimeout(stall);
      let timeout;
      const error = await Promise.race([
        response.json().catch(() => null),
        new Promise(resolve => { timeout = setTimeout(resolve, 500); }),
      ]);
      clearTimeout(timeout);
      if (current()) thread.fail(run, error || {}, response.status);
      return;
    }
    await readEvents(response.body, (event, data, id) => {
      if (!current()) return true;
      frame();
      if (data === null || event === "heartbeat") return false;
      if (!thread.accept(run, event, data, id)) return false;
      if (run.terminal) return true;
      progress();
      change();
      return false;
    });
    if (current()) interrupt();
  } catch {
    interrupt();
  } finally {
    const notify = run.controller === controller && thread.run === run;
    stop();
    if (notify) change();
  }
}
