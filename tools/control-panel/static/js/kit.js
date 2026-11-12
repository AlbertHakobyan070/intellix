/* kit.js: shared building blocks. Every screen uses these for its loading, empty, degraded and error states. */
import { h, ic, toast, toMs, fmtDateMs, fmtDur } from "./util.js";
import { ApiError } from "./api.js";

export function pageHead(kicker, title, lede, actions) {
  return h("div", { class: "page-head" },
    h("div", null, h("span", { class: "kicker", text: kicker }), h("h1", { text: title }), lede ? h("p", { text: lede }) : null),
    actions ? h("div", { class: "btn-row" }, actions) : null);
}

export function sec(kicker, title, hint, ...body) {
  return h("section", { class: "sec" },
    h("div", { class: "sec-head" }, h("span", { class: "kicker", text: kicker }), h("h2", { text: title }), hint ? h("p", { class: "hint", text: hint }) : null),
    body);
}

export function btn(label, { cls = "btn", icon, onclick, fk, disabled, tip } = {}) {
  const b = h("button", { type: "button", class: cls, "data-fk": fk, "data-tip": tip, disabled: !!disabled, onclick }, icon ? ic(icon) : null, label);
  return b;
}

/* explicit problem panel; err may be an ApiError or a plain {title, message} */
export function problem(err, { onRetry, kind = "error", title } = {}) {
  let t = title, msg, code;
  if (err instanceof ApiError) {
    code = err.code;
    msg = err.message;
    t = t || (err.network ? "Cannot reach the panel backend" : err.status === 403 ? "Request refused by the origin guard" : `The backend returned an error`);
    if (err.status === 403) msg += " Open the panel at http://127.0.0.1:8790 or http://localhost:8790.";
  } else {
    msg = (err && err.message) || String(err);
    t = t || "Something went wrong";
  }
  return h("div", { class: "problem", role: kind === "error" ? "alert" : "status", "data-kind": kind },
    ic(kind === "error" ? "circle-alert" : kind === "warn" ? "triangle-alert" : "info"),
    h("div", null, h("h3", { text: t }), h("p", null, msg, code ? [" ", h("code", { text: code })] : null)),
    onRetry ? h("div", { class: "btn-row" }, btn("Retry", { cls: "btn btn-s", icon: "refresh-cw", onclick: onRetry })) : null);
}

export function empty(icon, title, text, action) {
  return h("div", { class: "empty" }, ic(icon), h("h3", { text: title }), h("p", { text }), action || null);
}

export function skeleton(n = 6) {
  const g = h("div", { class: "skel-grid", "aria-busy": "true", role: "status" }, h("span", { class: "vh", text: "Loading" }));
  for (let i = 0; i < n; i++) g.append(h("div", { class: "skel box" }));
  return g;
}

/* Map a service's state + health to the kit's status shape and a plain-word label (never colour alone). */
export function svcStatus(s) {
  const st = s.state, hl = s.health;
  let data = "idle", label = st || "unknown";
  if (hl === "unhealthy") data = "serious";
  else if (st === "running" || st === "up") data = hl === "starting" ? "warning" : "good";
  else if (st === "restarting") data = "warning";
  else if (st === "exited" || st === "down") data = "critical";
  const note = hl && hl !== "none" && hl !== "unknown" ? hl : hl === "unknown" && (st === "running" || st === "up") ? "health unknown" : "";
  return { data, label, note };
}

export function stateEl(s) {
  const v = svcStatus(s);
  return h("span", { class: "state" }, h("span", { class: "status", "data-s": v.data, text: v.label }), v.note ? h("small", { text: v.note }) : null);
}

/* generic health string/object from /api/knowledge */
export function healthStatus(v) {
  if (v && typeof v === "object") v = v.state || v.status || JSON.stringify(v);
  const s = String(v ?? "unknown");
  const l = s.toLowerCase();
  const data = /^(ok|up|healthy|ready|running|alive)/.test(l) ? "good" : /(down|fail|error|unreach|refused|timeout|dead)/.test(l) ? "critical" : /(load|start|warm|degrad)/.test(l) ? "warning" : "idle";
  return { data, label: s };
}

/* Segmented button group (kit data-ui=seg; call UI.init on an ancestor once mounted). */
export function segment(options, current, onChange, label) {
  const el = h("div", { class: "seg seg-s", "data-ui": "seg", role: "group", "aria-label": label },
    ...options.map(([v, l]) => h("button", { type: "button", value: v, "aria-pressed": String(v === current), text: l })));
  el.addEventListener("change", (e) => onChange(e.detail.value));
  return el;
}

export const MILESTONES = ["M0", "M1", "M2", "M3", "M4", "M5", "M6", "M7", "M8", "M9", "M10", "Beyond"];
export const FEATURE_STATUS = { done: "good", live: "good", partial: "warning", planned: "idle" };

export function msTag(ms) { return h("span", { class: "tag ms", text: ms }); }
export function stTag(st) { return h("span", { class: `tag st-${st}`, text: st }); }

export function setBar(bar, pct) {
  bar.firstElementChild.style.setProperty("--p", `${Math.max(0, Math.min(100, pct))}%`);
}

export async function copy(text, what) {
  const ok = await window.UI.copyText(text);
  if (ok) toast(`${what} copied`, { kind: "cost" });
}

/* In-page confirm dialog. Resolves { ok, values } ; never alert()/confirm(). */
export function confirmDialog({ kicker, title, body, confirmLabel, danger = false, extra }) {
  return new Promise((resolve) => {
    const values = {};
    const dlg = h("dialog", { class: `dlg${danger ? " danger" : ""}`, "aria-labelledby": "dlg-title" });
    const content = h("div", { class: "dlg-b" }, body);
    if (extra) for (const e of extra) {
      const input = h("input", { type: "checkbox", role: "switch", class: "switch", checked: e.checked !== false });
      values[e.key] = input.checked;
      input.addEventListener("change", () => { values[e.key] = input.checked; });
      content.append(h("label", { class: "switch-row" }, input, h("span", null, h("b", { text: e.label }), e.hint ? h("small", { text: e.hint }) : null)));
    }
    const ok = h("button", { type: "submit", value: "ok", class: danger ? "btn btn-danger" : "btn btn-a", text: confirmLabel || "Confirm" });
    dlg.append(h("form", { method: "dialog" },
      h("div", { class: "dlg-h" }, h("span", { class: "kicker", text: kicker }), h("h2", { id: "dlg-title", text: title })),
      content,
      h("div", { class: "dlg-f" }, h("button", { type: "submit", value: "cancel", class: "btn", text: "Cancel" }), ok)));
    document.body.append(dlg);
    window.UI.init(dlg);
    dlg.addEventListener("close", () => {
      const done = dlg.returnValue === "ok";
      dlg.remove();
      resolve({ ok: done, values });
    });
    dlg.showModal();
    ok.focus();
  });
}

/* Same rule the Overview and the rail badge share. */
export function needsAttention(s) {
  return ["down", "exited", "restarting", "unknown"].includes(s.state) || ["unhealthy", "starting"].includes(s.health);
}

/* Setting / command state chip: icon + WORD (never colour alone). state: live | read-only | stageable | planned */
const CHIP = { live: ["zap", "Live"], "read-only": ["eye", "Read-only"], stageable: ["pencil", "Stageable"], planned: ["hourglass", "Planned"] };
export function stateChip(state) {
  const [icon, word] = CHIP[state] || ["circle-help", String(state)];
  return h("span", { class: "schip", "data-st": CHIP[state] ? state : "planned" }, ic(icon), word);
}

/* A horizontal bar of up/down/unknown segments over [from,to] (any API time format). Down is hatched, unknown is dashed:
   shape as well as colour. Returns {node, pct (availability over known time, or null), outages}. */
export function uptimeBar(segments, from, to, name) {
  const f = toMs(from), t = toMs(to), span = t - f;
  const bar = h("div", { class: "upbar", role: "img" });
  let up = 0, down = 0, unk = 0, outages = 0;
  for (const s of segments || []) {
    const a = Math.max(f, toMs(s.from)), b = Math.min(t, toMs(s.to));
    if (!(b > a) || !(span > 0)) continue;
    const d = b - a;
    if (s.state === "up") up += d; else if (s.state === "down") { down += d; outages++; } else unk += d;
    const seg = h("i", { "data-s": s.state === "up" || s.state === "down" ? s.state : "unknown", title: `${s.state}: ${fmtDateMs(a)} to ${fmtDateMs(b)} (${fmtDur(d)})` });
    seg.style.setProperty("--w", `${(d / span) * 100}%`);
    bar.append(seg);
  }
  const known = up + down;
  const pct = known > 0 ? (up / known) * 100 : null;
  bar.setAttribute("aria-label", `${name || "service"}: ${pct === null ? "no data" : `${pct.toFixed(2)} percent up`}, ${outages} outage${outages === 1 ? "" : "s"}, ${fmtDur(unk)} unknown`);
  return { node: bar, pct, outages, up, down, unk };
}

export const fmtPct = (p) => (p === null ? "no data" : p >= 99.995 ? "100%" : `${p.toFixed(p >= 99 ? 2 : 1)}%`);

/* Mini meter for CPU / memory. pct is clamped 0..100; the label carries the exact value. */
export function meter(pct, label, name) {
  const m = h("span", { class: "meter", role: "meter", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.round(pct)), "aria-label": `${name} ${label}` }, h("i"));
  m.firstElementChild.style.setProperty("--p", `${Math.max(1, Math.min(100, pct))}%`);
  m.dataset.hot = pct >= 85 ? "1" : "";
  return m;
}

/* Run a loader with skeleton -> content | problem. render(data) returns a Node. */
export async function load(host, fetcher, render, { skeletonCount = 6 } = {}) {
  host.replaceChildren(skeleton(skeletonCount));
  try {
    const data = await fetcher();
    host.replaceChildren(render(data));
    window.UI.init(host);
  } catch (e) {
    host.replaceChildren(problem(e, { onRetry: () => load(host, fetcher, render, { skeletonCount }) }));
  }
}
