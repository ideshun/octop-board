/**
 * Dual-mode host bridge for Octop Board.
 *
 * Supports two runtime modes seamlessly from the exact same static bundle:
 * 1. Official Octop Plugin App sandboxed iframe (`/apps/board/board` (or `/apps/octop-board/board` for legacy installs)):
 *    - Runs under opaque origin (`sandbox` without `allow-same-origin`).
 *    - Proxies `/api/*` requests and avatar `dataUrl` fetches via `postMessage`.
 *    - Uses in-memory storage fallback + backend `/api/board/ui-prefs` persistence.
 * 2. Standalone / legacy same-origin mode (`/board/` or `/ext/board`):
 *    - Uses same-origin `localStorage`/`sessionStorage` JWT directly.
 */

export const IS_EMBEDDED =
  new URLSearchParams(window.location.search).get("embed") === "1" ||
  window.self !== window.top;

function detectLocalStorageAvailable() {
  try {
    const testKey = "__octop_board_storage_probe__";
    window.localStorage.setItem(testKey, "1");
    window.localStorage.removeItem(testKey);
    return true;
  } catch {
    return false;
  }
}

export const HAS_LOCAL_STORAGE = detectLocalStorageAvailable();

export const IS_PLUGIN_APP_SANDBOX =
  window.self !== window.top &&
  (!HAS_LOCAL_STORAGE ||
    window.location.origin === "null" ||
    window.location.pathname.includes("/api/plugins/"));

const memoryStorage = new Map();

export const safeStorage = {
  getItem(key) {
    if (HAS_LOCAL_STORAGE) {
      try {
        return window.localStorage.getItem(key);
      } catch {
        /* fallback */
      }
    }
    return memoryStorage.has(key) ? memoryStorage.get(key) : null;
  },
  setItem(key, value) {
    const str = String(value);
    if (HAS_LOCAL_STORAGE) {
      try {
        window.localStorage.setItem(key, str);
        return;
      } catch {
        /* fallback */
      }
    }
    memoryStorage.set(key, str);
  },
  removeItem(key) {
    if (HAS_LOCAL_STORAGE) {
      try {
        window.localStorage.removeItem(key);
        return;
      } catch {
        /* fallback */
      }
    }
    memoryStorage.delete(key);
  },
};

export function getAuthToken() {
  if (!HAS_LOCAL_STORAGE) return "";
  try {
    return (
      window.localStorage.getItem("auth_token") ||
      window.sessionStorage.getItem("auth_token") ||
      ""
    );
  } catch {
    return "";
  }
}

function saveRenewedToken(token) {
  if (!token || !HAS_LOCAL_STORAGE) return;
  try {
    if (window.localStorage.getItem("auth_token") != null) {
      window.localStorage.setItem("auth_token", token);
    } else {
      window.sessionStorage.setItem("auth_token", token);
    }
  } catch {
    /* ignore */
  }
}

// ---------------------------------------------------------------------------
// Host postMessage API Proxy (Plugin Apps iframe protocol)
// ---------------------------------------------------------------------------

let reqSeq = 0;
const pendingRequests = new Map();
const hostContextListeners = new Set();
let latestHostContext = null;

function isTrustedParentMessage(event) {
  if (IS_PLUGIN_APP_SANDBOX) {
    return event.source === window.parent;
  }
  return event.origin === window.location.origin;
}

window.addEventListener("message", (event) => {
  if (!isTrustedParentMessage(event)) return;
  const data = event.data;
  if (!data || typeof data !== "object") return;

  if (data.type === "octop:host-context") {
    latestHostContext = data;
    for (const fn of hostContextListeners) {
      try {
        fn(data);
      } catch {
        /* ignore listener errors */
      }
    }
    return;
  }

  if (data.type === "octop:api-response" && typeof data.requestId === "string") {
    const pending = pendingRequests.get(data.requestId);
    if (!pending) return;
    pendingRequests.delete(data.requestId);
    window.clearTimeout(pending.timer);
    if (data.ok) {
      pending.resolve(data.data);
    } else {
      const err = new Error(data.error || `HTTP ${data.status || 500}`);
      err.status = Number(data.status || 500);
      pending.reject(err);
    }
  }
});

export function onHostContext(listener) {
  hostContextListeners.add(listener);
  if (latestHostContext) {
    try {
      listener(latestHostContext);
    } catch {
      /* ignore */
    }
  }
  return () => hostContextListeners.delete(listener);
}

export function notifyHostReady() {
  if (window.self === window.top) return;
  const targetOrigin = IS_PLUGIN_APP_SANDBOX ? "*" : window.location.origin;
  try {
    window.parent.postMessage({ type: "octop:ready" }, targetOrigin);
  } catch {
    /* ignore */
  }
}

export function navigateHost(path, replace = false) {
  if (!path || typeof path !== "string") return;
  if (IS_EMBEDDED && window.self !== window.top) {
    const targetOrigin = IS_PLUGIN_APP_SANDBOX ? "*" : window.location.origin;
    window.parent.postMessage({ type: "octop:navigate", path, replace: Boolean(replace) }, targetOrigin);
  } else if (replace) {
    window.location.replace(path);
  } else {
    window.location.href = path;
  }
}

export function hostApiRequest(path, { method = "GET", body, responseType, timeoutMs = 45000 } = {}) {
  return new Promise((resolve, reject) => {
    const requestId = `board_req_${Date.now()}_${++reqSeq}`;
    const timer = window.setTimeout(() => {
      pendingRequests.delete(requestId);
      const err = new Error("宿主接口代理请求超时");
      err.status = 504;
      reject(err);
    }, timeoutMs);

    pendingRequests.set(requestId, { resolve, reject, timer });

    const payload = {
      type: "octop:api-request",
      requestId,
      path,
      method: String(method || "GET").toUpperCase(),
    };
    if (responseType) {
      payload.responseType = responseType;
    }
    if (body !== undefined && payload.method !== "GET") {
      if (typeof body === "string") {
        try {
          payload.body = JSON.parse(body);
        } catch {
          payload.body = body;
        }
      } else {
        payload.body = body;
      }
    }
    window.parent.postMessage(payload, "*");
  });
}

export async function apiFetch(path, options = {}) {
  if (IS_PLUGIN_APP_SANDBOX) {
    return hostApiRequest(path, {
      method: options.method || "GET",
      body: options.body,
    });
  }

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
    const err = new Error("未登录或会话已过期");
    err.status = 401;
    throw err;
  }
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const errBody = await res.json();
      detail = errBody.detail || errBody.message || detail;
    } catch {
      /* ignore */
    }
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

export async function fetchAssetDataUrl(url) {
  if (!url) return null;
  if (IS_PLUGIN_APP_SANDBOX) {
    const dataUrl = await hostApiRequest(url, { method: "GET", responseType: "dataUrl" });
    return typeof dataUrl === "string" && dataUrl.startsWith("data:") ? dataUrl : null;
  }
  const token = getAuthToken();
  const res = await fetch(url, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) return null;
  const blob = await res.blob();
  if (!blob || blob.size === 0) return null;
  return URL.createObjectURL(blob);
}

export async function synthesizeTtsAudioUrl(payload, signal) {
  if (IS_PLUGIN_APP_SANDBOX) {
    const data = await hostApiRequest("/api/board/voice/tts", {
      method: "POST",
      body: payload,
      timeoutMs: 30000,
    });
    if (!data || typeof data.audio_data_url !== "string" || !data.audio_data_url.startsWith("data:")) {
      throw new Error("empty TTS audio");
    }
    return { url: data.audio_data_url, revoke: false };
  }

  const token = getAuthToken();
  const res = await fetch("/api/voice/tts", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(payload),
    signal,
  });
  if (!res.ok) {
    throw new Error(`TTS HTTP ${res.status}`);
  }
  const blob = await res.blob();
  if (!blob || blob.size === 0) {
    throw new Error("empty TTS audio");
  }
  return { url: URL.createObjectURL(blob), revoke: true };
}
