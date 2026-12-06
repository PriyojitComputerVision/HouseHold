// Fetch wrapper: same-origin cookies (HttpOnly access/refresh tokens — never readable here),
// CSRF double-submit header, one shared refresh on 401, uniform error objects.
const BASE = "/api/v1";
const NO_REFRESH = ["/auth/login", "/auth/register", "/auth/refresh", "/auth/google", "/auth/neon",
  "/auth/forgot-password", "/auth/reset-password", "/auth/logout"];

export class ApiError extends Error {
  constructor(status, code, message, details) {
    super(message || "Something went wrong.");
    this.status = status;
    this.code = code || "ERROR";
    this.details = details || null;
  }
}

export function csrfToken() {
  const m = document.cookie.match(/(?:^|;\s*)hc_csrf=([^;]*)/);
  return m ? decodeURIComponent(m[1]) : "";
}

let refreshing = null;
const channel = "BroadcastChannel" in window ? new BroadcastChannel("hc") : null;

export function broadcast(type, data) {
  if (channel) channel.postMessage({ type, data });
}
export function onBroadcast(fn) {
  if (channel) channel.addEventListener("message", (e) => fn(e.data || {}));
}

async function refresh() {
  if (!refreshing) {
    refreshing = fetch(BASE + "/auth/refresh", {
      method: "POST", credentials: "same-origin", headers: { "X-CSRF-Token": csrfToken() },
    }).then((r) => r.ok).catch(() => false).finally(() => { setTimeout(() => { refreshing = null; }, 0); });
  }
  return refreshing;
}

function qs(params) {
  if (!params) return "";
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "") continue;
    if (Array.isArray(v)) v.forEach((x) => u.append(k, x));
    else u.append(k, v);
  }
  const s = u.toString();
  return s ? "?" + s : "";
}

export function url(path, params) {
  return BASE + path + qs(params);
}

async function parseError(res) {
  let body = null;
  try { body = await res.json(); } catch { /* not JSON */ }
  const e = body && body.error;
  if (e) return new ApiError(res.status, e.code, e.message, e.details);
  if (res.status === 429) return new ApiError(429, "RATE_LIMITED", "Too many attempts. Please wait a moment.");
  return new ApiError(res.status, "HTTP_" + res.status, res.statusText || "Request failed.");
}

export async function request(method, path, { params, body, form, raw, retry = true } = {}) {
  const headers = { Accept: "application/json" };
  const init = { method, credentials: "same-origin", headers };
  if (method !== "GET" && method !== "HEAD") headers["X-CSRF-Token"] = csrfToken();
  if (form) init.body = form;
  else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(url(path, params), init);
  } catch {
    throw new ApiError(0, "NETWORK", "Cannot reach the server. Check your internet connection and try again.");
  }
  if (res.status === 401 && retry && !NO_REFRESH.some((p) => path.startsWith(p))) {
    if (await refresh()) return request(method, path, { params, body, form, raw, retry: false });
    const err = await parseError(res);
    window.dispatchEvent(new CustomEvent("hc:signed-out", { detail: err }));
    throw err;
  }
  if (!res.ok) {
    const err = await parseError(res);
    if (res.status === 403 && err.code === "PASSWORD_CHANGE_REQUIRED" && !location.pathname.startsWith("/profile")) {
      location.href = "/profile.html?force=1";
    }
    if (res.status === 403 && err.code === "ACCOUNT_PENDING" && !location.pathname.startsWith("/pending")) {
      location.href = "/pending.html";
    }
    throw err;
  }
  if (raw) return res;
  if (res.status === 204) return null;
  const type = res.headers.get("content-type") || "";
  return type.includes("application/json") ? res.json() : res.text();
}

export const api = {
  get: (p, params) => request("GET", p, { params }),
  post: (p, body, params) => request("POST", p, { body: body === undefined ? {} : body, params }),
  put: (p, body) => request("PUT", p, { body }),
  patch: (p, body) => request("PATCH", p, { body }),
  del: (p) => request("DELETE", p),
  upload: (p, formData, params) => request("POST", p, { form: formData, params }),
  raw: (method, p, params) => request(method, p, { params, raw: true }),
};

let publicConfig = null;
export async function config() {
  if (!publicConfig) publicConfig = await api.get("/config/public");
  return publicConfig;
}

/** Download a file from an authenticated endpoint without exposing tokens. */
export async function download(path, params, fallbackName = "download") {
  const res = await request("GET", path, { params, raw: true });
  const blob = await res.blob();
  const cd = res.headers.get("content-disposition") || "";
  const m = cd.match(/filename\*=UTF-8''([^;]+)/i) || cd.match(/filename="?([^";]+)"?/i);
  const name = m ? decodeURIComponent(m[1]) : fallbackName;
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
}
