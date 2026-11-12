/* Logs: tail of the bot's gateway and orchestrator containers and of the panel. Follow = poll every 3 s with ?since; pauses
   auto-scroll when the reader scrolls up; level and text filters with highlight; DOM capped at CAP lines. Read-only; the server
   redacts tokens before sending and the allow-list is enforced there (others answer 403). */
import { api } from "../api.js";
import { h, ic, toMs, fmtTimeMs, toast } from "../util.js";
import { pageHead, problem, empty, skeleton, segment, copy } from "../kit.js";

const CONTAINERS = [["dsagents-gateway-1", "Gateway (Telegram bot)"], ["dsagents-orchestrator-1", "Orchestrator (runs)"], ["dsa-panel-panel-1", "This panel"]];
const CAP = 2000;
const LV = { debug: "DBG", info: "INF", warning: "WRN", error: "ERR", critical: "CRT" };
const RANK = { debug: 0, info: 1, warning: 2, error: 3, critical: 4 };
const MIN = { all: -1, info: 1, warning: 2, error: 3 };

function highlight(text, q) {
  if (!q) return [text];
  const out = [], low = text.toLowerCase();
  let i = 0;
  for (;;) {
    const j = low.indexOf(q, i);
    if (j < 0) break;
    if (j > i) out.push(text.slice(i, j));
    out.push(h("mark", { text: text.slice(j, j + q.length) }));
    i = j + q.length;
  }
  out.push(text.slice(i));
  return out;
}

export function mount(root, ctx) {
  const wanted = ctx.params && ctx.params.get("c");
  let cid = CONTAINERS.some(([id]) => id === wanted) ? wanted : CONTAINERS[0][0];
  let tail = 300, minLevel = "all", q = "", follow = true, paused = false, fresh = 0;
  let lines = [];                 // {ms, ts, stream, level, text, key}
  let seen = new Set();           // dedupe keys for the newest second
  let timer = null, inflight = null, gen = 0, lastErr = null;

  const pane = h("div", { class: "logpane", role: "log", "aria-label": "Container log", tabindex: "0" });
  const notice = h("div");
  const summary = h("p", { class: "faint-s log-sum", role: "status" });
  const pausedBar = h("div", { class: "log-paused", hidden: true, role: "status" });

  const sel = h("select", { class: "input", id: "log-c", "aria-label": "Container" }, ...CONTAINERS.map(([id, t]) => h("option", { value: id, text: `${t}  ${id}`, selected: id === cid })));
  sel.addEventListener("change", () => { cid = sel.value; history.replaceState(null, "", `#/logs?c=${encodeURIComponent(cid)}`); reload(); });
  const tailSeg = segment([["100", "100"], ["300", "300"], ["1000", "1000"], ["2000", "2000"]], String(tail), (v) => { tail = Number(v); reload(); }, "Lines to load");
  const lvlSeg = segment([["all", "All"], ["info", "Info+"], ["warning", "Warning+"], ["error", "Error+"]], minLevel, (v) => { minLevel = v; renderAll(); }, "Minimum level");
  const search = h("input", { type: "search", class: "input", id: "log-q-i", placeholder: "Filter text", "aria-label": "Filter log text", "data-fk": "log-q" });
  search.addEventListener("input", () => { q = search.value.trim().toLowerCase(); renderAll(); });
  const followSw = h("input", { type: "checkbox", role: "switch", class: "switch", checked: true, id: "log-follow" });
  followSw.addEventListener("change", () => { follow = followSw.checked; if (follow) { toBottom(); schedule(); } else { clearTimeout(timer); paused = false; paintPaused(); } });

  const view = h("div", { class: "view enter-stagger" },
    pageHead("Operate", "Logs", "The last lines of the bot's containers and of this panel. Read-only; common token and key shapes are redacted before they reach this screen.",
      h("button", { type: "button", class: "btn", onclick: () => reload() }, ic("refresh-cw"), "Reload")),
    h("div", { class: "cfg-bar log-bar" },
      h("div", { class: "field" }, h("label", { for: "log-c", text: "Container" }), sel),
      h("div", { class: "field" }, h("span", { class: "field-l", text: "Lines" }), tailSeg),
      h("div", { class: "field" }, h("span", { class: "field-l", text: "Level" }), lvlSeg),
      h("div", { class: "field log-q" }, h("label", { for: "log-q-i", text: "Filter" }), search),
      h("label", { class: "switch-row log-follow", for: "log-follow" }, followSw, h("span", null, h("b", { text: "Follow" }), h("small", { text: "poll every 3 s" }))),
      h("div", { class: "btn-row" }, h("button", { type: "button", class: "btn btn-s", onclick: copyVisible }, ic("copy"), "Copy visible"))),
    notice, summary, pausedBar, pane,
    h("p", { class: "faint-s", text: "Lines without a parsed level are shown only under All. The view keeps at most 2000 lines; older ones drop off the top." }));
  root.append(view);

  const nearBottom = () => pane.scrollHeight - pane.scrollTop - pane.clientHeight < 28;
  const toBottom = () => { pane.scrollTop = pane.scrollHeight; paused = false; fresh = 0; paintPaused(); };
  pane.addEventListener("scroll", () => {
    const was = paused;
    paused = follow && !nearBottom();
    if (!paused) fresh = 0;
    if (was !== paused) paintPaused();
  });

  function paintPaused() {
    pausedBar.hidden = !(follow && paused);
    if (pausedBar.hidden) return;
    pausedBar.replaceChildren(ic("pause"), h("span", { text: `Paused while you read older lines${fresh ? `, ${fresh} new below` : ""}.` }),
      h("button", { type: "button", class: "btn btn-s", onclick: toBottom }, "Jump to latest"));
  }

  const visible = (l) => (minLevel === "all" || (l.level && RANK[l.level] >= MIN[minLevel])) && (!q || l.text.toLowerCase().includes(q));

  function lineEl(l) {
    return h("div", { class: "ll", "data-level": l.level || "none", "data-stream": l.stream },
      h("time", { text: fmtTimeMs(l.ms, true), title: Number.isFinite(l.ms) ? new Date(l.ms).toISOString() : "unparsed time" }),
      h("span", { class: "lv", text: LV[l.level] || "" }),
      h("span", { class: "lt", title: l.raw !== l.text ? l.raw : null }, ...highlight(l.text, q)));
  }

  function paintSummary() {
    const n = {};
    for (const l of lines) n[l.level || "none"] = (n[l.level || "none"] || 0) + 1;
    const shown = lines.filter(visible).length;
    summary.replaceChildren(`${shown} of ${lines.length} lines shown. `, ...["critical", "error", "warning", "info", "debug"].filter((k) => n[k]).map((k) => h("span", { class: "lvc", "data-level": k }, h("b", { text: LV[k] }), ` ${n[k]} `)));
  }

  function renderAll() {
    const frag = document.createDocumentFragment();
    let shown = 0;
    for (const l of lines) if (visible(l)) { frag.append(lineEl(l)); shown++; }
    if (!shown) {
      pane.replaceChildren(h("div", { class: "log-empty" }, lines.length
        ? empty("filter", "No line matches the filters", "Loosen the level or text filter. The container has produced output, it is only hidden.")
        : empty("terminal", "No log lines", "The container has not written anything yet, or its log was rotated. Follow keeps polling.")));
    } else pane.replaceChildren(frag);
    paintSummary();
    if (!paused) toBottom();
  }

  function normalise(r) {
    const ms = toMs(r.ts);
    const raw = String(r.text ?? "");
    let text = raw;
    if (raw.startsWith("{")) {   // structured (JSON) log line: show "logger: msg"; the whole line stays in the tooltip
      try { const o = JSON.parse(raw); if (o && typeof o.msg === "string") text = (o.logger ? `${o.logger}: ` : "") + o.msg; } catch { /* not JSON: show as is */ }
    }
    return { ms, ts: r.ts, stream: r.stream === "stderr" ? "stderr" : "stdout", level: RANK[r.level] !== undefined ? r.level : null, text, raw, key: `${r.ts}|${r.stream}|${raw}` };
  }

  async function fetchLines(since) {
    const mine = gen;
    const url = `/api/logs/${encodeURIComponent(cid)}?tail=${tail}${since ? `&since=${Math.floor(since / 1000)}` : ""}`;
    const d = await api.get(url);
    if (mine !== gen) return null;
    if (!d || !Array.isArray(d.lines)) throw new Error("GET /api/logs returned no lines array.");
    return d.lines.map(normalise);
  }

  async function reload() {
    clearTimeout(timer);
    gen++;
    lines = []; seen = new Set(); paused = false; fresh = 0; lastErr = null;
    notice.replaceChildren();
    pane.replaceChildren(skeleton(4));
    paintPaused();
    try {
      const got = await fetchLines(0);
      if (got === null) return;
      lines = got.slice(-CAP);
      markSeen();
      renderAll();
    } catch (e) {
      pane.replaceChildren(problem(e, { title: e.status === 403 ? "Logs are not served for this container" : "Cannot load the log", onRetry: reload }));
      summary.replaceChildren();
      return;
    }
    schedule();
  }

  function markSeen() {
    const last = lines.length ? Math.floor(lines[lines.length - 1].ms / 1000) : 0;
    seen = new Set(lines.filter((l) => Math.floor(l.ms / 1000) >= last).map((l) => l.key));
  }

  async function poll() {
    if (!follow || document.hidden) { schedule(); return; }
    const last = lines.length ? lines[lines.length - 1].ms : 0;
    try {
      const got = await fetchLines(last);
      if (got === null) return;
      const add = got.filter((l) => !seen.has(l.key) && (!lines.length || l.ms >= last));
      if (lastErr) { lastErr = null; notice.replaceChildren(); }
      if (add.length) {
        lines.push(...add);
        let drop = 0;
        if (lines.length > CAP) { drop = lines.length - CAP; lines = lines.slice(drop); }
        markSeen();
        if (drop || pane.querySelector(".log-empty")) renderAll();
        else {
          const frag = document.createDocumentFragment();
          for (const l of add) if (visible(l)) frag.append(lineEl(l));
          pane.append(frag);
          paintSummary();
          if (paused) { fresh += add.filter(visible).length; paintPaused(); } else toBottom();
        }
      }
    } catch (e) {
      lastErr = e;
      notice.replaceChildren(problem(e, { kind: "warn", title: "Showing earlier lines; the latest poll failed", onRetry: poll }));
    }
    schedule();
  }

  function schedule() { clearTimeout(timer); if (follow) timer = setTimeout(poll, 3000); }

  function copyVisible() {
    const txt = lines.filter(visible).map((l) => `${fmtTimeMs(l.ms, true)} ${LV[l.level] || "   "} ${l.text}`).join("\n");
    if (!txt) { toast("No visible lines to copy.", { kind: "info" }); return; }
    copy(txt, `${lines.filter(visible).length} log lines`);
  }

  reload();
  return () => { gen++; clearTimeout(timer); };
}
