// Ops (docs/contracts/M7.md sections 3.2, 3.3, 6.3 and M7-5c's acceptance; docs/MINIAPP_APP_FLOW.md F9).
//
// mount(el, {signal}) for #/ops: GET /api/ops (OpsView), read again every 15 s while the screen is open (a failed re-read keeps
//   the last answer and shows a strip that says so; the first read is the router's problem panel). Stat tiles (no chart: a
//   count is a number, CONSOLE_UX_BRIEF.md section 6): active runs, running steps, commands waiting and their oldest age, the
//   outbox's pending and failed rows and its oldest age. The health list gives each service and probe with a state badge
//   (a shape and a word, never colour alone: up, down, absent) and its age. A service that is down, an outbox with failed
//   rows, and each `live_polling:<reason>=<n>` counter in a detail are named degradation strips on top. No MainButton.
//
// M8-2c (docs/contracts/M8.md section 11, M8-D20): when `OpsView.metrics` is set the screen adds, below the health list, spend
//   tiles (window, month) with a days selector (1, 7, 30, 90: it re-reads GET /api/ops?days=N at once, the choice is kept by
//   the 15 s re-read, and a failed read keeps the last answer and the old choice), then one section each for spend by group,
//   latency, cache, errors, degradations, checks, gates, ETA (the gate tile first: n, coverage at 80, in band or "not enough
//   steps yet"), sandbox, knowledge tools, knowledge coverage and signals: a table, or a named empty state. Every banner of
//   `metrics.banners` is a named strip on top (`data-name` = its id). The Phoenix and MLflow addresses (shown as text, to open on the PC) show only when GET /api/me
//   says `local` and the probe's link is in `metrics.links`. Counts are numbers and tables, not charts (CONSOLE_UX_BRIEF.md
//   section 6: there is no series to colour, and the table is the form). With `metrics` null none of this is drawn and no
//   `days` is sent or /api/me read by this view, so the M7 screen is unchanged.
import { api } from "../api.js";
import { fmtDuration, fmtTime, fmtUsd, h, namedState } from "./common.js";

const REFRESH_MS = 15000;
const TONE = { up: "good", down: "critical", absent: "idle" };
const DAYS = [1, 7, 30, 90];
const DEFAULT_DAYS = 7;                                         // the server's default: no query is sent for it
const BANNERS = {
  judge_same_family: "The judge is of the same model family as the author it judges",
  tracing_export_failing: "Trace export is failing; spans wait until it recovers",
  tracing_skipped_policy: "Tracing skipped a run whose data policy does not allow the trace endpoint",
  eta_out_of_band: "ETA coverage is outside its band",
  mlflow_backlog: "The MLflow mirror has a backlog",
  eta_service_down: "The ETA service is down: a running run has no ETA row",
};
const LINKS = { phoenix: "Phoenix (desktop)", mlflow: "MLflow (desktop)" };
const age = (s) => (s === null ? "none" : fmtDuration(s));
const na = (v, f) => (v === null || v === undefined ? "n/a" : f(v));
const pct = (v) => na(v, (x) => `${Math.round(x * 100)}%`);
const ms = (v) => na(v, (x) => `${Math.round(x)} ms`);

function tile(key, value, sub, field) {
  const box = h("div", "kpi");
  const v = h("div", "kpi-v", value);
  v.title = field;
  box.append(h("div", "kpi-k", key), v);
  if (sub) box.append(h("div", "kpi-s", sub));
  return box;
}

function strip(text, name) {
  const s = h("p", "strip", text);
  s.dataset.name = name;
  return s;
}

// One metric section: its h2 and a table (a labelled, focusable region, since a wide table scrolls inside it), or the named
// empty state. The first column is the row's header; every cell is text.
function section(key, title, empty, cols, rows) {
  const sec = h("section", "metric-sec");
  sec.dataset.sec = key;
  sec.append(h("h2", "sub", title));
  if (!rows.length) {
    sec.append(namedState("empty", empty));
    return sec;
  }
  const wrap = h("div", cols.length > 3 ? "tw wide" : "tw");   // the kit's .wide holds a min width: the region scrolls, the page does not
  wrap.tabIndex = 0;
  wrap.setAttribute("role", "region");
  wrap.setAttribute("aria-label", title);
  const head = h("tr");
  for (const c of cols) {
    const th = h("th", "", c);
    th.scope = "col";
    head.append(th);
  }
  const thead = h("thead");
  thead.append(head);
  const body = h("tbody");
  for (const r of rows) {
    const tr = h("tr");
    r.forEach((cell, i) => {
      const c = h(i === 0 ? "th" : "td", i === 0 ? "" : "num", cell);
      if (i === 0) c.scope = "row";
      tr.append(c);
    });
    body.append(tr);
  }
  const table = h("table");
  table.append(thead, body);
  wrap.append(table);
  sec.append(wrap);
  return sec;
}

function daysPicker(m, days, onDays) {
  const label = h("label", "meta", "Window ");
  const pick = h("select", "input days");
  pick.setAttribute("aria-label", "Window in days");
  for (const d of DAYS) {
    const o = h("option", "", d === 1 ? "Last day" : `Last ${d} days`);
    o.value = String(d);
    o.selected = d === days;
    pick.append(o);
  }
  pick.addEventListener("change", () => onDays(Number(pick.value)));
  label.append(pick);
  const row = h("div", "page-head");
  row.append(label, h("span", "meta", `since ${fmtTime(m.since)}`));
  return row;
}

function metricSections(m, local, days, onDays) {
  const out = [];
  const spend = h("section", "metric-sec");
  spend.dataset.sec = "spend";
  const tiles = h("div", "kpis");
  tiles.append(
    tile(`Spend, last ${m.days} day${m.days === 1 ? "" : "s"}`, fmtUsd(m.window_usd), "", "OpsMetrics.window_usd"),
    tile("Spend this month", fmtUsd(m.month_usd), "", "OpsMetrics.month_usd"));
  spend.append(h("h2", "sub", "Spend"), daysPicker(m, days, onDays), tiles);
  out.push(spend);
  out.push(section("cost", "Spend by group", "No spend in this window", ["Group", "Name", "USD", "Basis"],
    m.cost.map((c) => [c.group, c.name, fmtUsd(c.usd), c.estimated ? "estimate" : "billed"])));
  out.push(section("latency", "Latency", "No model calls in this window", ["Role", "Model", "Agent", "Calls", "OK", "p50", "p95"],
    m.latency.map((r) => [r.role, r.model, r.agent, r.calls, r.ok_calls, ms(r.p50_ms), ms(r.p95_ms)])));
  out.push(section("cache", "Prompt cache", "No cache use in this window", ["Provider", "Model", "Prompt", "Read", "Written", "Ratio"],
    m.cache.map((r) => [r.provider, r.model, r.prompt_tokens, r.cache_read_tokens, r.cache_write_tokens, pct(r.ratio)])));
  out.push(section("errors", "Errors", "No errors in this window", ["Class", "Count"], m.errors.map((r) => [r.name, r.n])));
  out.push(section("degradations", "Degradations", "No degradations in this window", ["Name", "Count"],
    m.degradations.map((r) => [r.name, r.n])));
  out.push(section("checks", "Checks", "No checks ran in this window", ["Check", "Passed", "Warned", "Failed"],
    m.checks.map((r) => [r.check_id, r.passed, r.warned, r.failed])));
  out.push(section("gates", "Gates", "No gates opened in this window",
    ["Kind", "Opened", "Owner", "Auto", "Timed out", "Rejected", "Open now", "p50 wait", "p90 wait"],
    m.gates.map((r) => [r.gate_kind, r.opened, r.by_owner, r.automatic, r.timed_out, r.rejected, r.open_now,
      na(r.p50_wait_s, fmtDuration), na(r.p90_wait_s, fmtDuration)])));
  const eta = section("eta", "ETA coverage", "No ETA predictions in this window",
    ["Family", "n", "Cover 50", "Cover 80", "Log error", "Sharpness", "Prior"],
    m.eta.map((r) => [r.family, r.n, pct(r.coverage_50), pct(r.coverage_80), na(r.log_error, (x) => x.toFixed(2)),
      na(r.sharpness, (x) => x.toFixed(2)), pct(r.prior_share)]));
  const g = m.eta_gate;
  const band = g.in_band === null ? "not enough steps yet" : g.in_band ? "in band" : "out of band";
  const gate = h("div", "kpis");
  gate.append(tile("ETA gate, coverage at 80", pct(g.coverage_80), `n ${g.n}, ${band}`, "OpsMetrics.eta_gate"));
  eta.firstChild.after(gate);
  out.push(eta);
  out.push(section("sandbox", "Sandbox", "No sandbox runs in this window",
    ["Profile", "Runs", "OOM", "Timeouts", "p50", "p95", "p50 queued"],
    m.sandbox.map((r) => [r.profile, r.executions, r.oom_kills, r.timeouts, ms(r.p50_ms), ms(r.p95_ms), ms(r.p50_queued_ms)])));
  out.push(section("knowledge", "Knowledge tools", "No knowledge calls in this window", ["Tool", "Calls", "Errors", "p50", "p95"],
    m.knowledge.map((r) => [r.tool, r.calls, r.errors, ms(r.p50_ms), ms(r.p95_ms)])));
  out.push(section("coverage", "Knowledge coverage", "No coverage answers in this window", ["Route", "Covered", "Partial", "Gap"],
    m.coverage.map((r) => [r.route, r.covered, r.partial, r.gap])));
  out.push(section("signals", "Signals", "No signals in this window", ["Signal", "Count"], m.signals.map((r) => [r.name, r.n])));
  const links = local ? m.links.filter((l) => l.name in LINKS) : [];
  if (links.length) {
    const sec = h("section", "metric-sec");
    sec.dataset.sec = "links";
    const list = h("ul", "act-list");                           // not "health": the health list's rows are counted by name
    for (const l of links) {
      const li = h("li", "act-row");
      li.append(h("span", "", `${LINKS[l.name]}: `), h("span", "mono", l.url));   // text, not an anchor: tests/api/test_static.py
                                                                                // lets no value reach an href and no origin into a script
      list.append(li);
    }
    sec.append(h("h2", "sub", "Desktop tools"), list);
    out.push(sec);
  }
  return out;
}

function paint(view, stale, extra) {
  const m = view.metrics;
  const page = h("div", "runs-page ops-page");
  const head = h("div", "page-head");
  head.append(h("h1", "", "Ops"));
  page.append(head);
  if (stale) page.append(strip(`The last refresh failed (${stale}); this is the answer of ${fmtTime(view.at)}.`, "stale"));
  for (const id of m ? m.banners : []) page.append(strip(BANNERS[id] ?? id, id));
  for (const item of view.health.filter((i) => i.state === "down")) {
    page.append(strip(`${item.name} is down${item.detail ? `: ${item.detail}` : ""}`, "down"));
  }
  if (view.outbox_failed > 0) page.append(strip(`${view.outbox_failed} outbox row${view.outbox_failed === 1 ? "" : "s"} failed`, "outbox"));
  for (const item of view.health) {
    for (const part of item.detail.split(",").filter((d) => d.startsWith("live_polling:"))) {
      const [reason, n] = part.slice("live_polling:".length).split("=");
      page.append(strip(`Live updates fell back to polling (${reason}: ${n})`, "polling"));
    }
  }
  const tiles = h("div", "kpis");
  tiles.append(
    tile("Active runs", String(view.runs_active), "", "OpsView.runs_active"),
    tile("Running steps", String(view.steps_running), "", "OpsView.steps_running"),
    tile("Commands waiting", String(view.commands_new), `oldest ${age(view.commands_oldest_s)}`, "OpsView.commands_new, commands_oldest_s"),
    tile("Outbox pending", String(view.outbox_pending), `oldest ${age(view.outbox_oldest_s)}`, "OpsView.outbox_pending, outbox_oldest_s"),
    tile("Outbox failed", String(view.outbox_failed), "", "OpsView.outbox_failed"));
  page.append(tiles, h("p", "meta", `As of ${fmtTime(view.at)}`));
  if (!view.health.length) {
    page.append(namedState("empty", "No service has reported its health yet"));
  } else {
    const list = h("ul", "health");
    list.setAttribute("aria-label", "Health");
    for (const i of view.health) {
      const li = h("li");
      li.dataset.name = i.name;
      const state = h("span", "status status-badge", i.state);
      state.dataset.s = TONE[i.state];
      const meta = [i.age_s === null ? "age n/a" : `age ${fmtDuration(i.age_s)}`, i.detail].filter(Boolean).join(" · ");
      li.append(h("span", "mono health-n", i.name), state, h("span", "meta health-m", meta));
      list.append(li);
    }
    page.append(h("h2", "sub", "Health"), list);
  }
  if (m) page.append(...metricSections(m, extra.local, extra.days, extra.onDays));
  return page;
}

export async function mount(el, { signal }) {
  let days = DEFAULT_DAYS;                                       // the window shown
  let wanted = DEFAULT_DAYS;                                     // the window asked for: a pick in flight survives the timer
  let view = null;
  let me = null;                                                 // GET /api/me, read once and only when a link could show
  const read = (d) => api("GET", d === DEFAULT_DAYS ? "/api/ops" : `/api/ops?days=${d}`, { signal });
  const localSession = async (v) => {
    if (!v.metrics?.links.length) return false;
    try {
      me ??= api("GET", "/api/me", { signal });
      return (await me).local;
    } catch {
      me = null;                                                 // not kept: the next paint asks again; no proof of the PC, no links
      return false;
    }
  };
  const show = async (v, stale) => {
    const local = await localSession(v);
    const focused = document.activeElement?.matches?.("select.days");
    el.replaceChildren(paint(v, stale, { local, days, onDays: pick }));
    if (focused) el.querySelector("select.days")?.focus();      // the repaint must not drop the keyboard's place
  };
  let latest = 0;                                                // a read that is overtaken by a later one is dropped
  const refresh = async (d) => {
    const mine = ++latest;
    wanted = d;
    try {
      const v = await read(d);
      if (mine !== latest || signal.aborted) return;
      days = d;
      view = v;
      await show(view, null);
    } catch (e) {
      if (signal.aborted || e?.status === 401 || mine !== latest) return;
      wanted = days;
      await show(view, e.message);                               // the last answer, the old choice, and a strip that says so
    }
  };
  function pick(d) {
    refresh(d);
  }
  view = await read(days);
  await show(view, null);
  const timer = setInterval(() => refresh(wanted), REFRESH_MS);
  return () => clearInterval(timer);
}
