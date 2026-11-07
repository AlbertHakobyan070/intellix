/* api.js: the only place that talks to the backend. Same origin, relative URLs.
   Every POST/DELETE carries X-DSA-Panel: <write token> (the server's auth + CSRF guard). Failures throw ApiError; nothing is swallowed. */

export class ApiError extends Error {
  constructor({ status, code, message, network = false }) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.network = network;
  }
}

/* Write token: the desktop shortcut opens http://127.0.0.1:8790/#t=<token>. It moves to sessionStorage and the fragment is
   removed from the address bar at once. Reloads keep it (same tab); a window opened without it can read but not write. */
const TOKEN_KEY = "dsa-panel-token";
(() => {
  const m = /(?:^#|&)t=([0-9a-f]{64})(?:&|$)/.exec(location.hash);
  if (m) {
    sessionStorage.setItem(TOKEN_KEY, m[1]);
    history.replaceState(null, "", location.pathname + location.search);
  }
})();

async function request(method, path, body) {
  const headers = { Accept: "application/json" };
  const init = { method, headers, cache: "no-store" };
  if (method !== "GET") {
    const token = sessionStorage.getItem(TOKEN_KEY);
    if (!token) {
      throw new ApiError({
        status: 0,
        code: "no_token",
        message: "No write token in this window. Open the panel from the 'DS Agents Control' desktop shortcut (re-run install-shortcut.ps1 if it is missing).",
      });
    }
    headers["X-DSA-Panel"] = token;
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body === undefined ? {} : body);
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch (e) {
    throw new ApiError({ status: 0, code: "unreachable", message: String((e && e.message) || e), network: true });
  }
  const text = await res.text();
  let data = null;
  if (text) {
    try { data = JSON.parse(text); } catch {
      throw new ApiError({ status: res.status, code: "bad_json", message: `Response was not JSON (HTTP ${res.status}).` });
    }
  }
  if (!res.ok || (data && data.ok === false)) {
    throw new ApiError({
      status: res.status,
      code: (data && data.code) || `http_${res.status}`,
      message: (data && data.message) || res.statusText || "Request failed",
    });
  }
  return data;
}

export const hasToken = () => !!sessionStorage.getItem(TOKEN_KEY);

export const api = {
  get: (p) => request("GET", p),
  post: (p, b) => request("POST", p, b),
  put: (p, b) => request("PUT", p, b),
  del: (p) => request("DELETE", p),
};
