import { renderMarkdown } from "./markdown.js";
import { VoiceAnnouncer } from "./voice.js";
import {
  HAS_LOCAL_STORAGE,
  IS_EMBEDDED,
  IS_PLUGIN_APP_SANDBOX,
  apiFetch as bridgeApiFetch,
  fetchAssetDataUrl,
  getAuthToken,
  navigateHost,
  notifyHostReady,
  onHostContext,
  safeStorage,
  synthesizeTtsAudioUrl,
} from "./bridge.js";

const ROW_TOP_COLUMNS = [
  { key: "triage", label: "待梳理" },
  { key: "todo", label: "待办" },
  { key: "ready", label: "就绪" },
  { key: "in_progress", label: "执行中" },
];

const ROW_BOTTOM_COLUMNS = [
  { key: "review", label: "待验收" },
  { key: "blocked", label: "已阻塞" },
  { key: "done", label: "已完成" },
];

const ALL_COLUMNS = [...ROW_TOP_COLUMNS, ...ROW_BOTTOM_COLUMNS];

const PRIO_LABELS = {
  urgent: "紧急",
  high: "高",
  medium: "中",
  low: "低",
};

const PALETTE_BRAND = {
  rose: { light: "#000000", dark: "#ffffff", onLight: "#ffffff", onDark: "#0a0a0a" },
  crimson: { light: "#E85D75", dark: "#F08B9A", onLight: "#ffffff", onDark: "#0a0a0a" },
  tech: { light: "#4B74FA", dark: "#7294FF", onLight: "#ffffff", onDark: "#0a0a0a" },
  indigo: { light: "#6366F1", dark: "#818CF8", onLight: "#ffffff", onDark: "#0a0a0a" },
  teal: { light: "#0D9488", dark: "#2DD4BF", onLight: "#ffffff", onDark: "#0a0a0a" },
  violet: { light: "#7C3AED", dark: "#A78BFA", onLight: "#ffffff", onDark: "#0a0a0a" },
  emerald: { light: "#10B981", dark: "#34D399", onLight: "#ffffff", onDark: "#0a0a0a" },
  slate: { light: "#64748B", dark: "#94A3B8", onLight: "#ffffff", onDark: "#0a0a0a" },
};

const state = {
  user: null,
  boards: [],
  activeBoardId: null,
  cards: [],
  models: [],
  telemetry: null,
  voiceSettings: null,
  livePreviews: {},
  view: "kanban",
  layoutMode: safeStorage.getItem("octop_board_layout") || "two-row",
  feedOpen: safeStorage.getItem("octop_board_feed_open") === "1",
  feedUnread: 0,
  agentsStripCollapsed: safeStorage.getItem("octop_board_strip_collapsed") === "1",
  onlyActiveSessions: false,
  filterQuery: "",
  filterAgent: "",
  filterPriority: "",
  ws: null,
  wsReconnectTimer: null,
  wsConsecutiveFailures: 0,
  syncPollTimer: null,
  syncSeq: 0,
  syncInFlight: false,
  draggingCardId: null,
  activeDetailCardId: null,
  activeDetailComments: [],
  cardEditLocked: false,
  descPreviewMode: false,
  descBeforePolish: null,
  commentsRawMode: false,
};

// ---------------------------------------------------------------------------
// Auth, API & UI Preference Sync helpers (Dual-mode: Plugin App iframe & standalone)
// ---------------------------------------------------------------------------

async function apiFetch(path, options = {}) {
  try {
    return await bridgeApiFetch(path, options);
  } catch (err) {
    if (err?.status === 401 && !IS_PLUGIN_APP_SANDBOX) {
      document.getElementById("authOverlay")?.classList.remove("hidden");
    }
    throw err;
  }
}

function persistUiPrefs(patch) {
  void apiFetch("/api/board/ui-prefs", {
    method: "PUT",
    body: JSON.stringify(patch),
  }).catch(() => {
    /* best-effort persistence */
  });
}

// ---------------------------------------------------------------------------
// Authenticated Avatar Loader (supports standalone Bearer & sandbox dataUrl proxy)
// ---------------------------------------------------------------------------

const authAvatarCache = new Map(); // url -> objectUrl | dataUrl | "FAILED" | Promise

function needsAuthAvatarFetch(url) {
  if (typeof url !== "string") return false;
  if (url.startsWith("/api/")) return true;
  if (IS_PLUGIN_APP_SANDBOX && url.startsWith("/experts/avatars/")) return true;
  return false;
}

async function resolveAuthAvatar(url) {
  if (!url) return null;
  const cached = authAvatarCache.get(url);
  if (typeof cached === "string") {
    return cached === "FAILED" ? null : cached;
  }
  if (cached && typeof cached.then === "function") {
    return cached;
  }
  const promise = (async () => {
    try {
      const resolvedUrl = await fetchAssetDataUrl(url);
      if (!resolvedUrl) {
        authAvatarCache.set(url, "FAILED");
        return null;
      }
      authAvatarCache.set(url, resolvedUrl);
      return resolvedUrl;
    } catch {
      authAvatarCache.set(url, "FAILED");
      return null;
    }
  })();
  authAvatarCache.set(url, promise);
  return promise;
}

function hydrateAuthAvatars(root = document) {
  root.querySelectorAll(".agent-avatar[data-auth-avatar]").forEach((wrap) => {
    const url = wrap.dataset.authAvatar;
    if (!url || wrap.dataset.avatarHydrated === "1") return;
    wrap.dataset.avatarHydrated = "1";
    void resolveAuthAvatar(url).then((objUrl) => {
      if (!objUrl || !wrap.isConnected) return;
      const img = document.createElement("img");
      img.src = objUrl;
      img.alt = "";
      img.onerror = () => {
        img.remove();
      };
      wrap.textContent = "";
      wrap.appendChild(img);
    });
  });
}

function renderAvatarHtml(agent, fallbackName = "A") {
  const fallback = esc(agent?.icon || (agent?.name || fallbackName || "A").slice(0, 1).toUpperCase());
  const url = agent?.icon_url || "";
  if (url) {
    if (needsAuthAvatarFetch(url)) {
      const cached = authAvatarCache.get(url);
      if (typeof cached === "string" && cached !== "FAILED") {
        return `<span class="agent-avatar"><img src="${esc(cached)}" alt="" /></span>`;
      }
      if (cached !== "FAILED") {
        return `<span class="agent-avatar" data-auth-avatar="${esc(url)}">${fallback}</span>`;
      }
    } else {
      return `<span class="agent-avatar"><img src="${esc(url)}" alt="" onerror="this.remove()" /></span>`;
    }
  }
  return `<span class="agent-avatar">${fallback}</span>`;
}

if (IS_EMBEDDED) {
  document.documentElement.classList.add("is-embedded");
}

const LOCALE_TITLES = {
  zh: {
    title: "看板",
    subtitle: "多专家异步任务编排、实时会话监控与语音播报",
    tabKanban: "任务编排",
    tabSessions: "会话监控",
    newCard: "+ 新建任务",
  },
  en: {
    title: "Board",
    subtitle: "Multi-agent async task orchestration, live session monitor & voice announcer",
    tabKanban: "Agent Loop",
    tabSessions: "Sessions",
    newCard: "+ New Task",
  },
  ja: {
    title: "ボード",
    subtitle: "マルチエージェント非同期タスク編成・ライブセッション監視・音声通知",
    tabKanban: "タスク編成",
    tabSessions: "セッション",
    newCard: "+ 新規タスク",
  },
  ko: {
    title: "보드",
    subtitle: "멀티 에이전트 비동기 작업 오케스트레이션, 실시간 세션 모니터 및 음성 알림",
    tabKanban: "작업 오케스트레이션",
    tabSessions: "세션",
    newCard: "+ 새 작업",
  },
  fr: {
    title: "Tableau",
    subtitle: "Orchestration multi-agents, suivi des sessions et annonces vocales",
    tabKanban: "Agent Loop",
    tabSessions: "Sessions",
    newCard: "+ Nouvelle tâche",
  },
  de: {
    title: "Board",
    subtitle: "Multi-Agent-Aufgabenorchestrierung, Live-Sitzungsmonitor & Sprachansagen",
    tabKanban: "Agent Loop",
    tabSessions: "Sitzungen",
    newCard: "+ Neue Aufgabe",
  },
  es: {
    title: "Tablero",
    subtitle: "Orquestación multi-agente, monitor de sesiones y avisos de voz",
    tabKanban: "Agent Loop",
    tabSessions: "Sesiones",
    newCard: "+ Nueva tarea",
  },
};

function applyLocaleHeader(rawLocale) {
  const storedOctopLocale = safeStorage.getItem("octop:ui-locale");
  const base = String(
    rawLocale || storedOctopLocale || safeStorage.getItem("i18nextLng") || "zh",
  )
    .toLowerCase()
    .split(/[-_]/)[0];
  const copy = LOCALE_TITLES[base] || LOCALE_TITLES.zh;
  const titleEl = document.getElementById("pageTitle");
  const subEl = document.getElementById("pageSubtitle");
  const tabKanban = document.getElementById("tabKanban");
  const tabSessions = document.getElementById("tabSessions");
  const newBtn = document.getElementById("btnNewCard");
  if (titleEl) titleEl.textContent = copy.title;
  if (subEl) subEl.textContent = copy.subtitle;
  if (tabKanban) tabKanban.textContent = copy.tabKanban;
  if (tabSessions) {
    const badge = document.getElementById("sessionsActiveBadge");
    tabSessions.textContent = `${copy.tabSessions} `;
    if (badge) tabSessions.appendChild(badge);
  }
  if (newBtn) newBtn.textContent = copy.newCard;
  document.title = `${copy.title} · Octop`;
}

function applyHostContext(ctx) {
  if (!ctx || typeof ctx !== "object") return;
  if (ctx.theme === "dark" || ctx.theme === "light") {
    document.documentElement.setAttribute("data-theme", ctx.theme);
    const root = document.documentElement.style;
    if (ctx.palette === "custom" && /^#[0-9a-fA-F]{6}$/.test(ctx.customColor || "")) {
      root.setProperty("--fn-color-brand", ctx.customColor);
      root.setProperty("--fn-color-brand-hover", ctx.customColor);
      root.setProperty("--fn-on-brand", "#ffffff");
      root.setProperty("--fn-color-brand-bg", `${ctx.customColor}20`);
    } else if (ctx.palette) {
      const p = PALETTE_BRAND[ctx.palette] || PALETTE_BRAND.rose;
      const brand = ctx.theme === "dark" ? p.dark : p.light;
      const onBrand = ctx.theme === "dark" ? p.onDark : p.onLight;
      root.setProperty("--fn-color-brand", brand);
      root.setProperty("--fn-color-brand-hover", brand);
      root.setProperty("--fn-on-brand", onBrand);
    }
  }
  if (ctx.locale) {
    applyLocaleHeader(ctx.locale);
  }
}

onHostContext((ctx) => applyHostContext(ctx));

// ---------------------------------------------------------------------------
// Theme & Brand Palette sync with Octop Dashboard
// ---------------------------------------------------------------------------

function readOctopAppearance(userId) {
  if (!HAS_LOCAL_STORAGE) {
    return { preference: "system", palette: "rose", customColor: "" };
  }
  const keys = typeof userId === "number" ? [`theme:user:${userId}`, "theme"] : ["theme"];
  for (const key of keys) {
    const raw = safeStorage.getItem(key);
    if (!raw) continue;
    if (raw === "light" || raw === "dark" || raw === "system") {
      return { preference: raw, palette: "rose", customColor: "" };
    }
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") {
        return {
          preference: parsed.preference || "system",
          palette: parsed.palette || "rose",
          customColor: parsed.customColor || "",
        };
      }
    } catch { /* ignore */ }
  }
  return { preference: "system", palette: "rose", customColor: "" };
}

function applyOctopAppearance(userId = null) {
  if (IS_PLUGIN_APP_SANDBOX && document.documentElement.getAttribute("data-theme")) {
    return;
  }
  const override = safeStorage.getItem("octop_board_theme_override");
  const appearance = readOctopAppearance(userId);
  const pref = override || appearance.preference;
  const mode =
    pref === "dark" || pref === "light"
      ? pref
      : window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  document.documentElement.setAttribute("data-theme", mode);

  const root = document.documentElement.style;
  if (appearance.palette === "custom" && /^#[0-9a-fA-F]{6}$/.test(appearance.customColor || "")) {
    root.setProperty("--fn-color-brand", appearance.customColor);
    root.setProperty("--fn-color-brand-hover", appearance.customColor);
    root.setProperty("--fn-on-brand", "#ffffff");
    root.setProperty("--fn-color-brand-bg", `${appearance.customColor}20`);
  } else {
    const p = PALETTE_BRAND[appearance.palette] || PALETTE_BRAND.rose;
    const brand = mode === "dark" ? p.dark : p.light;
    const onBrand = mode === "dark" ? p.onDark : p.onLight;
    root.setProperty("--fn-color-brand", brand);
    root.setProperty("--fn-color-brand-hover", brand);
    root.setProperty("--fn-on-brand", onBrand);
  }
}

function toggleTheme() {
  const cur = document.documentElement.getAttribute("data-theme") || "light";
  const next = cur === "dark" ? "light" : "dark";
  safeStorage.setItem("octop_board_theme_override", next);
  applyOctopAppearance(state.user?.id ?? null);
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
  if (!ts) return "-";
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function fmtRelative(ts) {
  if (!ts) return "从未";
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (diff < 60) return `${diff}秒前`;
  if (diff < 3600) return `${Math.floor(diff / 60)}分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}小时前`;
  return `${Math.floor(diff / 86400)}天前`;
}

function esc(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function agentMap() {
  const map = new Map();
  for (const a of state.telemetry?.agents || []) {
    map.set(a.agent_id, a);
  }
  return map;
}

// ---------------------------------------------------------------------------
// Voice Announcer
// ---------------------------------------------------------------------------

const announcer = new VoiceAnnouncer({
  getToken: getAuthToken,
  synthesizeTts: synthesizeTtsAudioUrl,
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
      txt.title = currentText;
      banner.classList.remove("hidden");
    } else {
      txt.title = "";
      banner.classList.add("hidden");
    }
  },
  onError: (msg) => showToast(msg, "warn"),
});

// ---------------------------------------------------------------------------
// Data Loading & WebSocket
// ---------------------------------------------------------------------------

const VOICE_ENABLED_STORAGE_KEY = "octop_board_voice_enabled";

function restorePersistedVoiceState(uiPrefs = null) {
  const stored = safeStorage.getItem(VOICE_ENABLED_STORAGE_KEY);
  const prefEnabled =
    stored !== null
      ? stored === "1"
      : uiPrefs && typeof uiPrefs.voice_enabled === "boolean"
      ? uiPrefs.voice_enabled
      : false;
  const dbEnabled = state.voiceSettings?.enabled;
  if (prefEnabled && dbEnabled !== false) {
    if (announcer.muted) announcer.enablePersisted();
  } else if (stored === "0" || dbEnabled === false || !prefEnabled) {
    if (!announcer.muted) announcer.mute();
  }
}

function initFloatingTooltips() {
  const tip = document.createElement("div");
  tip.id = "boardTooltip";
  tip.className = "board-tooltip";
  tip.setAttribute("role", "tooltip");
  document.body.appendChild(tip);

  let activeTarget = null;
  const positionTip = (el) => {
    const rect = el.getBoundingClientRect();
    const tipRect = tip.getBoundingClientRect();
    const gap = 8;
    let top = rect.top - tipRect.height - gap;
    if (top < 8) {
      top = rect.bottom + gap;
    }
    let left = rect.left + (rect.width - tipRect.width) / 2;
    left = Math.max(8, Math.min(window.innerWidth - tipRect.width - 8, left));
    tip.style.top = `${Math.round(top)}px`;
    tip.style.left = `${Math.round(left)}px`;
  };
  const showTip = (el) => {
    const text = el?.getAttribute?.("data-tip");
    if (!text) return;
    activeTarget = el;
    tip.textContent = text;
    tip.classList.add("visible");
    positionTip(el);
  };
  const hideTip = () => {
    activeTarget = null;
    tip.classList.remove("visible");
  };

  document.addEventListener("mouseover", (e) => {
    const target = e.target.closest?.("[data-tip]");
    if (target) showTip(target);
    else if (activeTarget) hideTip();
  });
  document.addEventListener("mouseout", (e) => {
    if (!activeTarget) return;
    const related = e.relatedTarget?.closest?.("[data-tip]");
    if (related !== activeTarget) hideTip();
  });
  document.addEventListener("focusin", (e) => {
    const target = e.target.closest?.("[data-tip]");
    if (target) showTip(target);
  });
  document.addEventListener("focusout", () => hideTip());
  document.addEventListener("mousedown", () => hideTip());
  window.addEventListener(
    "scroll",
    () => {
      if (activeTarget) hideTip();
    },
    true,
  );
}

async function loadBootstrap(boardId = state.activeBoardId) {
  const qs = boardId ? `?board_id=${encodeURIComponent(boardId)}` : "";
  const data = await apiFetch(`/api/board/bootstrap${qs}`);
  document.getElementById("backendMissingOverlay")?.classList.add("hidden");
  state.user = data.user || null;
  if (state.user?.id != null && !IS_PLUGIN_APP_SANDBOX) {
    applyOctopAppearance(state.user.id);
  }
  state.boards = data.boards || [];
  state.activeBoardId = data.active_board?.id || null;
  state.cards = data.cards || [];
  state.models = data.models || [];
  state.telemetry = data.telemetry || null;
  state.voiceSettings = data.voice_settings || null;
  if (typeof data.sync_seq === "number" && data.sync_seq > state.syncSeq) {
    state.syncSeq = data.sync_seq;
  }
  const uiPrefs = data.ui_prefs || null;
  if (uiPrefs && !HAS_LOCAL_STORAGE) {
    if (uiPrefs.layout_mode === "two-row" || uiPrefs.layout_mode === "single-row") {
      state.layoutMode = uiPrefs.layout_mode;
      syncLayoutUI();
    }
    if (typeof uiPrefs.feed_open === "boolean") {
      state.feedOpen = uiPrefs.feed_open;
      syncFeedPanelUI();
    }
    if (typeof uiPrefs.strip_collapsed === "boolean") {
      state.agentsStripCollapsed = uiPrefs.strip_collapsed;
      syncStripUI();
    }
  }
  restorePersistedVoiceState(uiPrefs);
  renderAll();
}

async function refreshTelemetry() {
  if (!state.activeBoardId) return;
  try {
    state.telemetry = await apiFetch(
      `/api/board/telemetry?board_id=${encodeURIComponent(state.activeBoardId)}`
    );
    renderTelemetry();
    renderFeed();
    if (state.view === "sessions") renderSessions();
  } catch { /* ignore background refresh errors */ }
}

function stopSyncPolling() {
  if (state.syncPollTimer) {
    window.clearInterval(state.syncPollTimer);
    state.syncPollTimer = null;
  }
}

async function pollIncrementalSync() {
  if (state.syncInFlight) return;
  state.syncInFlight = true;
  try {
    const qs = new URLSearchParams({ since: String(state.syncSeq || 0) });
    if (state.activeBoardId) qs.set("board_id", state.activeBoardId);
    const res = await apiFetch(`/api/board/sync?${qs.toString()}`);
    if (typeof res?.seq === "number" && res.seq > state.syncSeq) {
      state.syncSeq = res.seq;
    }
    for (const frame of res?.frames || []) {
      handleWsMessage(frame);
    }
    const badge = document.getElementById("wsBadge");
    const text = document.getElementById("wsBadgeText");
    if (badge && text && (!state.ws || state.ws.readyState !== WebSocket.OPEN)) {
      badge.className = "ws-pill ws-online";
      text.textContent = "轮询同步";
    }
  } catch {
    /* keep polling */
  } finally {
    state.syncInFlight = false;
  }
}

function startSyncPolling() {
  if (state.syncPollTimer) return;
  const badge = document.getElementById("wsBadge");
  const text = document.getElementById("wsBadgeText");
  if (badge && text) {
    badge.className = "ws-pill ws-online";
    text.textContent = "轮询同步";
  }
  void pollIncrementalSync();
  state.syncPollTimer = window.setInterval(() => void pollIncrementalSync(), 2500);
}

async function resolveWsUrl() {
  if (IS_PLUGIN_APP_SANDBOX) {
    const res = await apiFetch("/api/board/ws-ticket", { method: "POST" });
    return res?.ws_url || "";
  }
  const token = getAuthToken();
  if (!token) return "";
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${location.host}/ws/board?token=${encodeURIComponent(token)}`;
}

async function connectWs() {
  const badge = document.getElementById("wsBadge");
  const text = document.getElementById("wsBadgeText");
  if (!IS_PLUGIN_APP_SANDBOX && !getAuthToken()) {
    badge.className = "ws-pill ws-offline";
    text.textContent = "未登录";
    return;
  }
  if (state.ws) {
    try { state.ws.close(); } catch { /* ignore */ }
    state.ws = null;
  }
  if (!state.syncPollTimer) {
    badge.className = "ws-pill ws-connecting";
    text.textContent = "连接中";
  }

  let url = "";
  try {
    url = await resolveWsUrl();
  } catch {
    state.wsConsecutiveFailures += 1;
    startSyncPolling();
    clearTimeout(state.wsReconnectTimer);
    state.wsReconnectTimer = window.setTimeout(() => void connectWs(), 30000);
    return;
  }
  if (!url) {
    startSyncPolling();
    return;
  }

  let opened = false;
  let ws;
  try {
    ws = new WebSocket(url);
  } catch {
    state.wsConsecutiveFailures += 1;
    startSyncPolling();
    clearTimeout(state.wsReconnectTimer);
    state.wsReconnectTimer = window.setTimeout(() => void connectWs(), 30000);
    return;
  }
  state.ws = ws;

  ws.onopen = () => {
    opened = true;
    state.wsConsecutiveFailures = 0;
    stopSyncPolling();
    badge.className = "ws-pill ws-online";
    text.textContent = "在线";
    // Catch up any frames missed while reconnecting.
    void pollIncrementalSync();
  };

  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (typeof msg?.seq === "number") {
        if (msg.seq <= state.syncSeq && msg.type !== "connected") return;
        state.syncSeq = Math.max(state.syncSeq, msg.seq);
      }
      handleWsMessage(msg);
    } catch { /* ignore */ }
  };

  ws.onclose = () => {
    if (state.ws !== ws) return;
    state.ws = null;
    if (!opened) {
      state.wsConsecutiveFailures += 1;
    }
    // Seamless fallback to incremental sync polling when WS cannot connect or drops.
    if (IS_PLUGIN_APP_SANDBOX || state.wsConsecutiveFailures >= 2) {
      startSyncPolling();
    } else {
      badge.className = "ws-pill ws-offline";
      text.textContent = "已断开";
    }
    const retryMs = state.wsConsecutiveFailures >= 2 ? 30000 : 3500;
    clearTimeout(state.wsReconnectTimer);
    state.wsReconnectTimer = window.setTimeout(() => void connectWs(), retryMs);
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
      if (!state.feedOpen) {
        state.feedUnread += 1;
        syncFeedPanelUI();
      }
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
// Layout & Panel UI Sync
// ---------------------------------------------------------------------------

function syncLayoutUI() {
  const boardEl = document.getElementById("kanbanView");
  const btn = document.getElementById("btnLayoutToggle");
  const isTwoRow = state.layoutMode !== "single-row";
  boardEl.classList.toggle("layout-two-row", isTwoRow);
  boardEl.classList.toggle("layout-single-row", !isTwoRow);
  btn.textContent = isTwoRow ? "两排视图" : "单排视图";
}

function syncFeedPanelUI() {
  const panel = document.getElementById("feedPanel");
  const edge = document.getElementById("btnFeedEdgeOpen");
  const badge = document.getElementById("feedUnreadBadge");
  panel.classList.toggle("collapsed", !state.feedOpen);
  edge.classList.toggle("hidden", state.feedOpen);
  if (state.feedOpen) {
    state.feedUnread = 0;
  }
  badge.textContent = String(state.feedUnread);
  badge.classList.toggle("hidden", state.feedUnread <= 0);
}

function setFeedOpen(open) {
  state.feedOpen = Boolean(open);
  safeStorage.setItem("octop_board_feed_open", state.feedOpen ? "1" : "0");
  persistUiPrefs({ feed_open: state.feedOpen });
  syncFeedPanelUI();
}

function syncStripUI() {
  const strip = document.getElementById("telemetryStrip");
  const btn = document.getElementById("btnToggleStrip");
  strip.classList.toggle("agents-collapsed", state.agentsStripCollapsed);
  btn.textContent = state.agentsStripCollapsed ? "展开专家栏" : "收起专家栏";
}

function setView(viewName) {
  state.view = viewName === "sessions" ? "sessions" : "kanban";
  document.getElementById("tabKanban").classList.toggle("active", state.view === "kanban");
  document.getElementById("tabSessions").classList.toggle("active", state.view === "sessions");
  document.getElementById("kanbanView").classList.toggle("hidden", state.view !== "kanban");
  document.getElementById("sessionsView").classList.toggle("hidden", state.view !== "sessions");
  document.getElementById("btnLayoutToggle").classList.toggle("hidden", state.view !== "kanban");
  document.getElementById("filterPriority").classList.toggle("hidden", state.view !== "kanban");
  if (state.view === "sessions") {
    renderSessions();
  }
}

// ---------------------------------------------------------------------------
// Renderers
// ---------------------------------------------------------------------------

function renderAll() {
  syncLayoutUI();
  syncFeedPanelUI();
  syncStripUI();
  renderBoardSelector();
  renderAgentFilters();
  renderTelemetry();
  renderBoard();
  renderSessions();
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
          )} (${a.state === "running" ? "在线" : a.state})</option>`
      )
      .join("");
}

function renderTelemetry() {
  const t = state.telemetry;
  if (!t) return;
  const s = t.summary || {};

  document.getElementById("kpiAgents").textContent = `${s.agents_online ?? 0} / ${s.agents_busy ?? 0}`;
  document.getElementById("kpiActive").textContent = `${s.cards_in_progress ?? 0} / ${s.cards_review ?? 0}`;
  document.getElementById("kpiBlocked").textContent = String(s.cards_blocked ?? 0);
  document.getElementById("kpiBlockedWrap").classList.toggle("has-alert", (s.cards_blocked ?? 0) > 0);
  document.getElementById("kpiSessions").textContent = `${s.sessions_active ?? 0} / ${s.sessions_total ?? 0}`;
  document.getElementById("kpiTokens").textContent = `${fmtTokens(t.usage?.today?.total_tokens)} / ${fmtTokens(
    t.usage?.last_7d?.total_tokens
  )}`;
  document.getElementById("kpiCron").textContent = `${t.cron?.enabled ?? 0} / ${t.cron?.total ?? 0}`;

  const sessBadge = document.getElementById("sessionsActiveBadge");
  const activeCount = Number(s.sessions_active || 0);
  sessBadge.textContent = String(activeCount);
  sessBadge.classList.toggle("hidden", activeCount <= 0);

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
      const metaHtml = runningTitle
        ? `<span class="agent-meta-pill">⚡ ${esc(runningTitle.slice(0, 18))}</span>`
        : a.active_session_count > 0
        ? `<span class="agent-meta-pill">对话中 · ${a.active_session_count}</span>`
        : a.recent_session_count > 0
        ? `<span class="agent-meta-muted">${a.recent_session_count} 会话</span>`
        : "";
      return `
        <div class="agent-chip ${selected}" data-agent-filter="${esc(a.agent_id)}" title="${esc(
        `${a.name} · ${a.state}${a.default_model ? ` · ${a.default_model}` : ""}`
      )}">
          ${renderAvatarHtml(a, a.name)}
          <span class="agent-dot ${dotCls}"></span>
          <span>${esc(a.name)}</span>
          ${metaHtml}
        </div>`;
    })
    .join("");
  hydrateAuthAvatars(rail);
}

function getFilteredCards() {
  const q = state.filterQuery.trim().toLowerCase();
  return state.cards.filter((c) => {
    if (state.filterAgent && c.assignee_id !== state.filterAgent) return false;
    if (state.filterPriority && c.priority !== state.filterPriority) return false;
    if (q) {
      const hay = [c.title, c.description, c.assignee_name, c.assignee_id, ...(c.tags || [])]
        .join(" ")
        .toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function renderColumnHtml(col, filtered, agentsById) {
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
        ${
          colCards.length
            ? colCards.map((c) => renderCardHtml(c, agentsById)).join("")
            : `<div class="column-empty">拖拽任务至此，或点击右上角 + 新建</div>`
        }
      </div>
    </div>`;
}

function renderBoard() {
  const container = document.getElementById("kanbanView");
  const filtered = getFilteredCards();
  const agentsById = agentMap();

  container.innerHTML = `
    <div class="board-row board-row-top">
      ${ROW_TOP_COLUMNS.map((col) => renderColumnHtml(col, filtered, agentsById)).join("")}
    </div>
    <div class="board-row board-row-bottom">
      ${ROW_BOTTOM_COLUMNS.map((col) => renderColumnHtml(col, filtered, agentsById)).join("")}
    </div>`;

  hydrateAuthAvatars(container);
  bindDragAndCardEvents();
}

function renderCardHtml(c, agentsById) {
  const live = state.livePreviews[c.id];
  const isRunning = c.run_status === "running" || c.run_status === "queued" || c.run_status === "decomposing";
  const isFailed = c.run_status === "failed";
  const agent = agentsById.get(c.assignee_id);
  const assigneeLabel =
    c.assignee_type === "agent"
      ? c.assignee_name || c.assignee_id
      : c.assignee_type === "human"
      ? "人工处理"
      : "未指派";
  const tokens = c.usage?.total_tokens ? ` · ${fmtTokens(c.usage.total_tokens)}` : "";

  return `
    <article class="card ${isRunning ? "running" : ""} ${isFailed ? "failed" : ""}"
             draggable="true" data-card-id="${esc(c.id)}">
      <div class="card-top">
        <div class="card-title">${esc(c.title)}</div>
        <span class="prio-badge prio-${esc(c.priority)}">${PRIO_LABELS[c.priority] || c.priority}</span>
      </div>
      ${
        c.run_status === "decomposing"
          ? `<div class="card-stream-live">🪄 正在智能拆解子任务…</div>`
          : live && (live.text || live.tool)
          ? `<div class="card-stream-live">${live.tool ? `🔧 ${esc(live.tool)} ` : ""}${esc(
              live.text || "执行中…"
            )}</div>`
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
        <span class="card-assignee" title="${esc(assigneeLabel + tokens)}">
          ${c.assignee_type === "agent" ? renderAvatarHtml(agent, assigneeLabel) : ""}
          <span>${esc(assigneeLabel)}${esc(tokens)}</span>
        </span>
        <div class="card-quick-actions">
          ${
            c.column === "triage" && !isRunning
              ? `<button class="btn btn-ghost btn-xs" data-decompose-id="${esc(c.id)}" data-tip="AI 拆解">🪄</button>`
              : ""
          }
          ${
            c.assignee_type === "agent" && !isRunning && c.column !== "done"
              ? `<button class="btn btn-ghost btn-xs" data-dispatch-id="${esc(c.id)}" data-tip="派发执行">▶</button>`
              : ""
          }
          ${
            !isRunning && c.column !== "done"
              ? `<button class="btn btn-ghost btn-xs" data-complete-id="${esc(c.id)}" data-tip="标记完成">✓</button>`
              : ""
          }
          ${
            isRunning && c.run_status !== "decomposing"
              ? `<button class="btn btn-warn btn-xs" data-cancel-id="${esc(c.id)}" data-tip="停止执行">■</button>`
              : ""
          }
          ${
            c.thread_id && c.assignee_id
              ? `<a class="btn btn-ghost btn-xs" href="/chat/${encodeURIComponent(
                  c.assignee_id
                )}/${encodeURIComponent(c.thread_id)}" target="_blank" rel="noopener" data-tip="打开会话" data-stop-click="1">↗</a>`
              : ""
          }
        </div>
      </div>
    </article>`;
}

function renderSessions() {
  const listEl = document.getElementById("sessionsList");
  const all = state.telemetry?.sessions || [];
  const agentsById = agentMap();
  const q = state.filterQuery.trim().toLowerCase();

  const filtered = all.filter((s) => {
    if (state.onlyActiveSessions && !s.active) return false;
    if (state.filterAgent && s.agent_id !== state.filterAgent) return false;
    if (q) {
      const hay = `${s.title} ${s.agent_name} ${s.agent_id} ${s.channel_type} ${s.thread_id}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!filtered.length) {
    listEl.innerHTML = `<div class="muted">暂无匹配的专家会话记录</div>`;
    return;
  }

  listEl.innerHTML = filtered
    .map((s) => {
      const agent = agentsById.get(s.agent_id);
      const colLabel = ALL_COLUMNS.find((c) => c.key === s.linked_card_column)?.label || s.linked_card_column;
      return `
        <div class="session-card ${s.active ? "is-active" : ""}">
          <div class="session-card-head">
            <div class="session-agent">
              ${renderAvatarHtml(agent, s.agent_name)}
              <span>${esc(s.agent_name)}</span>
            </div>
            <span class="session-status-pill ${s.active ? "active" : "idle"}">
              <span class="agent-dot ${s.active ? "busy" : "running"}"></span>
              ${s.active ? "对话进行中" : "空闲"}
            </span>
          </div>
          <div class="session-title">${esc(s.title)}</div>
          <div class="session-meta">
            <span>通道: ${esc(s.channel_type)}</span>
            <span>活跃: ${esc(fmtRelative(s.last_active || s.created_at))}</span>
            <span>Token: ${esc(fmtTokens(s.total_tokens))}</span>
          </div>
          <div class="session-actions">
            <div>
              ${
                s.linked_card_id
                  ? `<button class="btn btn-ghost btn-xs" data-open-card="${esc(
                      s.linked_card_id
                    )}">已关联看板 · ${esc(colLabel)}</button>`
                  : `<button class="btn btn-outline btn-xs" data-promote-agent="${esc(
                      s.agent_id
                    )}" data-promote-thread="${esc(s.thread_id)}" data-promote-title="${esc(
                      s.title
                    )}">+ 转为看板任务</button>`
              }
            </div>
            <a class="btn btn-primary btn-xs" href="/chat/${encodeURIComponent(
              s.agent_id
            )}/${encodeURIComponent(s.thread_id)}" target="_blank" rel="noopener">打开会话 ↗</a>
          </div>
        </div>`;
    })
    .join("");

  hydrateAuthAvatars(listEl);

  listEl.querySelectorAll("[data-open-card]").forEach((btn) => {
    btn.addEventListener("click", () => void openCardModal(btn.dataset.openCard));
  });
  listEl.querySelectorAll("[data-promote-thread]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const card = await apiFetch("/api/board/sessions/promote", {
          method: "POST",
          body: JSON.stringify({
            board_id: state.activeBoardId,
            agent_id: btn.dataset.promoteAgent,
            thread_id: btn.dataset.promoteThread,
            title: btn.dataset.promoteTitle,
          }),
        });
        upsertCardInState(card);
        renderBoard();
        await refreshTelemetry();
        showToast(`已将「${card.title}」转为看板任务`, "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });
}

function renderFeed() {
  const list = document.getElementById("feedList");
  const events = state.telemetry?.events || [];
  document.getElementById("feedCountLabel").textContent = String(events.length);
  if (!events.length) {
    list.innerHTML = `<div class="muted" style="padding:12px;text-align:center;">暂无活动记录</div>`;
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
// Drag & Drop + Card Actions
// ---------------------------------------------------------------------------

function bindDragAndCardEvents() {
  document.querySelectorAll("[data-quick-add]").forEach((btn) => {
    btn.addEventListener("click", () => openNewCardModal(btn.dataset.quickAdd));
  });

  document.querySelectorAll(".card").forEach((el) => {
    const cid = el.dataset.cardId;
    el.addEventListener("click", (e) => {
      if (
        e.target.closest(
          "[data-dispatch-id],[data-cancel-id],[data-complete-id],[data-decompose-id],[data-stop-click]"
        )
      ) {
        return;
      }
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

  document.querySelectorAll("[data-complete-id]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await triggerComplete(btn.dataset.completeId);
    });
  });

  document.querySelectorAll("[data-decompose-id]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await triggerDecompose(btn.dataset.decomposeId);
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
        const updated = await apiFetch(`/api/board/cards/${encodeURIComponent(cid)}`, {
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

async function triggerDispatch(cardId, extraPayload = null) {
  try {
    const updated = await apiFetch(`/api/board/cards/${encodeURIComponent(cardId)}/dispatch`, {
      method: "POST",
      ...(extraPayload ? { body: JSON.stringify(extraPayload) } : {}),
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
    const updated = await apiFetch(`/api/board/cards/${encodeURIComponent(cardId)}/cancel`, {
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

async function triggerComplete(cardId, summary = "") {
  try {
    const updated = await apiFetch(`/api/board/cards/${encodeURIComponent(cardId)}/complete`, {
      method: "POST",
      body: JSON.stringify({ summary }),
    });
    upsertCardInState(updated);
    renderBoard();
    void refreshTelemetry();
    showToast(`任务「${updated.title}」已标记为已完成`, "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function triggerDecompose(cardId, extraGuidance = "") {
  try {
    showToast("正在调用 AI 智能拆解子任务…", "info");
    const res = await apiFetch(`/api/board/cards/${encodeURIComponent(cardId)}/decompose`, {
      method: "POST",
      body: JSON.stringify({ extra_guidance: extraGuidance }),
    });
    if (res.parent) upsertCardInState(res.parent);
    for (const child of res.children || []) {
      upsertCardInState(child);
    }
    renderBoard();
    void refreshTelemetry();
    showToast(`拆解完成：共生成 ${(res.children || []).length} 项待办子任务`, "success");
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

function populateModelSelect(selectedRef = "") {
  const sel = document.getElementById("cardModelRef");
  const groups = new Map();
  let foundSelected = !selectedRef;
  for (const m of state.models || []) {
    const key = m.provider_label || m.provider_name || "Models";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(m);
    if (m.ref === selectedRef) foundSelected = true;
  }

  let html = `<option value="">跟随专家默认模型</option>`;
  if (!foundSelected && selectedRef) {
    html += `<option value="${esc(selectedRef)}" selected>${esc(selectedRef)} (当前设置)</option>`;
  }
  for (const [groupLabel, items] of groups.entries()) {
    html += `<optgroup label="${esc(groupLabel)}">`;
    for (const m of items) {
      const display = m.name && m.name !== m.model ? `${m.name} (${m.model})` : m.model;
      html += `<option value="${esc(m.ref)}" ${m.ref === selectedRef ? "selected" : ""}>${esc(
        display
      )}</option>`;
    }
    html += `</optgroup>`;
  }
  sel.innerHTML = html;
  sel.value = selectedRef || "";
}

function toggleAgentPickerVisibility() {
  const type = document.getElementById("cardAssigneeType").value;
  document.getElementById("cardAgentPickerWrap").classList.toggle("hidden", type !== "agent");
}

function syncDescPreviewUI() {
  const ta = document.getElementById("cardDescription");
  const preview = document.getElementById("cardDescriptionPreview");
  const btn = document.getElementById("btnDescPreviewToggle");
  const showPreview = state.descPreviewMode || state.cardEditLocked;
  if (showPreview) {
    preview.innerHTML =
      renderMarkdown(ta.value) || `<span class="muted">暂无任务说明</span>`;
    preview.classList.remove("hidden");
    ta.classList.add("hidden");
    btn.textContent = "编辑源码";
  } else {
    preview.classList.add("hidden");
    ta.classList.remove("hidden");
    btn.textContent = "MD 预览";
  }
  btn.classList.toggle("hidden", state.cardEditLocked);
}

function setCardEditLocked(locked) {
  state.cardEditLocked = Boolean(locked);
  const form = document.getElementById("cardForm");
  const badge = document.getElementById("cardLockBadge");
  const toggleBtn = document.getElementById("btnToggleCardEdit");
  const saveBtn = document.getElementById("btnSaveCard");
  const polishBtn = document.getElementById("btnDescPolish");
  const undoBtn = document.getElementById("btnDescUndoPolish");

  form.classList.toggle("is-locked", state.cardEditLocked);
  badge.classList.toggle("hidden", !state.cardEditLocked);
  toggleBtn.textContent = state.cardEditLocked ? "✎ 修改任务" : "完成编辑";
  saveBtn.classList.toggle("hidden", state.cardEditLocked);
  polishBtn.classList.toggle("hidden", state.cardEditLocked);
  if (state.cardEditLocked) {
    undoBtn.classList.add("hidden");
  }
  syncDescPreviewUI();
}

function renderCommentsList() {
  const comments = state.activeDetailComments || [];
  const toggleBtn = document.getElementById("btnCommentsMdToggle");
  toggleBtn.textContent = state.commentsRawMode ? "Markdown 预览" : "切换原文";

  document.getElementById("cardCommentsList").innerHTML = comments.length
    ? comments
        .map((cm) => {
          const bodyHtml = state.commentsRawMode
            ? `<div class="comment-body raw-mode">${esc(cm.body)}</div>`
            : `<div class="comment-body md-content">${renderMarkdown(cm.body)}</div>`;
          return `
            <div class="comment-item">
              <div class="comment-meta">
                <span>${cm.author_type === "agent" ? "🤖" : "👤"} ${esc(cm.author_name || cm.author_type)}</span>
                <span>${fmtTime(cm.created_at)}</span>
              </div>
              ${bodyHtml}
            </div>`;
        })
        .join("")
    : `<div class="muted">暂无评论</div>`;
}

function openNewCardModal(defaultColumn = "todo") {
  state.activeDetailCardId = null;
  state.activeDetailComments = [];
  state.descPreviewMode = false;
  state.descBeforePolish = null;

  document.getElementById("cardModalTitle").textContent = "新建任务";
  document.getElementById("btnToggleCardEdit").classList.add("hidden");
  document.getElementById("cardLockBadge").classList.add("hidden");
  document.getElementById("btnDescUndoPolish").classList.add("hidden");

  document.getElementById("cardId").value = "";
  document.getElementById("cardTitle").value = "";
  document.getElementById("cardDescription").value = "";
  document.getElementById("cardColumn").value = defaultColumn;
  document.getElementById("cardPriority").value = "medium";
  document.getElementById("cardAssigneeType").value = "agent";
  populateCardAgentSelect(state.filterAgent || "");
  populateModelSelect("");
  toggleAgentPickerVisibility();
  document.getElementById("cardTags").value = "";
  document.getElementById("cardDependsOn").value = "";
  document.getElementById("cardAutoDispatch").checked = true;
  document.getElementById("cardAllowAllTools").checked = false;

  document.getElementById("cardRuntimeSection").classList.add("hidden");
  document.getElementById("btnDeleteCard").classList.add("hidden");
  setCardEditLocked(false);

  document.getElementById("cardModal").classList.remove("hidden");
  document.getElementById("cardTitle").focus();
}

async function openCardModal(cardId) {
  try {
    const card = await apiFetch(`/api/board/cards/${encodeURIComponent(cardId)}`);
    state.activeDetailCardId = card.id;
    state.activeDetailComments = card.comments || [];
    state.descPreviewMode = false;
    state.descBeforePolish = null;
    document.getElementById("btnDescUndoPolish").classList.add("hidden");

    document.getElementById("cardModalTitle").textContent = `任务详情 · ${card.id}`;
    document.getElementById("cardId").value = card.id;
    document.getElementById("cardTitle").value = card.title;
    document.getElementById("cardDescription").value = card.description || "";
    document.getElementById("cardColumn").value = card.column;
    document.getElementById("cardPriority").value = card.priority;
    document.getElementById("cardAssigneeType").value = card.assignee_type;
    populateCardAgentSelect(card.assignee_id || "");
    populateModelSelect(card.model_ref || "");
    toggleAgentPickerVisibility();
    document.getElementById("cardTags").value = (card.tags || []).join(", ");
    document.getElementById("cardDependsOn").value = (card.depends_on || []).join(", ");
    document.getElementById("cardAutoDispatch").checked = Boolean(card.auto_dispatch);
    document.getElementById("cardAllowAllTools").checked = Boolean(card.allow_all_tools);
    document.getElementById("cardActionNote").value = "";

    document.getElementById("cardRuntimeSection").classList.remove("hidden");
    document.getElementById("btnDeleteCard").classList.remove("hidden");

    // Review / Done default to clean read-only review view, with one-click unlock to edit
    const isReviewOrDone = card.column === "review" || card.column === "done";
    const toggleEditBtn = document.getElementById("btnToggleCardEdit");
    toggleEditBtn.classList.toggle("hidden", !isReviewOrDone);
    document.getElementById("cardLockBadge").textContent =
      card.column === "done" ? "已完成 · 只读" : "待验收 · 只读";
    setCardEditLocked(isReviewOrDone);

    const tokText = card.usage?.total_tokens ? `Token: ${fmtTokens(card.usage.total_tokens)}` : "Token: 0";
    document.getElementById("cardRuntimeMeta").innerHTML = `
      <span>状态: <strong>${esc(card.run_status)}</strong></span>
      <span>执行次数: ${card.run_count}</span>
      <span>${esc(tokText)}</span>
      ${card.thread_id ? `<span>会话: <code>${esc(card.thread_id)}</code></span>` : ""}
    `;

    const summaryBox = document.getElementById("cardSummaryBox");
    if (card.last_summary) {
      summaryBox.innerHTML = renderMarkdown(card.last_summary);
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
    const decomposeBtn = document.getElementById("btnCardDecompose");
    decomposeBtn.classList.toggle("hidden", card.column !== "triage" || isRunning);

    const dispatchBtn = document.getElementById("btnCardDispatch");
    dispatchBtn.classList.toggle("hidden", isRunning);
    dispatchBtn.textContent =
      card.column === "review" ? "↩ 附指令打回重派" : "▶ 派发给专家执行";

    document.getElementById("btnCardCancel").classList.toggle("hidden", !isRunning);

    const completeBtn = document.getElementById("btnCardComplete");
    completeBtn.classList.toggle("hidden", card.column === "done" || isRunning);
    completeBtn.textContent =
      card.column === "review" ? "✓ 验收通过（已完成）" : "✓ 标记已完成";

    const chatBtn = document.getElementById("btnCardOpenChat");
    if (card.thread_id && card.assignee_id) {
      chatBtn.href = `/chat/${encodeURIComponent(card.assignee_id)}/${encodeURIComponent(card.thread_id)}`;
      chatBtn.classList.remove("hidden");
    } else {
      chatBtn.classList.add("hidden");
    }

    renderCommentsList();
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

  const triageSel = document.getElementById("boardTriageAgent");
  const agents = state.telemetry?.agents || [];
  const selectedTriage = editingBoard?.triage_agent_id || "";
  triageSel.innerHTML =
    `<option value="">自动（使用宿主默认模型）</option>` +
    agents
      .map(
        (a) =>
          `<option value="${esc(a.agent_id)}" ${a.agent_id === selectedTriage ? "selected" : ""}>${esc(
            a.name
          )}</option>`
      )
      .join("");
  document.getElementById("boardTriageAuto").checked = Boolean(editingBoard?.triage_auto_decompose);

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
// Static Events Wiring
// ---------------------------------------------------------------------------

function bindStaticEvents() {
  document.querySelectorAll("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById(btn.dataset.close).classList.add("hidden");
      if (btn.dataset.close === "cardModal") state.activeDetailCardId = null;
    });
  });

  const themeBtn = document.getElementById("btnThemeToggle");
  if (themeBtn) themeBtn.addEventListener("click", toggleTheme);

  // In embedded Dashboard mode, route /chat/... links through the parent Octop SPA.
  if (IS_EMBEDDED) {
    document.addEventListener("click", (event) => {
      const link = event.target.closest?.("a[href]");
      if (!link) return;
      const href = link.getAttribute("href") || "";
      if (href.startsWith("/chat/") || href === "/chat") {
        event.preventDefault();
        navigateHost(href);
      }
    });
  }
  applyLocaleHeader();
  initFloatingTooltips();
  if (safeStorage.getItem(VOICE_ENABLED_STORAGE_KEY) === "1") {
    announcer.enablePersisted();
  }

  document.querySelectorAll("[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => setView(btn.dataset.view));
  });

  document.getElementById("btnLayoutToggle").addEventListener("click", () => {
    state.layoutMode = state.layoutMode === "two-row" ? "single-row" : "two-row";
    safeStorage.setItem("octop_board_layout", state.layoutMode);
    persistUiPrefs({ layout_mode: state.layoutMode });
    syncLayoutUI();
  });

  document.getElementById("btnToggleStrip").addEventListener("click", () => {
    state.agentsStripCollapsed = !state.agentsStripCollapsed;
    safeStorage.setItem("octop_board_strip_collapsed", state.agentsStripCollapsed ? "1" : "0");
    persistUiPrefs({ strip_collapsed: state.agentsStripCollapsed });
    syncStripUI();
  });

  document.getElementById("btnToggleFeed").addEventListener("click", () => setFeedOpen(!state.feedOpen));
  document.getElementById("btnCloseFeed").addEventListener("click", () => setFeedOpen(false));
  document.getElementById("btnFeedEdgeOpen").addEventListener("click", () => setFeedOpen(true));

  document.getElementById("btnRefreshAll").addEventListener("click", () => void loadBootstrap());
  document.getElementById("btnRefreshSessions").addEventListener("click", () => void refreshTelemetry());
  document.getElementById("onlyActiveSessions").addEventListener("change", (e) => {
    state.onlyActiveSessions = e.target.checked;
    renderSessions();
  });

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
    if (state.view === "sessions") renderSessions();
  });
  document.getElementById("filterAgent").addEventListener("change", (e) => {
    state.filterAgent = e.target.value;
    renderTelemetry();
    renderBoard();
    if (state.view === "sessions") renderSessions();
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
    if (state.view === "sessions") renderSessions();
  });

  document.getElementById("btnVoiceToggle").addEventListener("click", async () => {
    const active = announcer.toggle();
    safeStorage.setItem(VOICE_ENABLED_STORAGE_KEY, active ? "1" : "0");
    persistUiPrefs({ voice_enabled: active });
    showToast(active ? "语音播报已开启（状态已保存）" : "语音播报已静音（状态已保存）", "info");
    try {
      const payload = { ...(state.voiceSettings || {}), enabled: active };
      state.voiceSettings = await apiFetch("/api/board/voice/settings", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
    } catch {
      /* preference already persisted locally */
    }
  });
  document.getElementById("btnStopSpeaking").addEventListener("click", () => announcer.stopCurrent());
  document.getElementById("btnVoiceSettings").addEventListener("click", openVoiceModal);
  document.getElementById("voiceSpeed").addEventListener("input", (e) => {
    document.getElementById("voiceSpeedVal").textContent = e.target.value;
  });

  document.getElementById("cardAssigneeType").addEventListener("change", toggleAgentPickerVisibility);

  // Card modal: lock toggle, description preview, AI polish, undo polish, comments MD toggle
  document.getElementById("btnToggleCardEdit").addEventListener("click", () => {
    setCardEditLocked(!state.cardEditLocked);
  });

  document.getElementById("btnDescPreviewToggle").addEventListener("click", () => {
    state.descPreviewMode = !state.descPreviewMode;
    syncDescPreviewUI();
  });

  document.getElementById("btnDescPolish").addEventListener("click", async () => {
    const btn = document.getElementById("btnDescPolish");
    const ta = document.getElementById("cardDescription");
    const title = document.getElementById("cardTitle").value.trim();
    const draft = ta.value.trim();
    if (!title && !draft) {
      showToast("请先输入任务标题或草稿再使用 AI 润色", "warn");
      return;
    }
    const prev = ta.value;
    btn.disabled = true;
    btn.textContent = "✨ 润色中…";
    try {
      const res = await apiFetch("/api/board/polish", {
        method: "POST",
        body: JSON.stringify({
          title,
          draft,
          model_ref: document.getElementById("cardModelRef").value || "",
        }),
      });
      state.descBeforePolish = prev;
      ta.value = res.text || prev;
      state.descPreviewMode = false;
      syncDescPreviewUI();
      document.getElementById("btnDescUndoPolish").classList.remove("hidden");
      showToast("已完成 AI 润色", "success");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "✨ AI 润色";
    }
  });

  document.getElementById("btnDescUndoPolish").addEventListener("click", () => {
    if (state.descBeforePolish != null) {
      document.getElementById("cardDescription").value = state.descBeforePolish;
      state.descBeforePolish = null;
      document.getElementById("btnDescUndoPolish").classList.add("hidden");
      syncDescPreviewUI();
    }
  });

  document.getElementById("btnCommentsMdToggle").addEventListener("click", () => {
    state.commentsRawMode = !state.commentsRawMode;
    renderCommentsList();
  });

  // Save card
  document.getElementById("cardForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (state.cardEditLocked) return;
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
        ? await apiFetch(`/api/board/cards/${encodeURIComponent(id)}`, {
            method: "PATCH",
            body: JSON.stringify(payload),
          })
        : await apiFetch("/api/board/cards", {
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
      await apiFetch(`/api/board/cards/${encodeURIComponent(id)}`, { method: "DELETE" });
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
    const instruction = document.getElementById("cardActionNote").value.trim();
    const assigneeId = document.getElementById("cardAssigneeId").value.trim();
    const modelRef = document.getElementById("cardModelRef").value.trim();
    if (!assigneeId) {
      showToast("请先在上方选择一名目标专家（若当前为只读，请先点右上角「修改任务」）", "warn");
      return;
    }
    await triggerDispatch(id, {
      instruction,
      assignee_id: assigneeId,
      model_ref: modelRef,
    });
    document.getElementById("cardActionNote").value = "";
    await openCardModal(id);
  });

  document.getElementById("btnCardCancel").addEventListener("click", async () => {
    const id = document.getElementById("cardId").value.trim();
    if (!id) return;
    await triggerCancel(id);
    await openCardModal(id);
  });

  document.getElementById("btnCardComplete").addEventListener("click", async () => {
    const id = document.getElementById("cardId").value.trim();
    if (!id) return;
    const note = document.getElementById("cardActionNote").value.trim();
    await triggerComplete(id, note);
    document.getElementById("cardActionNote").value = "";
    await openCardModal(id);
  });

  document.getElementById("btnCardDecompose").addEventListener("click", async () => {
    const id = document.getElementById("cardId").value.trim();
    if (!id) return;
    const btn = document.getElementById("btnCardDecompose");
    const guidance = document.getElementById("cardActionNote").value.trim();
    btn.disabled = true;
    btn.textContent = "🪄 拆解中…";
    try {
      await triggerDecompose(id, guidance);
      document.getElementById("cardActionNote").value = "";
      await openCardModal(id);
    } finally {
      btn.disabled = false;
      btn.textContent = "🪄 AI 智能拆解";
    }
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
      await apiFetch(`/api/board/cards/${encodeURIComponent(id)}/comments`, {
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
      triage_agent_id: document.getElementById("boardTriageAgent").value || "",
      triage_auto_decompose: document.getElementById("boardTriageAuto").checked,
    };
    try {
      const saved = editId
        ? await apiFetch(`/api/board/boards/${encodeURIComponent(editId)}`, {
            method: "PATCH",
            body: JSON.stringify(payload),
          })
        : await apiFetch("/api/board/boards", {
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
      await apiFetch(`/api/board/boards/${encodeURIComponent(editId)}`, { method: "DELETE" });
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
      state.voiceSettings = await apiFetch("/api/board/voice/settings", {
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
      const announcement = await apiFetch("/api/board/voice/test", {
        method: "POST",
        body: JSON.stringify({
          text: "Octop Board 语音播报测试正常，当前所有监控通道在线。",
        }),
      });
      announcer.enqueue(announcement, { force: true });
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  document.getElementById("btnRetryBackend")?.addEventListener("click", () => {
    void bootData();
  });

  document.getElementById("btnCopyInstallCmd")?.addEventListener("click", async () => {
    const cmd = document.getElementById("backendInstallCmd")?.textContent?.trim() || "";
    if (!cmd) return;
    try {
      await navigator.clipboard.writeText(cmd);
      showToast("安装命令已复制", "success");
    } catch {
      showToast("请手动选中上方命令复制", "info");
    }
  });
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

let telemetryIntervalStarted = false;

async function bootData() {
  try {
    await loadBootstrap();
    void connectWs();
    if (!telemetryIntervalStarted) {
      telemetryIntervalStarted = true;
      window.setInterval(() => void refreshTelemetry(), 15000);
    }
  } catch (err) {
    if (err?.status === 404) {
      document.getElementById("backendMissingOverlay")?.classList.remove("hidden");
      return;
    }
    showToast(err.message || String(err), "error");
  }
}

async function boot() {
  applyOctopAppearance(null);
  bindStaticEvents();
  notifyHostReady();
  syncLayoutUI();
  syncFeedPanelUI();
  syncStripUI();
  if (!IS_PLUGIN_APP_SANDBOX && !getAuthToken()) {
    document.getElementById("authOverlay").classList.remove("hidden");
    return;
  }
  await bootData();
}

void boot();
