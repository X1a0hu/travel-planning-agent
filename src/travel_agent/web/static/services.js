import { escapeHtml } from "./escape.js";

export function connectServices(els, state, showToast) {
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
    els.serviceSummary.classList.toggle("is-error", !ready);
    els.serviceSummary.textContent = !ready ? "模型未配置，请按配置说明设置密钥后重载。" :
      connected ? `模型可用，已连接 ${connected} 项外部服务。` : "模型可用，当前使用本地模式。";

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
      .join("") || "暂无可用外部服务";

    renderKnowledge(st.kb, request);
  }

  function renderKnowledge(kb, request) {
    if (!kb || request < appliedKnowledge) return;
    appliedKnowledge = request;
    els.kbModePill.textContent = kb.mode === "vector" ? "向量语义" : "本地文本";
    const sources = Array.isArray(kb.sources) ? kb.sources : [];
    els.kbSourceList.innerHTML = sources.length
      ? sources.map((s) => `<span class="pill">${escapeHtml(s)}</span>`).join("")
      : `<span class="empty-guides">暂无攻略文档</span>`;
  }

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
      els.serviceSummary.classList.add("is-error");
      els.serviceSummary.textContent = "无法连接服务，请检查网络后重试。";
      els.modelKvBox.textContent = "无法读取模型状态，请重载配置。";
      showToast(`获取服务状态失败：${err.message}`);
    }
  }

  async function reloadConfig() {
    const request = ++settingsRequest;
    els.reloadConfigBtn.disabled = true;
    els.reloadConfigBtn.textContent = "重载中…";
    els.drawerFeedback.classList.remove("is-error");
    els.drawerFeedback.textContent = "正在检查模型与外部服务…";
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
      els.reloadConfigBtn.textContent = "重载配置与服务";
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

  els.reloadConfigBtn.onclick = reloadConfig;
  els.maxStepsSlider.oninput = () => {
    state.stepsEdited = true;
    els.saved.textContent = "已保存本页规划参数";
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
  fetchStatus();
}
