/* util.js: DOM builder (text only via textContent / text nodes), icons, formatting, motion helpers.
   Data-derived labels never go through innerHTML. */

export function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "style") throw new Error("h(): inline style is blocked by the CSP; use a class or el.style.setProperty");
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, String(v));
  }
  append(el, kids);
  return el;
}

export function append(el, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k === null || k === undefined || k === false) continue;
    el.append(k instanceof Node ? k : document.createTextNode(String(k)));
  }
  return el;
}

/* Icon element from the vendored Lucide subset (UI.icon returns trusted static SVG for a fixed name). */
export function ic(name, cls = "icon") {
  const t = document.createElement("template");
  t.innerHTML = window.UI.icon(name, cls);
  return t.content.firstElementChild;
}

export const motionOn = () =>
  document.documentElement.dataset.motion !== "off" && !matchMedia("(prefers-reduced-motion: reduce)").matches;

/* Animated integer counter. The final text is always the exact value. */
export function countUp(el, to, { ms = 650 } = {}) {
  const target = Number(to);
  if (!Number.isFinite(target) || !motionOn() || target === 0) { el.textContent = String(to); return; }
  const t0 = performance.now();
  const step = (t) => {
    const p = Math.min(1, (t - t0) / ms);
    el.textContent = String(Math.round(target * (1 - Math.pow(1 - p, 3))));
    if (p < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

const pad = (n) => String(n).padStart(2, "0");
export const clock = (d) => `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;

export function ago(iso) {
  if (!iso) return "unknown";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return String(iso);
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export function fmtDate(iso) {
  if (!iso) return "unknown";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function fmtBytes(n) {
  if (typeof n !== "number" || !Number.isFinite(n)) return "unknown";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${i === 0 ? v : v.toFixed(v < 10 ? 2 : 1)} ${u[i]}`;
}

/* Keep keyboard focus on the same logical control across a re-render (controls carry data-fk). */
export function keepFocus(root, fn) {
  const fk = document.activeElement && root.contains(document.activeElement) ? document.activeElement.dataset.fk : null;
  fn();
  if (fk) {
    const el = root.querySelector(`[data-fk="${CSS.escape(fk)}"]`);
    if (el) el.focus({ preventScroll: true });
  }
}

export const toast = (msg, opts) => window.UI.toast(msg, opts);

/* Time values from the API may be unix seconds (number), unix ms, or an ISO string. Returns epoch ms or NaN. */
export function toMs(v) {
  if (typeof v === "number") return v < 1e11 ? v * 1000 : v;
  if (typeof v === "string") return /^\d+(\.\d+)?$/.test(v) ? toMs(Number(v)) : Date.parse(v);
  return NaN;
}

export function fmtTimeMs(ms, withMs = false) {
  if (!Number.isFinite(ms)) return "--:--:--";
  const d = new Date(ms);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}${withMs ? "." + String(d.getMilliseconds()).padStart(3, "0") : ""}`;
}

export function fmtDateMs(ms) {
  if (!Number.isFinite(ms)) return "unknown";
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function fmtDur(ms) {
  if (!Number.isFinite(ms)) return "unknown";
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
  return `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h`;
}

export const agoMs = (ms) => (Number.isFinite(ms) ? ago(new Date(ms).toISOString()) : "unknown");
export const nfmt = (n) => (typeof n === "number" && Number.isFinite(n) ? n.toLocaleString("en-US", { maximumFractionDigits: 4 }) : String(n));
