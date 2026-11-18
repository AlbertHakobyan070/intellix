// The console's API client (docs/contracts/M7.md sections 6.2, 2.6, 3.1; ported from ARGUS static/api.js at 44f7076:
// ApiError and the network classification, with the session token and a timeout added, argus-reuse-map:233).
//
//   ApiError {status, code, message}: code is section 2.6's, or "network", the client's own, for a fetch that failed,
//     timed out or was answered by something that is not the api (a tunnel's error page); status is then 0 or that
//     answer's.
//   api(method, path, {body, key, signal, timeoutMs = 15000}): JSON in and out (a Blob or a buffer goes as
//     application/octet-stream: an upload's chunk, section 3.2); `Authorization: Bearer <token>`; `Idempotency-Key: key`
//     on a write; a 401 calls auth.expired(message), then throws, like every other failure. `path` is this origin's
//     `/api/...`: anything else is a TypeError before the token is read, so the Bearer goes nowhere else.
//   newKey(): one per owner action, reused for that action's retries (section 3.1's pattern).
//   request(...): the transport both api() and auth.signIn() use; it adds no credential and never calls expired().
//
// A caller's own abort (the view was left) is rethrown as the browser's AbortError, not as "network": nothing failed.
import { expired, token } from "./auth.js";

export class ApiError extends Error {
  constructor(status, code, message) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

const isRaw = (body) => body instanceof Blob || body instanceof ArrayBuffer || ArrayBuffer.isView(body);

export async function request(method, path, { headers = {}, body, signal, timeoutMs = 15000 } = {}) {
  const what = `${method} ${path.split("?")[0]}`;                // never the query: it may hold a signature
  const sent = { ...headers };
  if (body !== undefined) sent["Content-Type"] = isRaw(body) ? "application/octet-stream" : "application/json";
  const abort = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; abort.abort(); }, timeoutMs);
  const left = () => abort.abort();
  if (signal?.aborted) abort.abort(); else signal?.addEventListener("abort", left, { once: true });
  let r;
  let data = null;
  let json = false;
  try {
    r = await fetch(path, { method, headers: sent, signal: abort.signal,
      body: body === undefined || isRaw(body) ? body : JSON.stringify(body) });
    json = (r.headers.get("Content-Type") || "").includes("application/json");
    if (json) data = await r.json(); else await r.text();        // the timeout covers the body too
  } catch (e) {
    if (signal?.aborted && !timedOut) throw e;
    throw new ApiError(0, "network", timedOut ? `${what} got no answer within ${Math.round(timeoutMs / 1000)} s`
      : `${what} did not reach the console's server (${e.message})`);
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", left);
  }
  if (r.ok) return data;                                         // null for a 204
  const err = json ? data?.error : null;                         // the api's own refusals are always this envelope
  if (!err) throw new ApiError(r.status, "network", `${what} was answered HTTP ${r.status} by something else than the api`);
  throw new ApiError(r.status, err.code, err.message);
}

export async function api(method, path, { body, key, signal, timeoutMs = 15000 } = {}) {
  if (!String(path).startsWith("/api/")) throw new TypeError(`api: ${String(path).split("?")[0]} is not an /api/ path`);
  const headers = {};
  if (token()) headers.Authorization = `Bearer ${token()}`;
  if (key && method !== "GET" && method !== "HEAD") headers["Idempotency-Key"] = key;
  try {
    return await request(method, path, { headers, body, signal, timeoutMs });
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) expired(e.message);
    throw e;
  }
}

export function newKey() {
  return crypto.randomUUID().replaceAll("-", "");                // 32 hex characters
}
