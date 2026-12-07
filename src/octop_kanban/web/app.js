import { VoiceAnnouncer } from "/kanban/static/voice.js";

const COLUMN_META = [
  { key: "triage", label: "待梳理" },
  { key: "todo", label: "待办" },
  { key: "ready", label: "就绪" },
  { key: "in_progress", label: "执行中" },
  { key: "review", label: "待验收" },
  { key: "blocked", label: "已阻塞" },
  { key: "done", label: "已完成" },
];

const PRIO_LABELS = {
  urgent: "紧急",
  high: "高",
  medium: "中",
  low: "低",
};

const state = {
  boards: [],
  activeBoardId: null,
  cards: [],
  telemetry: null,
  voiceSettings: null,
  livePreviews: {}, // card_id -> { text, tool }
  filterQuery: "",
  filterAgent: "",
  filterPriority: "",
  ws: null,
  wsReconnectTimer: null,
  draggingCardId: null,
  activeDetailCardId: null,
};

// ---------------------------------------------------------------------------
// Auth & HTTP helpers (shares Octop dashboard JWT in same-origin storage)
// ---------------------------------------------------------------------------

function getAuthToken() {
  return (
    localStorage.getItem("auth_token") ||
    sessionStorage.getItem("auth_token") ||
    ""
  );
}

function saveRenewedToken(token) {
  if (!token) return;
  if (localStorage.getItem("auth_token") != null) {
    localStorage.setItem("auth_token", token);
  } else {
    sessionStorage.setItem("auth_token", token);
  }
}

async function apiFetch(path, options = {}) {
  const token = getAuthToken();
  const headers = {
    ...(options.body ? { "Content-Type": "application/json" } : {}),
    ...(options.headers || {}),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
  const res = await fetch(path, { ...options, headers });
  const renewed = res.headers.get("X-Octop-Access-Token");
  if (renewed) saveRenewedToken(renewed);

  if (res.status === 401) {
    document.getElementById("authOverlay").classList.remove("hidden");
    throw new Error("未登录或会话已过期");
  }
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const errBody = await res.json();
      detail = errBody.detail || errBody.message || detail;
    } catch { /* ignore */ }
    throw new Error(detail);
  }
  return res.json();
}

// ---------------------------------------------------------------------------
// Theme sync
// ---------------------------------------------------------------------------

function initTheme() {
  let saved = localStorage.getItem("octop_kanban_theme");
  if (!saved) {
    // Inherit Octop appearance if available
    try {
      const appearance = JSON.parse(localStorage.getItem("octop_appearance") || "{}");
      if (appearance.theme === "dark" || appearance.theme === "light") {
        saved = appearance.theme;
      }
    } catch { /* ignore */ }
  }
  if (!saved) {
    saved = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  document.documentElement.setAttribute("data-theme", saved);
}

function toggleTheme() {
  const cur = document.documentElement.getAttribute("data-theme") || "light";
  const next = cur === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  localStorage.setItem("octop_kanban_theme", next);
}

// ---------------------------------------------------------------------------
// Toast & Formatting
// ---------------------------------------------------------------------------

function showToast(msg, kind = "info") {
  const stack = document.getElementById("toastStack");
  const el = document.createElement("div");
  el.className = `toast toast-${kind}`;
  el.textContent = msg;
  stack.appendChild(el);
  window.setTimeout(() => el.remove(), 3800);
}

function fmtTokens(n) {
  const v = Number(n || 0);
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}K`;
  return String(v);
}

function fmtTime(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function esc(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

// ---------------------------------------------------------------------------
// Voice Announcer
// ---------------------------------------------------------------------------

const announcer = new VoiceAnnouncer({
  getToken: getAuthToken,
  onStateChange: ({ muted, speaking, currentText }) => {
    const btn = document.getElementById("btnVoiceToggle");
    const icon = document.getElementById("voiceIcon");
    const label = document.getElementById("voiceLabel");
    const banner = document.getElementById("speakingBanner");
    const txt = document.getElementById("speakingText");

    btn.classList.toggle("active", !muted);
    icon.textContent = muted ? "🔇" : speaking ? "🗣️" : "🔊";
    label.textContent = muted ? "开启播报" : speaking ? "播报中…" : "播报已开";

    if (speaking && currentText) {
      txt.textContent = currentText;
      banner.classList.remove("hidden");
    } else {
      banner.classList.add("hidden");
    }
  },
  onError: (msg) => showToast(msg, "warn"),
});

// ---------------------------------------------------------------------------
// Data loading & WebSocket live updates
// ---------------------------------------------------------------------------

async function loadBootstrap(boardId = state.activeBoardId) {
  const qs = boardId ? `?board_id=${encodeURIComponent(boardId)}` : "";
  const data = await apiFetch(`/api/kanban/bootstrap${qs}`);
  state.boards = data.boards || [];
  state.activeBoardId = data.active_board?.id || null;
  state.cards = data.cards || [];
  state.telemetry = data.telemetry || null;
  state.voiceSettings = data.voice_settings || null;
  renderAll();
}

async function refreshTelemetry() {
  if (!state.activeBoardId) return;
  try {
    state.telemetry = await apiFetch(
      `/api/kanban/telemetry?board_id=${encodeURIComponent(state.activeBoardId)}`
    );
    renderTelemetry();
    renderFeed();
  } catch { /* ignore background refresh errors */ }
}

function connectWs() {
  const token = getAuthToken();
  const badge = document.getElementById("wsBadge");
  if (!token) {
    badge.className = "ws-badge ws-offline";
    badge.textContent = "未登录";
    return;
  }
  if (state.ws) {
    try { state.ws.close(); } catch { /* ignore */ }
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const url = `${proto}//${location.host}/ws/kanban?token=${encodeURIComponent(token)}`;
  badge.className = "ws-badge ws-connecting";
  badge.textContent = "连接中";

  const ws = new WebSocket(url);
  state.ws = ws;

  ws.onopen = () => {
    badge.className = "ws-badge ws-online";
    badge.textContent = "实时在线";
  };

  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      handleWsMessage(msg);
    } catch { /* ignore */ }
  };

  ws.onclose = () => {
    badge.className = "ws-badge ws-offline";
    badge.textContent = "已断开";
    clearTimeout(state.wsReconnectTimer);
    state.wsReconnectTimer = window.setTimeout(() => connectWs(), 3500);
  };
}

function upsertCardInState(card) {
  if (!card || card.board_id !== state.activeBoardId) return;
  const idx = state.cards.findIndex((c) => c.id === card.id);
  if (idx >= 0) {
    state.cards[idx] = { ...state.cards[idx], ...card };
  } else {
    state.cards.unshift(card);
  }
}

function handleWsMessage(msg) {
  if (msg.type === "card_event") {
    if (msg.card) {
      upsertCardInState(msg.card);
      if (msg.card.run_status !== "running") {
        delete state.livePreviews[msg.card.id];
      }
      renderBoard();
      if (state.activeDetailCardId === msg.card.id) {
        void openCardModal(msg.card.id);
      }
    }
    if (msg.event && state.telemetry) {
      state.telemetry.events = [msg.event, ...(state.telemetry.events || [])].slice(0, 60);
      renderFeed();
    }
    if (msg.announcement) {
      announcer.enqueue(msg.announcement);
    }
    void refreshTelemetry();
    return;
  }

  if (msg.type === "card_updated" && msg.card) {
    upsertCardInState(msg.card);
    renderBoard();
    void refreshTelemetry();
    return;
  }

  if (msg.type === "card_deleted" && msg.card_id) {
    state.cards = state.cards.filter((c) => c.id !== msg.card_id);
    renderBoard();
    void refreshTelemetry();
    return;
  }

  if (msg.type === "card_stream" && msg.card_id) {
    state.livePreviews[msg.card_id] = {
      ...(state.livePreviews[msg.card_id] || {}),
      text: msg.preview || "",
    };
    renderBoard();
    return;
  }

  if (msg.type === "card_tool" && msg.card_id) {
    state.livePreviews[msg.card_id] = {
      ...(state.livePreviews[msg.card_id] || {}),
      tool: msg.tool_name || "",
    };
    renderBoard();
    return;
  }

  if (msg.type === "voice_announcement" && msg.announcement) {
    announcer.enqueue(msg.announcement, { force: true });
    return;
  }

  if (msg.type === "voice_settings_updated" && msg.voice_settings) {
    state.voiceSettings = msg.voice_settings;
  }
}

// ---------------------------------------------------------------------------
// Renderers
// ---------------------------------------------------------------------------

function renderAll() {
  renderBoardSelector();
  renderAgentFilters();
  renderTelemetry();
  renderBoard();
  renderFeed();
}

function renderBoardSelector() {
  const sel = document.getElementById("boardSelect");
  sel.innerHTML = state.boards
    .map(
      (b) =>
        `<option value="${esc(b.id)}" ${b.id === state.activeBoardId ? "selected" : ""}>${esc(
          b.name
        )}${b.auto_dispatch ? "" : " (手动)"}</option>`
    )
    .join("");
}

function renderAgentFilters() {
  const agents = state.telemetry?.agents || [];
  const filterSel = document.getElementById("filterAgent");
  const cur = state.filterAgent;
  filterSel.innerHTML =
    `<option value="">全部专家</option>` +
    agents
      .map(
        (a) =>
          `<option value="${esc(a.agent_id)}" ${cur === a.agent_id ? "selected" : ""}>${esc(
            a.name
          )} (${a.state})</option>`
      )
      .join("");
}

function renderTelemetry() {
  const t = state.telemetry;
  if (!t) return;
  const s = t.summary || {};
  document.getElementById("kpiAgents").textContent = `${s.agents_online ?? 0} / ${s.agents_busy ?? 0}`;
  document.getElementById("kpiActive").textContent = `${s.cards_in_progress ?? 0} / ${s.cards_review ?? 0}`;
  const blockedEl = document.getElementById("kpiBlocked");
  blockedEl.textContent = String(s.cards_blocked ?? 0);
  blockedEl.closest(".kpi-card").classList.toggle("has-alert", (s.cards_blocked ?? 0) > 0);

  document.getElementById("kpiTokensToday").textContent = fmtTokens(t.usage?.today?.total_tokens);
  document.getElementById("kpiTokens7d").textContent = fmtTokens(t.usage?.last_7d?.total_tokens);
  document.getElementById("kpiCron").textContent = `${t.cron?.enabled ?? 0} / ${t.cron?.total ?? 0}`;

  const rail = document.getElementById("agentRail");
  const agents = t.agents || [];
  if (!agents.length) {
    rail.innerHTML = `<span class="muted">暂无可用专家</span>`;
    return;
  }
  rail.innerHTML = agents
    .map((a) => {
      const dotCls = a.busy ? "busy" : a.state === "running" ? "running" : a.last_error ? "error" : "stopped";
      const selected = state.filterAgent === a.agent_id ? "selected" : "";
      const runningTitle = (a.running_card_titles || [])[0] || "";
      return `
        <div class="agent-chip ${selected}" data-agent-filter="${esc(a.agent_id)}" title="${esc(
        `${a.name} · ${a.state}${a.default_model ? ` · ${a.default_model}` : ""}`
      )}">
          <span class="agent-dot ${dotCls}"></span>
          <span>${esc(a.name)}</span>
          ${runningTitle ? `<span class="agent-task-pill">⚡ ${esc(runningTitle)}</span>` : ""}
        </div>`;
    })
    .join("");
}

function getFilteredCards() {
  const q = state.filterQuery.trim().toLowerCase();
  return state.cards.filter((c) => {
    if (state.filterAgent && c.assignee_id !== state.filterAgent) return false;
    if (state.filterPriority && c.priority !== state.filterPriority) return false;
    if (q) {
      const hay = [
        c.title,
        c.description,
        c.assignee_name,
        c.assignee_id,
        ...(c.tags || []),
      ]
        .join(" ")
        .toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function renderBoard() {
  const container = document.getElementById("boardColumns");
  const filtered = getFilteredCards();

  container.innerHTML = COLUMN_META.map((col) => {
    const colCards = filtered.filter((c) => c.column === col.key);
    return `
      <div class="column col-${col.key}" data-column="${col.key}">
        <div class="column-header">
          <div class="column-title-wrap">
            <span class="col-dot"></span>
            <span class="column-title">${col.label}</span>
            <span class="column-count">${colCards.length}</span>
          </div>
          <button class="icon-btn" data-quick-add="${col.key}" title="在此列新建任务">+</button>
        </div>
        <div class="column-cards" data-dropzone="${col.key}">
          ${colCards.map((c) => renderCardHtml(c)).join("")}
        </div>
      </div>`;
  }).join("");

  bindDragAndCardEvents();
}

function renderCardHtml(c) {
  const live = state.livePreviews[c.id];
  const isRunning = c.run_status === "running" || c.run_status === "queued";
  const isFailed = c.run_status === "failed";
  const assigneeLabel =
    c.assignee_type === "agent"
      ? `🤖 ${c.assignee_name || c.assignee_id}`
      : c.assignee_type === "human"
      ? "👤 人工"
      : "未指派";
  const tokens = c.usage?.total_tokens ? ` · ${fmtTokens(c.usage.total_tokens)} tok` : "";

  return `
    <article class="card ${isRunning ? "running" : ""} ${isFailed ? "failed" : ""}"
             draggable="true" data-card-id="${esc(c.id)}">
      <div class="card-top">
        <div class="card-title">${esc(c.title)}</div>
        <span class="prio-badge prio-${esc(c.priority)}">${PRIO_LABELS[c.priority] || c.priority}</span>
      </div>
      ${
        live && (live.text || live.tool)
          ? `<div class="card-stream-live">${live.tool ? `🔧 ${esc(live.tool)} ` : ""}${esc(live.text || "思考中…")}</div>`
          : c.last_error
          ? `<div class="card-error-line">⚠ ${esc(c.last_error.slice(0, 120))}</div>`
          : c.last_summary
          ? `<div class="card-preview">${esc(c.last_summary)}</div>`
          : c.description
          ? `<div class="card-preview">${esc(c.description)}</div>`
          : ""
      }
      ${
        (c.tags || []).length
          ? `<div class="card-tags">${c.tags.map((t) => `<span class="tag">${esc(t)}</span>`).join("")}</div>`
          : ""
      }
      <div class="card-footer">
        <span class="card-assignee" title="${esc(assigneeLabel + tokens)}">${esc(assigneeLabel)}${esc(tokens)}</span>
        <div class="card-quick-actions">
          ${
            c.assignee_type === "agent" && !isRunning && c.column !== "done"
              ? `<button class="btn btn-ghost btn-xs" data-dispatch-id="${esc(c.id)}" title="立即派发给专家">▶</button>`
              : ""
          }
          ${
            isRunning
              ? `<button class="btn btn-warn btn-xs" data-cancel-id="${esc(c.id)}" title="停止执行">■</button>`
              : ""
          }
          ${
            c.thread_id && c.assignee_id
              ? `<a class="btn btn-ghost btn-xs" href="/chat/${encodeURIComponent(c.assignee_id)}/${encodeURIComponent(c.thread_id)}" target="_blank" rel="noopener" title="打开专家会话" data-stop-click="1">↗</a>`
              : ""
          }
        </div>
      </div>
    </article>`;
}

function renderFeed() {
  const list = document.getElementById("feedList");
  const events = state.telemetry?.events || [];
  if (!events.length) {
    list.innerHTML = `<div class="muted">暂无活动记录</div>`;
    return;
  }
  list.innerHTML = events
    .map(
      (e) => `
      <div class="feed-item sev-${esc(e.severity || "info")}">
        <div class="feed-item-meta">
          <span>${esc(e.actor || e.event_type)}</span>
          <span>${fmtTime(e.created_at)}</span>
        </div>
        <div>${esc(e.message || e.event_type)}</div>
      </div>`
    )
    .join("");
}

// ---------------------------------------------------------------------------
// Drag & Drop + Card interactions
// ---------------------------------------------------------------------------

function bindDragAndCardEvents() {
  document.querySelectorAll("[data-quick-add]").forEach((btn) => {
    btn.addEventListener("click", () => openNewCardModal(btn.dataset.quickAdd));
  });

  document.querySelectorAll(".card").forEach((el) => {
    const cid = el.dataset.cardId;
    el.addEventListener("click", (e) => {
      if (e.target.closest("[data-dispatch-id],[data-cancel-id],[data-stop-click]")) return;
      void openCardModal(cid);
    });
    el.addEventListener("dragstart", (e) => {
      state.draggingCardId = cid;
      el.classList.add("dragging");
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", cid);
    });
    el.addEventListener("dragend", () => {
      el.classList.remove("dragging");
      state.draggingCardId = null;
      document.querySelectorAll(".column.drag-over").forEach((c) => c.classList.remove("drag-over"));
    });
  });

  document.querySelectorAll("[data-dispatch-id]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await triggerDispatch(btn.dataset.dispatchId);
    });
  });

  document.querySelectorAll("[data-cancel-id]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await triggerCancel(btn.dataset.cancelId);
    });
  });

  document.querySelectorAll(".column").forEach((colEl) => {
    const targetCol = colEl.dataset.column;
    colEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      colEl.classList.add("drag-over");
    });
    colEl.addEventListener("dragleave", () => colEl.classList.remove("drag-over"));
    colEl.addEventListener("drop", async (e) => {
      e.preventDefault();
      colEl.classList.remove("drag-over");
      const cid = e.dataTransfer.getData("text/plain") || state.draggingCardId;
      if (!cid) return;
      const existing = state.cards.find((c) => c.id === cid);
      if (!existing || existing.column === targetCol) return;
      try {
        const updated = await apiFetch(`/api/kanban/cards/${encodeURIComponent(cid)}`, {
          method: "PATCH",
          body: JSON.stringify({ column: targetCol }),
        });
        upsertCardInState(updated);
        renderBoard();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });
}

async function triggerDispatch(cardId) {
  try {
    const updated = await apiFetch(`/api/kanban/cards/${encodeURIComponent(cardId)}/dispatch`, {
      method: "POST",
    });
    upsertCardInState(updated);
    renderBoard();
    showToast(`已派发任务「${updated.title}」`, "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function triggerCancel(cardId) {
  try {
    const updated = await apiFetch(`/api/kanban/cards/${encodeURIComponent(cardId)}/cancel`, {
      method: "POST",
    });
    delete state.livePreviews[cardId];
    upsertCardInState(updated);
    renderBoard();
    showToast("已停止任务执行", "warn");
  } catch (err) {
    showToast(err.message, "error");
  }
}

// ---------------------------------------------------------------------------
// Modals: Card, Board, Voice
// ---------------------------------------------------------------------------

function populateCardAgentSelect(selectedId = "") {
  const sel = document.getElementById("cardAssigneeId");
  const agents = state.telemetry?.agents || [];
  sel.innerHTML =
    `<option value="">-- 请选择专家 --</option>` +
    agents
      .map(
        (a) =>
          `<option value="${esc(a.agent_id)}" ${a.agent_id === selectedId ? "selected" : ""}>${esc(
            a.name
          )} (${a.state === "running" ? "在线" : a.state})</option>`
      )
      .join("");
}

function toggleAgentPickerVisibility() {
  const type = document.getElementById("cardAssigneeType").value;
  document.getElementById("cardAgentPickerWrap").classList.toggle("hidden", type !== "agent");
}

function openNewCardModal(defaultColumn = "todo") {
  state.activeDetailCardId = null;
  document.getElementById("cardModalTitle").textContent = "新建任务";
  document.getElementById("cardId").value = "";
  document.getElementById("cardTitle").value = "";
  document.getElementById("cardDescription").value = "";
  document.getElementById("cardColumn").value = defaultColumn;
  document.getElementById("cardPriority").value = "medium";
  document.getElementById("cardAssigneeType").value = "agent";
  populateCardAgentSelect(state.filterAgent || "");
  toggleAgentPickerVisibility();
  document.getElementById("cardModelRef").value = "";
  document.getElementById("cardTags").value = "";
  document.getElementById("cardDependsOn").value = "";
  document.getElementById("cardAutoDispatch").checked = true;
  document.getElementById("cardAllowAllTools").checked = false;

  document.getElementById("cardRuntimeSection").classList.add("hidden");
  document.getElementById("btnDeleteCard").classList.add("hidden");
  document.getElementById("cardModal").classList.remove("hidden");
  document.getElementById("cardTitle").focus();
}

async function openCardModal(cardId) {
  try {
    const card = await apiFetch(`/api/kanban/cards/${encodeURIComponent(cardId)}`);
    state.activeDetailCardId = card.id;
    document.getElementById("cardModalTitle").textContent = `任务详情 · ${card.id}`;
    document.getElementById("cardId").value = card.id;
    document.getElementById("cardTitle").value = card.title;
    document.getElementById("cardDescription").value = card.description || "";
    document.getElementById("cardColumn").value = card.column;
    document.getElementById("cardPriority").value = card.priority;
    document.getElementById("cardAssigneeType").value = card.assignee_type;
    populateCardAgentSelect(card.assignee_id || "");
    toggleAgentPickerVisibility();
    document.getElementById("cardModelRef").value = card.model_ref || "";
    document.getElementById("cardTags").value = (card.tags || []).join(", ");
    document.getElementById("cardDependsOn").value = (card.depends_on || []).join(", ");
    document.getElementById("cardAutoDispatch").checked = Boolean(card.auto_dispatch);
    document.getElementById("cardAllowAllTools").checked = Boolean(card.allow_all_tools);

    const runtimeSec = document.getElementById("cardRuntimeSection");
    runtimeSec.classList.remove("hidden");
    document.getElementById("btnDeleteCard").classList.remove("hidden");

    const tokText = card.usage?.total_tokens ? `Token: ${fmtTokens(card.usage.total_tokens)}` : "Token: 0";
    document.getElementById("cardRuntimeMeta").innerHTML = `
      <span>状态: <strong>${esc(card.run_status)}</strong></span>
      <span>执行次数: ${card.run_count}</span>
      <span>${esc(tokText)}</span>
      ${card.thread_id ? `<span>会话: <code>${esc(card.thread_id)}</code></span>` : ""}
    `;

    const summaryBox = document.getElementById("cardSummaryBox");
    if (card.last_summary) {
      summaryBox.textContent = card.last_summary;
      summaryBox.classList.remove("hidden");
    } else {
      summaryBox.classList.add("hidden");
    }

    const errorBox = document.getElementById("cardErrorBox");
    if (card.last_error) {
      errorBox.textContent = card.last_error;
      errorBox.classList.remove("hidden");
    } else {
      errorBox.classList.add("hidden");
    }

    const isRunning = card.run_status === "running" || card.run_status === "queued";
    document.getElementById("btnCardDispatch").classList.toggle("hidden", isRunning || card.assignee_type !== "agent");
    document.getElementById("btnCardCancel").classList.toggle("hidden", !isRunning);

    const chatBtn = document.getElementById("btnCardOpenChat");
    if (card.thread_id && card.assignee_id) {
      chatBtn.href = `/chat/${encodeURIComponent(card.assignee_id)}/${encodeURIComponent(card.thread_id)}`;
      chatBtn.classList.remove("hidden");
    } else {
      chatBtn.classList.add("hidden");
    }

    const comments = card.comments || [];
    document.getElementById("cardCommentsList").innerHTML = comments.length
      ? comments
          .map(
            (cm) => `
          <div class="comment-item">
            <div class="comment-meta">
              <span>${cm.author_type === "agent" ? "🤖" : "👤"} ${esc(cm.author_name || cm.author_type)}</span>
              <span>${fmtTime(cm.created_at)}</span>
            </div>
            <div class="comment-body">${esc(cm.body)}</div>
          </div>`
          )
          .join("")
      : `<div class="muted">暂无评论</div>`;

    document.getElementById("cardModal").classList.remove("hidden");
  } catch (err) {
    showToast(err.message, "error");
  }
}

function openBoardModal(editingBoard = null) {
  document.getElementById("boardModalTitle").textContent = editingBoard ? "看板设置" : "新建看板";
  document.getElementById("boardEditId").value = editingBoard ? editingBoard.id : "";
  document.getElementById("boardName").value = editingBoard ? editingBoard.name : "";
  document.getElementById("boardDesc").value = editingBoard ? editingBoard.description || "" : "";
  document.getElementById("boardWip").value = editingBoard ? editingBoard.wip_limit_per_agent : 1;
  document.getElementById("boardAutoDispatch").checked = editingBoard ? editingBoard.auto_dispatch : true;
  document.getElementById("btnDeleteBoard").classList.toggle("hidden", !editingBoard || state.boards.length <= 1);
  document.getElementById("boardModal").classList.remove("hidden");
}

function openVoiceModal() {
  const s = state.voiceSettings || {};
  const tts = state.telemetry?.voice || {};
  document.getElementById("voiceProviderNote").innerHTML = tts.tts_available
    ? `Octop 当前已激活云端 TTS：<strong>${esc(tts.tts_provider)}</strong>（自动模式将优先复用该引擎）`
    : `Octop 尚未配置云端 TTS，自动模式将无缝降级为 <strong>浏览器本地语音（Web Speech API）</strong>。`;

  document.getElementById("voiceEngine").value = s.engine || "auto";
  document.getElementById("voiceSpeed").value = String(s.speed ?? 1.0);
  document.getElementById("voiceSpeedVal").textContent = String(s.speed ?? 1.0);
  document.getElementById("voiceDefaultId").value = s.default_voice_id || "";
  document.getElementById("voiceCoalesceMs").value = String(s.coalesce_window_ms ?? 4000);
  document.getElementById("voiceP0").checked = s.announce_p0 !== false;
  document.getElementById("voiceP1").checked = s.announce_p1 !== false;
  document.getElementById("voiceP2").checked = Boolean(s.announce_p2);
  document.getElementById("voiceQuietEnabled").checked = Boolean(s.quiet_hours_enabled);
  document.getElementById("voiceQuietStart").value = s.quiet_start || "23:00";
  document.getElementById("voiceQuietEnd").value = s.quiet_end || "08:00";

  const lines = Object.entries(s.agent_voices || {}).map(([k, v]) => `${k}=${v}`);
  document.getElementById("voiceAgentMap").value = lines.join("\n");
  document.getElementById("voiceModal").classList.remove("hidden");
}

// ---------------------------------------------------------------------------
// Event Wiring
// ---------------------------------------------------------------------------

function bindStaticEvents() {
  document.querySelectorAll("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById(btn.dataset.close).classList.add("hidden");
      if (btn.dataset.close === "cardModal") state.activeDetailCardId = null;
    });
  });

  document.getElementById("btnThemeToggle").addEventListener("click", toggleTheme);
  document.getElementById("btnToggleFeed").addEventListener("click", () => {
    document.getElementById("feedPanel").classList.toggle("collapsed");
  });
  document.getElementById("btnRefreshAll").addEventListener("click", () => void loadBootstrap());
  document.getElementById("btnNewCard").addEventListener("click", () => openNewCardModal("todo"));

  document.getElementById("boardSelect").addEventListener("change", (e) => {
    state.activeBoardId = e.target.value;
    void loadBootstrap(state.activeBoardId);
  });

  document.getElementById("btnNewBoard").addEventListener("click", () => openBoardModal(null));
  document.getElementById("btnBoardSettings").addEventListener("click", () => {
    const cur = state.boards.find((b) => b.id === state.activeBoardId);
    if (cur) openBoardModal(cur);
  });

  document.getElementById("searchInput").addEventListener("input", (e) => {
    state.filterQuery = e.target.value;
    renderBoard();
  });
  document.getElementById("filterAgent").addEventListener("change", (e) => {
    state.filterAgent = e.target.value;
    renderTelemetry();
    renderBoard();
  });
  document.getElementById("filterPriority").addEventListener("change", (e) => {
    state.filterPriority = e.target.value;
    renderBoard();
  });

  document.getElementById("agentRail").addEventListener("click", (e) => {
    const chip = e.target.closest("[data-agent-filter]");
    if (!chip) return;
    const aid = chip.dataset.agentFilter;
    state.filterAgent = state.filterAgent === aid ? "" : aid;
    document.getElementById("filterAgent").value = state.filterAgent;
    renderTelemetry();
    renderBoard();
  });

  document.getElementById("btnVoiceToggle").addEventListener("click", () => {
    const active = announcer.toggle();
    showToast(active ? "语音播报已开启（自动解锁音频）" : "语音播报已静音", "info");
  });
  document.getElementById("btnStopSpeaking").addEventListener("click", () => announcer.stopCurrent());
  document.getElementById("btnVoiceSettings").addEventListener("click", openVoiceModal);
  document.getElementById("voiceSpeed").addEventListener("input", (e) => {
    document.getElementById("voiceSpeedVal").textContent = e.target.value;
  });

  document.getElementById("cardAssigneeType").addEventListener("change", toggleAgentPickerVisibility);

  // Save card
  document.getElementById("cardForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = document.getElementById("cardId").value.trim();
    const payload = {
      board_id: state.activeBoardId,
      title: document.getElementById("cardTitle").value.trim(),
      description: document.getElementById("cardDescription").value.trim(),
      column: document.getElementById("cardColumn").value,
      priority: document.getElementById("cardPriority").value,
      assignee_type: document.getElementById("cardAssigneeType").value,
      assignee_id: document.getElementById("cardAssigneeId").value,
      model_ref: document.getElementById("cardModelRef").value.trim(),
      tags: document
        .getElementById("cardTags")
        .value.split(",")
        .map((s) => s.trim())
        .filter(Boolean),
      depends_on: document
        .getElementById("cardDependsOn")
        .value.split(",")
        .map((s) => s.trim())
        .filter(Boolean),
      auto_dispatch: document.getElementById("cardAutoDispatch").checked,
      allow_all_tools: document.getElementById("cardAllowAllTools").checked,
    };
    try {
      const saved = id
        ? await apiFetch(`/api/kanban/cards/${encodeURIComponent(id)}`, {
            method: "PATCH",
            body: JSON.stringify(payload),
          })
        : await apiFetch("/api/kanban/cards", {
            method: "POST",
            body: JSON.stringify(payload),
          });
      upsertCardInState(saved);
      document.getElementById("cardModal").classList.add("hidden");
      state.activeDetailCardId = null;
      renderBoard();
      void refreshTelemetry();
      showToast(id ? "任务已更新" : "任务已创建", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("btnDeleteCard").addEventListener("click", async () => {
    const id = document.getElementById("cardId").value.trim();
    if (!id || !window.confirm("确定删除该任务卡？")) return;
    try {
      await apiFetch(`/api/kanban/cards/${encodeURIComponent(id)}`, { method: "DELETE" });
      state.cards = state.cards.filter((c) => c.id !== id);
      document.getElementById("cardModal").classList.add("hidden");
      state.activeDetailCardId = null;
      renderBoard();
      void refreshTelemetry();
      showToast("任务已删除", "info");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("btnCardDispatch").addEventListener("click", async () => {
    const id = document.getElementById("cardId").value.trim();
    if (!id) return;
    await triggerDispatch(id);
    await openCardModal(id);
  });

  document.getElementById("btnCardCancel").addEventListener("click", async () => {
    const id = document.getElementById("cardId").value.trim();
    if (!id) return;
    await triggerCancel(id);
    await openCardModal(id);
  });

  document.getElementById("btnCardSpeak").addEventListener("click", () => {
    const title = document.getElementById("cardTitle").value.trim();
    const summary = document.getElementById("cardSummaryBox").textContent.trim();
    const errText = document.getElementById("cardErrorBox").textContent.trim();
    const text = summary
      ? `任务「${title}」摘要：${summary}`
      : errText
      ? `任务「${title}」异常：${errText}`
      : `任务「${title}」当前暂无执行摘要。`;
    announcer.enqueue(
      {
        priority: "P1",
        text,
        engine: state.voiceSettings?.engine || "auto",
        speed: state.voiceSettings?.speed || 1.0,
        voice_id:
          state.voiceSettings?.agent_voices?.[document.getElementById("cardAssigneeId").value] ||
          state.voiceSettings?.default_voice_id ||
          null,
      },
      { force: true }
    );
  });

  document.getElementById("btnAddComment").addEventListener("click", async () => {
    const id = document.getElementById("cardId").value.trim();
    const input = document.getElementById("newCommentInput");
    const body = input.value.trim();
    if (!id || !body) return;
    try {
      await apiFetch(`/api/kanban/cards/${encodeURIComponent(id)}/comments`, {
        method: "POST",
        body: JSON.stringify({ body }),
      });
      input.value = "";
      await openCardModal(id);
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Save Board
  document.getElementById("boardForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const editId = document.getElementById("boardEditId").value.trim();
    const payload = {
      name: document.getElementById("boardName").value.trim(),
      description: document.getElementById("boardDesc").value.trim(),
      wip_limit_per_agent: Number(document.getElementById("boardWip").value || 1),
      auto_dispatch: document.getElementById("boardAutoDispatch").checked,
    };
    try {
      const saved = editId
        ? await apiFetch(`/api/kanban/boards/${encodeURIComponent(editId)}`, {
            method: "PATCH",
            body: JSON.stringify(payload),
          })
        : await apiFetch("/api/kanban/boards", {
            method: "POST",
            body: JSON.stringify(payload),
          });
      document.getElementById("boardModal").classList.add("hidden");
      await loadBootstrap(saved.id);
      showToast(editId ? "看板已更新" : "看板已创建", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("btnDeleteBoard").addEventListener("click", async () => {
    const editId = document.getElementById("boardEditId").value.trim();
    if (!editId || !window.confirm("确定删除该看板及其全部任务卡？")) return;
    try {
      await apiFetch(`/api/kanban/boards/${encodeURIComponent(editId)}`, { method: "DELETE" });
      document.getElementById("boardModal").classList.add("hidden");
      state.activeBoardId = null;
      await loadBootstrap(null);
      showToast("看板已删除", "info");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Save Voice Settings
  document.getElementById("voiceForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const agentVoices = {};
    document
      .getElementById("voiceAgentMap")
      .value.split("\n")
      .forEach((line) => {
        const idx = line.indexOf("=");
        if (idx > 0) {
          const k = line.slice(0, idx).trim();
          const v = line.slice(idx + 1).trim();
          if (k && v) agentVoices[k] = v;
        }
      });
    const payload = {
      enabled: true,
      engine: document.getElementById("voiceEngine").value,
      speed: Number(document.getElementById("voiceSpeed").value || 1.0),
      default_voice_id: document.getElementById("voiceDefaultId").value.trim(),
      coalesce_window_ms: Number(document.getElementById("voiceCoalesceMs").value || 4000),
      announce_p0: document.getElementById("voiceP0").checked,
      announce_p1: document.getElementById("voiceP1").checked,
      announce_p2: document.getElementById("voiceP2").checked,
      quiet_hours_enabled: document.getElementById("voiceQuietEnabled").checked,
      quiet_start: document.getElementById("voiceQuietStart").value || "23:00",
      quiet_end: document.getElementById("voiceQuietEnd").value || "08:00",
      agent_voices: agentVoices,
    };
    try {
      state.voiceSettings = await apiFetch("/api/kanban/voice/settings", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      document.getElementById("voiceModal").classList.add("hidden");
      showToast("语音播报配置已保存", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("btnTestVoice").addEventListener("click", async () => {
    try {
      const announcement = await apiFetch("/api/kanban/voice/test", {
        method: "POST",
        body: JSON.stringify({
          text: "Octop 看板语音播报测试正常，当前所有监控通道在线。",
        }),
      });
      announcer.enqueue(announcement, { force: true });
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

async function boot() {
  initTheme();
  bindStaticEvents();
  if (!getAuthToken()) {
    document.getElementById("authOverlay").classList.remove("hidden");
    return;
  }
  try {
    await loadBootstrap();
    connectWs();
    window.setInterval(() => void refreshTelemetry(), 15000);
  } catch (err) {
    showToast(err.message, "error");
  }
}

void boot();
