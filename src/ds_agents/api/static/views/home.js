// Home: the studio (docs/contracts/M7.md section 30.3's 6.3, 6.5 and MainButton line, section 30.4's scene API;
// docs/CONSOLE_DESIGN.md sections 4.3, 4.7, 4.8, 5, 6, 7 and 8; AGENT_STUDIO.md sections 10 and 16.4; S1).
//
// mount(el, {params, query, signal}) for #/, #/studio (?view=section, roster or list), #/studio/floor/:level and
// #/studio/agent/:agent. They are one module, so the router's remount keeps the page's studio session (studio/ui/
// session.js), its streams and the one scene: each mount opens the session on every run (the same scope keeps what is
// open) and mounts the stage at the route's camera stop (setStop, never a second createScene). An unknown level or agent
// (an Object.prototype name too) is the not_found panel. The view paints at once and fills in as the session's reads answer.
//
// Every number names its served field (CONSOLE_DESIGN.md section 6; the field is the value's title), and nothing of its
// section 11 is shown:
// - the KPI strip (the top bar's #kpi): WORK, WAIT, STUCK and REST count snapshot.agents[].state; YOU is
//   HomeView.waiting's length; $ today is SpendView.today_usd / cap_usd, amber when warn. The live dot and clock (#live):
//   the studio stream's state, and the session's live clock (snapshot.at while stale).
// - the stage: the scene at its stop; strips naming the stale stream ("Live view paused, <state> · last update
//   <snapshot.at>"), section 5.5's live_polling banners, each snapshot.banners name and the scene's .degraded; "The lab is
//   quiet" with no run in scope and every agent idle; when the scene cannot load, its named state with a link to the List;
//   when the studio's read is refused, its problem panel with a retry. The floor rail (the phone) and the LEVELS rail
//   (980 px or more): the six levels, with scene.levels()' waiting and blocked counts; a floor stop's header says
//   "<present> here" from the same counts. Without a scene no count is shown. ?view=roster and ?view=list mount S4's
//   Roster and List over the stage, S4's cards sit in the sheet at the floor and agent stops: each by a dynamic import,
//   "This panel is not available yet" when it fails.
// - the sheet (below 980 px: three detents, peek 112 px, half and full; the tabs Waiting, Activity and Runs) or the
//   CONTEXT panel (wide; Waiting is the rail's WAITING ON YOU): HomeView.waiting oldest first, each card linked to its
//   gate; this session's transients ("since you opened"); HomeView.active, the last five finished, the riser (the ledger
//   station, "runs in view") and HomeView.health. The scene's occlusion: at the phone, the larger of the sheet's height and
//   the band the local page's #main-action covers, and the floor rail's right inset; zero when wide.
// - the MainButton of CONSOLE_DESIGN.md section 5.3; a polite region announcing only an agent that starts waiting for
//   the owner, one that becomes blocked and a delivered run, at most one every 5 s (Home's only live region; its queue and
//   spacing outlive a stop change); the scene's floor moves as a chip over the stage's bottom band (art brief section 7),
//   visual only and one at a time; the footer's "studio <tier> · engine <wasm|none> · 3d <ms>" (section 30.3's 6.1).
// Interaction (section 7), all of it here (S4's modules add no page-level handler): the keys 0 (the building), 1 to 6
// (the levels from the lobby up), the arrows between agents in catalogue order (the focused one is named on the stage),
// Enter (its stop) and Esc (back); on the stage a tap reaches the scene, whose onPick opens that stop; two fingers that
// come together go up one stop only when the pinch began at zoom 1, else a pinch zooms (continuous, about the fingers'
// midpoint); the wheel zooms about the cursor; the keys + = - zoom about the centre, 0 goes to the building and resets
// the zoom; the zoom control has Zoom in, Zoom out and Reset zoom; at the building any of these zooming past 2.5x enters
// the floor stop of the level drawn under its centre (the scene's levelAt; none there: it zooms on to 4x); when zoomed
// one finger pans and is then no tap, double tap or flick; a double tap resets a zoomed view, else goes to the building; at a floor stop a vertical flick of 48 px
// goes to the next level, up the building for a flick up. While the stage is mounted the client's vertical swipes are off (Bot API
// 7.7). Every link built from data goes through routeHref. Nothing is approved here (AGENT_STUDIO.md:31).
import { ApiError } from "../api.js";
import { studioSession } from "../studio/ui/session.js";
import { fmtUsd, h, laterPanel, namedState, problemPanel, routeHref, setMainButton, skeleton } from "./common.js";
import { meter, runRow } from "./runs.js";

// [level, name, elevation, rail tick], from the lobby up: the keys 1 to 6 (CONSOLE_DESIGN.md section 2)
const LEVELS = [["lobby", "LOBBY", "±0", "0"], ["drafting", "DRAFTING", "+1", "1"], ["stacks", "STACKS", "+2", "2"],
  ["bench", "BENCH", "+3", "3"], ["press", "PRESS", "+4", "4"], ["review", "REVIEW", "R", "R"]];
const LEVEL = Object.fromEntries(LEVELS.map((row) => [row[0], row]));
// AgentId in catalogue order (plan/ir.py:114), its name and its home level
const AGENTS = [["intake", "Intake", "lobby"], ["planner", "Planner", "drafting"], ["researcher", "Researcher", "stacks"],
  ["data_engineer", "Data engineer", "bench"], ["analyst", "Analyst", "bench"], ["reporter", "Reporter", "press"],
  ["critic", "Critic", "review"]];
const AGENT = Object.fromEntries(AGENTS.map((row) => [row[0], row]));
const STATION_LEVEL = { door: "lobby", owner: "lobby", dag_board: "drafting", vault: "stacks", window: "stacks",
  kernels: "bench", outbox: "press", clock: "review" };          // the ledger is the spine: no level
const KPIS = [["work", "WORK", ["working", "thinking", "reviewing", "handing_off"]],
  ["wait", "WAIT", ["queued", "waiting", "paused", "waiting_owner"]], ["stuck", "STUCK", ["blocked"]], ["rest", "REST", ["idle", "done"]]];
const TONE = { waiting_owner: "warning", blocked: "critical", paused: "serious", done: "good", idle: "idle", queued: "idle",
  waiting: "idle" };                                             // the kit's status shapes; the rest work: "good"
const POLLING = { ios: "Live updates: checked every 2 s on iOS", quick_tunnel: "Live updates: checked every 2 s (quick tunnel)",
  failures: "Live updates: the stream failed; checked every 2 s" };             // section 5.5's banners
const STALE = ["reconnecting", "offline"];
const NO_ENGINE = ["studio_engine_unavailable", "studio_engine_error"];
const SAY_MS = 5000;
const TAP_MS = 300;
const FLICK_PX = 48;
const ENTER_SCALE = 2.5;                                         // a zoom past this at the building enters the floor under it
const [TOAST_MS, TOAST_IN_MS, TOAST_FADE_MS] = [2400, 300, 140];  // a floor move's chip: on show, its ease in, the reduced fade

const hms = (ms) => new Date(ms).toTimeString().slice(0, 8);     // the database's instant, in the client's time zone
const hm = (iso) => new Date(iso).toTimeString().slice(0, 5);
const tagOf = (snap, runId) => snap?.runs.find((run) => run.run_id === runId)?.tag ?? null;
const has = (table, key) => typeof key === "string" && Object.hasOwn(table, key);   // never an Object.prototype name

// The polite region (AGENT_STUDIO.md section 10): three things, at most one every 5 s. The page's, not one mount's: a stop
// change mounts Home again, and the queue and the spacing carry on in the same element.
const say = h("p", "announce");
say.setAttribute("role", "status");
say.setAttribute("aria-live", "polite");
const queue = [];                                                // {text, agent, state}: agent null for a delivery
let saidAt = -Infinity;
let sayTimer = 0;
// An item is dropped when its agent is no longer in the state it announced (the owner was away while it changed).
function untrue(item) {
  const snap = studioSession().snapshot;
  return item.agent !== null && snap !== null && snap.agents.find((p) => p.agent === item.agent)?.state !== item.state;
}
function flush() {
  if (sayTimer || !say.isConnected) return;                      // off Home, the queue waits for its next mount
  while (queue.length && untrue(queue[0])) queue.shift();
  if (!queue.length) return;
  const wait = saidAt + SAY_MS - performance.now();
  if (wait > 0) { sayTimer = setTimeout(() => { sayTimer = 0; flush(); }, wait); return; }
  say.textContent = queue.shift().text;
  saidAt = performance.now();
  flush();
}

function age(ms) {
  const minutes = Math.floor(Math.max(0, ms) / 60000);
  return minutes < 1 ? "<1m" : minutes < 60 ? `${minutes}m` : `${Math.floor(minutes / 60)}h`;
}

function building() { location.hash = "#/"; }
function floor(level) { location.hash = routeHref(["studio", "floor", level]); }
function agentStop(agent) { location.hash = routeHref(["studio", "agent", agent]); }
function back() { if (history.length > 1) history.back(); else location.hash = "#/"; }

export async function mount(el, { params, query, signal }) {
  const level = params.level ?? null;
  const agent = params.agent ?? null;
  if (level !== null && !has(LEVEL, level)) throw new ApiError(0, "not_found", `The studio has no level ${level}`);
  if (agent !== null && !has(AGENT, agent)) throw new ApiError(0, "not_found", `The studio has no agent ${agent}`);
  const stop = level !== null ? { kind: "floor", id: level } : agent !== null ? { kind: "agent", id: agent } : { kind: "building" };
  const mode = ["roster", "list"].includes(query.get("view")) ? query.get("view") : "section";
  const session = studioSession();
  const cleanups = [];
  const painted = new Map();
  const once = (name, key, draw) => { if (painted.get(name) !== key) { painted.set(name, key); draw(); } };
  const wide = matchMedia("(min-width: 980px)");
  let studioError = null;

  // ---- the DOM: the LEVELS rail, the stage, the sheet, the polite region
  const root = h("div", "lab");
  Object.assign(root.dataset, { stop: stop.kind, mode, state: "loading" });
  const rail = h("aside", "lab-rail");
  const railLevels = h("nav", "rail-levels");
  railLevels.setAttribute("aria-label", "Levels");
  const railWaiting = h("div", "rail-waiting");
  rail.append(h("h2", "rail-head", "Levels"), railLevels, h("h2", "rail-head", "Waiting on you"), railWaiting);

  const stage = h("div", "lab-stage");
  const host = h("div", "lab-canvas");                           // the scene's: its canvas and labels go in here
  const top = h("div", "stage-top");
  const head = h("header", "stop-head");
  const strips = h("div", "lab-strips");
  const focusLine = h("p", "agent-focus");
  top.append(head, strips, focusLine);
  const floorRail = h("nav", "floor-rail");
  floorRail.setAttribute("aria-label", "Floors");
  const quiet = h("p", "quiet", "The lab is quiet");
  const state = h("div", "stage-state");
  const zoomCtl = h("div", "zoom-ctl");                          // the view transform's three buttons (the zoom contract)
  zoomCtl.setAttribute("role", "group");
  zoomCtl.setAttribute("aria-label", "Zoom");
  for (const [label, icon, go] of [["Zoom in", "plus", () => zoomBy(1.5)], ["Zoom out", "minus", () => zoomBy(1 / 1.5)],
    ["Reset zoom", "rotate-ccw", () => zoomTo(1)]]) {
    const button = h("button", "zoom-btn");
    button.type = "button";
    button.setAttribute("aria-label", label);
    const mark = h("i");
    mark.dataset.icon = icon;
    button.append(mark);
    button.addEventListener("click", go);
    zoomCtl.append(button);
  }
  stage.append(host, top, zoomCtl, floorRail, quiet, state);
  const modeBox = h("div", "lab-mode");
  if (mode !== "section") {                                      // the mode's box covers the stage: nothing under it is read or tabbed to
    stage.append(modeBox);
    for (const covered of [host, top, floorRail]) {              // inert, and hidden for readers that ignore it
      covered.inert = true;
      covered.setAttribute("aria-hidden", "true");
    }
  }

  const sheet = h("section", "lab-panel");
  sheet.setAttribute("aria-label", "Context");
  Object.assign(sheet.dataset, { detent: "peek", tab: "waiting" });
  const tabbar = h("div", "tabbar");
  const tablist = h("div");                                      // a tablist owns tabs only: the handle sits beside it
  tablist.setAttribute("role", "tablist");
  const handle = h("button", "sheet-handle ib", "⌃");
  handle.type = "button";
  handle.setAttribute("aria-label", "Resize the sheet");
  const card = h("div", "stop-card");
  const panes = {};
  const tabs = {};
  for (const [name, label] of [["waiting", "Waiting"], ["activity", "Activity"], ["runs", "Runs"]]) {
    tabs[name] = h("button", "", label);
    tabs[name].type = "button";
    tabs[name].dataset.tab = name;
    tabs[name].setAttribute("role", "tab");
    tabs[name].setAttribute("aria-selected", String(name === "waiting"));
    tabs[name].addEventListener("click", () => pick(name));
    tablist.append(tabs[name]);
    panes[name] = h("div", "tabpanel");
    panes[name].dataset.tab = name;
    panes[name].setAttribute("role", "tabpanel");
  }
  tabbar.append(tablist, handle);
  sheet.append(tabbar, ...(stop.kind === "building" ? [] : [card]), panes.waiting, panes.activity, panes.runs);
  say.textContent = "";                                          // said already: not again as the region moves in
  const where = stop.kind === "floor" ? LEVEL[stop.id][1] : stop.kind === "agent" ? AGENT[stop.id][1] : null;
  root.append(h("h1", "vh", where ? `Studio: ${where}` : "Studio"), rail, stage, sheet, say);   // the page's heading, for readers

  const ticks = {};
  const rows = {};
  for (const [id, name, elevation, tick] of [...LEVELS].reverse()) {
    ticks[id] = h("a", "floor-tick");
    ticks[id].setAttribute("href", routeHref(["studio", "floor", id]));
    ticks[id].dataset.level = id;
    ticks[id].append(h("span", "num", tick));
    floorRail.append(ticks[id]);
    rows[id] = h("a", "rail-level");
    rows[id].setAttribute("href", routeHref(["studio", "floor", id]));
    rows[id].dataset.level = id;
    rows[id].append(h("span", "elev", elevation), h("b", "", name),
      Object.assign(h("span", "count num"), { title: "scene.levels(): present" }));
    railLevels.append(rows[id]);
    if (stop.id === id) for (const a of [ticks[id], rows[id]]) a.setAttribute("aria-current", "page");
  }
  const here = h("span", "here num");
  here.title = "scene.levels(): present";
  const badge = h("span", "status status-badge");
  const since = h("span", "num");
  if (stop.kind === "floor") {
    const out = h("a", "back", "‹");
    out.setAttribute("href", "#/");
    out.setAttribute("aria-label", "The building");
    const [, name, elevation] = LEVEL[stop.id];
    head.append(out, h("span", "elev", `▽ ${elevation}`), h("b", "", name), here);
  } else if (stop.kind === "agent") {
    const out = h("a", "back", "‹");
    out.setAttribute("href", routeHref(["studio", "floor", AGENT[stop.id][2]]));
    out.setAttribute("aria-label", "Its floor");
    head.append(out, h("b", "", AGENT[stop.id][1]), badge, since);
  } else head.hidden = true;
  el.replaceChildren(root);
  flush();                                                       // what waited while Home was not shown

  // ---- the sheet
  function pick(name) {
    sheet.dataset.tab = name;
    for (const [key, tab] of Object.entries(tabs)) tab.setAttribute("aria-selected", String(key === name));
    if (sheet.dataset.detent === "peek") detent("half");
  }
  function detent(name) {
    sheet.dataset.detent = name;
    occlude();
  }
  handle.addEventListener("click", () => detent({ peek: "half", half: "full", full: "peek" }[sheet.dataset.detent]));
  let occluded = 0;                                              // the bottom occlusion last sent: the toast sits above it
  let moved = null;                                              // the floor move's chip on show (moveToast)
  let sent = "";
  // the sheet below, and the floor rail's width on the right; measured at each paint (the KPI strip and the local page's
  // button move the stage and its band without resizing it), sent when it changes or to a new scene (force)
  function occlude(force = false) {
    const box = stage.getBoundingClientRect();
    const rail = wide.matches ? 0 : Math.round(box.right - floorRail.getBoundingClientRect().left);
    // the phone's local page: its #main-action (views/common.js) floats over the stage's bottom band, above the sheet
    const button = wide.matches ? null : document.getElementById("main-action")?.getBoundingClientRect();
    const under = button && button.height > 0 ? box.bottom - button.top : 0;
    occluded = wide.matches ? 0 : Math.round(Math.max(sheet.getBoundingClientRect().height, under));
    if (moved) moved.style.setProperty("bottom", `${occluded + 8}px`);
    if (!session.scene || (force !== true && sent === `${occluded} ${rail}`)) return;
    sent = `${occluded} ${rail}`;
    session.scene.setOcclusion(occluded, rail);
  }
  // ---- zoom: the scene owns the view transform; Home only drives it (setZoom about a stage point, panBy)
  const scale = () => session.scene?.zoom().scale ?? 1;
  // every zoom (pinch, wheel, the buttons, the keys) comes here: at the building, a zoom in past ENTER_SCALE enters the floor
  // of the level drawn under its centre (the scene's levelAt), and the stop's glide starts from the zoomed view; none there: it zooms
  let entering = false;
  function zoomTo(next, x, y) {                                  // about (x, y) in CSS px of the stage, else its centre
    const box = host.getBoundingClientRect();
    const [cx, cy] = [x ?? box.width / 2, y ?? box.height / 2];
    if (entering) return;
    if (stop.kind === "building" && next > ENTER_SCALE && next > scale() && typeof session.scene?.levelAt === "function") {
      const level = session.scene.levelAt(cx, cy);
      if (has(LEVEL, level)) { entering = true; floor(level); return; }
    }
    session.scene?.setZoom(next, cx, cy);
  }
  const zoomBy = (factor) => { if (session.scene) zoomTo(scale() * factor); };
  wide.addEventListener("change", occlude);

  // ---- painting: each part redrawn only when what it shows changed
  const kpi = document.getElementById("kpi");
  const live = document.getElementById("live");
  const clock = document.getElementById("clock");
  const stale = () => STALE.includes(session.state.state);
  const nowMs = () => session.now() ?? (session.home ? Date.parse(session.home.at) : null);

  function fig(key, label, value, source) {
    const box = h("span", "kpi-fig");
    box.dataset.kpi = key;
    box.title = source;
    if (label) box.append(h("span", "kpi-k", label), " ");
    box.append(h("span", "num", value));
    return box;
  }

  function paintKpi(snap, home) {
    once("kpi", JSON.stringify([snap?.agents.map((a) => a.state), home?.waiting.length, home?.spend]), () => {
      const first = h("span", "kpi-line");
      const second = h("span", "kpi-line");
      if (snap) {
        for (const [key, label, states] of KPIS) {
          const count = snap.agents.filter((a) => states.includes(a.state)).length;
          first.append(fig(key, label, count, `count of snapshot.agents[].state in ${states.join(", ")}`));
        }
      }
      if (home) {
        second.append(fig("you", "YOU", home.waiting.length, "HomeView.waiting: one per open gate or question batch"));
        const { today_usd: today, cap_usd: cap, warn } = home.spend;
        const spend = fig("spend", "", `${fmtUsd(today)}${cap === null ? "" : ` / ${fmtUsd(cap)}`} today`,
          "SpendView.today_usd / SpendView.cap_usd");
        if (warn) spend.dataset.warn = "true";
        second.append(spend);
      }
      kpi.replaceChildren(first, second);
      kpi.hidden = !snap && !home;
    });
  }

  function paintLive(snap) {
    const st = session.state.state;
    live.hidden = !snap;
    live.dataset.state = st === "live" ? "live" : stale() ? "stale" : "polling";
    if (!snap) return;
    const ms = stale() ? Date.parse(snap.at) : session.now();
    clock.textContent = hms(ms);
    clock.title = stale() ? "snapshot.at" : "the live clock: snapshot.at and delta.at";
    clock.setAttribute("datetime", new Date(ms).toISOString());
  }

  function paintStrips(snap) {
    const { state: st, reason } = session.state;
    const list = [];
    if (snap && STALE.includes(st)) list.push([st, `Live view paused, ${st} · last update ${hms(Date.parse(snap.at))}`]);
    if (st === "polling" && POLLING[reason]) list.push([`live_polling:${reason}`, POLLING[reason]]);
    for (const name of snap?.banners ?? []) list.push([name, `Degraded: ${name}`]);
    if (session.scene?.degraded) list.push([session.scene.degraded, `Degraded: ${session.scene.degraded}`]);
    once("strips", JSON.stringify(list), () => strips.replaceChildren(...list.map(([name, text]) => {
      const strip = h("p", "strip", text);
      strip.dataset.name = name;
      return strip;
    })));
  }

  function paintLevels() {
    const counts = session.scene ? Object.fromEntries(session.scene.levels().map((one) => [one.level, one])) : null;
    once("levels", JSON.stringify(counts), () => {
      for (const [id, name, , tick] of LEVELS) {
        const c = counts?.[id];
        const badges = [];
        if (c?.waiting) badges.push(Object.assign(h("span", "badge wait", c.waiting), { title: "scene.levels(): waiting" }));
        if (c?.blocked) badges.push(Object.assign(h("span", "badge block", c.blocked), { title: "scene.levels(): blocked" }));
        ticks[id].replaceChildren(ticks[id].firstChild, ...badges);
        // WCAG 2.5.3: the name starts with the tick's visible text; the badges' counts are in it, so they are hidden from it
        const label = `${tick} ${name}`;
        ticks[id].setAttribute("aria-label", c ? `${label}: ${c.present} here, ${c.waiting} waiting, ${c.blocked} blocked` : label);
        rows[id].querySelector(".count").textContent = c ? String(c.present) : "";
        for (const old of rows[id].querySelectorAll(".badge")) old.remove();
        rows[id].append(...badges.map((b) => b.cloneNode(true)));
        for (const b of badges) b.setAttribute("aria-hidden", "true");
      }
      if (stop.kind === "floor") here.textContent = counts?.[stop.id] ? `${counts[stop.id].present} here` : "";
    });
  }

  function paintStop(snap) {
    if (stop.kind !== "agent") return;
    const p = snap?.agents.find((one) => one.agent === stop.id);
    badge.textContent = p?.state ?? "";
    badge.dataset.s = TONE[p?.state] ?? "good";
    badge.title = "AgentPresence.state";
    const now = nowMs();
    since.textContent = p && now !== null ? age(now - Date.parse(p.since)) : "";
    since.title = "AgentPresence.since";
  }

  let focus = stop.kind === "agent" ? AGENTS.findIndex((row) => row[0] === stop.id) : null;
  function paintFocus(snap) {
    focusLine.hidden = focus === null;
    if (focus === null) return;
    const p = snap?.agents.find((one) => one.agent === AGENTS[focus][0]);
    const act = p?.activities[0];
    const doing = p ? `${p.state}${act ? `: ${act.note ?? act.title}` : ""}` : null;   // no note under local_only
    focusLine.textContent = [AGENTS[focus][1], doing].filter(Boolean).join(" · ");
  }

  function paintState() {
    zoomCtl.hidden = !session.scene || mode !== "section";
    const error = session.sceneError;
    const key = studioError ? `e ${studioError.code} ${studioError.message}` : error ? `s ${error.message}` : "";
    once("state", key, () => {
      if (studioError) { problemPanel(state, studioError, { retry: open }); return; }
      if (!error) { state.replaceChildren(); return; }
      const box = namedState(error.code, error.message);
      const link = h("a", "", "Open the List");
      link.setAttribute("href", routeHref([], { view: "list" }));
      box.append(" ", link);
      state.replaceChildren(box);
    });
  }

  function waitCard(item, snap, now) {
    const link = h("a", "wait-card");
    link.setAttribute("href", routeHref(["run", item.run_id, "gate", item.id]));
    const who = snap?.agents.find((p) => p.activities.some((act) => act.gate_id === item.id
      || (item.object === "questions" && act.reason === "question" && act.run_id === item.run_id)));
    const parts = [who ? AGENT[who.agent][1] : null, item.object === "gate" ? `${item.gate_kind} gate` : "Questions",
      tagOf(snap, item.run_id), now === null ? null : age(now - Date.parse(item.opened_at))];
    const line = h("span", "wait-line num", `◆ ${parts.filter(Boolean).join(" · ")}`);
    line.title = "WaitingItem.gate_kind, run_id, opened_at";
    link.append(line, h("span", "wait-title", item.title));
    if (item.deadline_at) {
      const due = h("time", "meta num", `due ${hm(item.deadline_at)}`);
      due.title = "WaitingItem.deadline_at";
      link.append(due);
    }
    return link;
  }

  function paintWaiting(snap, home) {
    const now = nowMs();
    const who = snap?.agents.map((p) => p.activities.map((a) => [a.gate_id, a.reason, a.run_id]));
    // a refused read paints once per error: its panel is a role=alert, so a repaint would be announced again
    const key = session.homeError ? `e ${session.homeError.code} ${session.homeError.message}`
      : JSON.stringify([home?.waiting, snap?.runs, who, now === null ? 0 : Math.floor(now / 60000)]);
    once("waiting", key, () => {
      for (const box of [panes.waiting, railWaiting]) {
        if (session.homeError) problemPanel(box, session.homeError, { retry: open });
        else if (!home) skeleton(box, "list");
        else if (!home.waiting.length) box.replaceChildren(h("p", "meta empty", "Nothing is waiting for you"));
        else box.replaceChildren(...home.waiting.map((item) => waitCard(item, snap, now)));
      }
      tabs.waiting.textContent = home ? `Waiting ${home.waiting.length}` : "Waiting";
      tabs.waiting.title = home ? "HomeView.waiting" : "";
    });
  }

  function paintActivity() {
    once("activity", JSON.stringify(session.activity.map((t) => t.id)), () => {
      const list = h("ol", "act-list");
      for (const t of session.activity) {
        const row = h("li", "act-row");
        row.title = t.label;
        row.append(Object.assign(h("time", "num", hm(t.at)), { title: "Transient.at" }),
          ` ${t.source ?? "?"} → ${t.target ?? "?"} · ${t.artifact_kinds.join(", ") || t.kind}`);
        list.append(row);
      }
      panes.activity.replaceChildren(h("h2", "pane-head", "Since you opened"),
        list.childElementCount ? list : h("p", "meta empty", "Nothing has moved since you opened"));
    });
  }

  function paintRuns(snap, home) {
    const ledger = snap?.stations.find((s) => s.station === "ledger") ?? null;
    once("runs", JSON.stringify([home?.active, home?.recent, home?.health, ledger, session.homeError?.message]), () => {
      if (session.homeError) { problemPanel(panes.runs, session.homeError, { retry: open }); return; }
      if (!home) { skeleton(panes.runs, "list"); return; }
      const out = [];
      if (ledger && typeof ledger.detail.used === "number") {
        const riser = h("div", "riser");
        riser.append(h("span", "kpi-k", "Runs in view"), " ",
          meter(ledger.detail.used, 0, ledger.detail.cap ?? 0, "the ledger station's detail.used / detail.cap"));
        if (ledger.detail.budget === "warning_80" || ledger.detail.budget === "exhausted") riser.dataset.warn = "true";
        out.push(riser);
      }
      const list = (cards) => { const ul = h("ul", "runlist"); ul.append(...cards.map(runRow)); return ul; };
      out.push(h("h2", "pane-head", "Active"), home.active.length ? list(home.active) : h("p", "meta empty", "No active runs"));
      if (home.recent.length) out.push(h("h2", "pane-head", "Last 5 finished"), list(home.recent));
      if (home.health.length) {
        const ul = h("ul", "health");
        for (const one of home.health) {
          const row = h("li");
          const st = h("span", "status", one.name);
          st.dataset.s = { up: "good", down: "critical" }[one.state] ?? "idle";
          row.append(st, " ", h("span", "meta", [one.state, one.detail].filter(Boolean).join(" · ")));
          ul.append(row);
        }
        out.push(h("h2", "pane-head", "Health"), ul);
      }
      panes.runs.replaceChildren(...out);
    });
  }

  // CONSOLE_DESIGN.md section 5.3: [text, the route's parts]
  function action(snap, home) {
    if (stop.kind === "agent") {
      const p = snap?.agents.find((one) => one.agent === stop.id);
      const act = p?.state === "waiting_owner" ? p.activities.find((a) => a.state === "waiting_owner" && a.gate_id) : null;
      if (act) return ["Review gate", ["run", act.run_id, "gate", act.gate_id]];
    }
    const tag = (runId) => (tagOf(snap, runId) ? ` · ${tagOf(snap, runId)}` : "");
    const item = home?.waiting[0];
    if (item) {
      const text = item.object === "gate" ? `Review ${item.gate_kind} gate` : "Answer questions";
      return [text + tag(item.run_id), ["run", item.run_id, "gate", item.id]];
    }
    const delivered = session.activity.find((t) => t.kind === "delivery");
    if (delivered) return [`Open run${tag(delivered.run_id)}`, ["run", delivered.run_id]];
    return ["New request", ["new"]];
  }
  let shown = null;
  function paintMain(snap, home) {
    const [text, parts] = action(snap, home);
    const key = JSON.stringify([text, parts]);
    if (key === shown) return;
    shown = key;
    setMainButton({ text, onClick() { location.hash = routeHref(parts); }, signal });
  }

  function paintFoot() {
    const scene = session.scene;
    if (!scene) return;
    const first = scene.info().firstFrameMs;
    const text = ` · studio ${scene.tier} · engine ${NO_ENGINE.includes(scene.degraded) ? "none" : "wasm"}`
      + (first == null ? "" : ` · 3d ${Math.round(first)}`);
    let foot = document.getElementById("studio-foot");
    if (!foot) {
      foot = h("span");
      foot.id = "studio-foot";
      document.getElementById("who").append(foot);
    }
    if (foot.textContent !== text) foot.textContent = text;
  }

  function paint() {
    if (signal.aborted) return;
    const { snapshot: snap, home } = session;
    root.dataset.state = snap ? "ready" : studioError ? "error" : "loading";
    paintKpi(snap, home);
    paintLive(snap);
    paintStrips(snap);
    paintLevels();
    paintStop(snap);
    paintFocus(snap);
    quiet.hidden = !(snap && snap.runs.length === 0 && snap.agents.every((a) => a.state === "idle"));
    paintState();
    paintWaiting(snap, home);
    paintActivity();
    paintRuns(snap, home);
    paintMain(snap, home);
    paintFoot();
    occlude();                                                   // the local page's button is part of the bottom band
  }

  // ---- what the polite region hears (its queue and spacing are the module's, above)
  const known = new Map((session.snapshot?.agents ?? []).map((p) => [p.agent, p.state]));
  function hear(change) {
    if (change.kind === "snapshot") {
      known.clear();
      for (const p of change.data.agents) known.set(p.agent, p.state);
    } else if (change.kind === "presence") {
      const p = change.data.presence;
      const was = known.get(p.agent);
      known.set(p.agent, p.state);
      if (p.state === was) return;
      if (p.state === "waiting_owner") queue.push({ text: `${AGENT[p.agent][1]} is waiting for you`, agent: p.agent, state: p.state });
      if (p.state === "blocked") queue.push({ text: `${AGENT[p.agent][1]} is blocked`, agent: p.agent, state: p.state });
    } else if (change.kind === "transient" && change.data.transient.kind === "delivery") {
      const tag = tagOf(session.snapshot, change.data.transient.run_id);
      queue.push({ text: tag ? `Run ${tag} delivered` : "A run was delivered", agent: null, state: null });
    }
    flush();
  }

  // ---- the scene's picks and floor moves
  // a floor move (art brief section 7): a chip bottom-centre above the sheet, the agent's pip and name, arrow-right, the
  // level's badge and name; 2.4 s, one at a time; visual only (aria-hidden), app.css's .move-toast moves it
  function moveToast(who, to) {
    moved?.remove();
    const chip = h("div", "move-toast");
    chip.setAttribute("aria-hidden", "true");
    const pip = h("span", "move-pip");
    pip.style.setProperty("background", `var(--c${AGENTS.findIndex((row) => row[0] === who) + 1})`);
    const arrow = h("span", "move-arrow");                       // the kit renders its <i data-icon> as an svg in here
    arrow.dataset.glyph = "arrow-right";
    const icon = h("i");
    icon.dataset.icon = "arrow-right";
    arrow.append(icon);
    const level = LEVELS.findIndex((row) => row[0] === to);
    const mark = h("span", "move-lv num", LEVELS[level][2]);
    mark.style.setProperty("background", `var(--lv-${level}, var(--ink))`);
    chip.append(pip, h("span", "", AGENT[who][1]), arrow, mark, h("b", "", LEVELS[level][1]));
    chip.style.setProperty("bottom", `${occluded + 8}px`);
    stage.append(chip);
    window.UI?.init?.(chip);
    // the Web Animations API: base.css stops CSS animations under reduced motion, which keeps only the 140 ms fade
    const [edge, rise] = matchMedia("(prefers-reduced-motion: reduce)").matches ? [TOAST_FADE_MS, "none"]
      : [TOAST_IN_MS, "translateY(8px)"];
    chip.animate([{ opacity: 0, transform: rise }, { opacity: 1, transform: "none", offset: edge / TOAST_MS },
      { opacity: 1, transform: "none", offset: 1 - edge / TOAST_MS }, { opacity: 0, transform: "none" }],
    { duration: TOAST_MS, fill: "both" });
    setTimeout(() => { chip.remove(); if (moved === chip) moved = null; }, TOAST_MS);
    moved = chip;
  }
  const off = session.on((change) => {
    if (change.kind === "pick") {
      const { kind, id } = change.pick;
      if (kind === "agent" && has(AGENT, id)) agentStop(id);
      const to = kind === "level" ? id : kind === "station" && has(STATION_LEVEL, id) ? STATION_LEVEL[id] : null;
      if (has(LEVEL, to)) floor(to);
      return;
    }
    if (change.kind === "scene_event") {
      const { kind, agent: who, to } = change.event ?? {};
      if (kind === "floor_move" && has(AGENT, who) && has(LEVEL, to)) moveToast(who, to);   // CONSOLE_DESIGN.md 4.7
      return;
    }
    hear(change);
    if (change.kind === "scene") occlude(true);
    paint();
  });

  // ---- the keys (CONSOLE_DESIGN.md section 7)
  function onKey(e) {
    if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.target.closest?.("input, textarea, select, [contenteditable], .library")) return;
    const digit = "0123456".indexOf(e.key);
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
    if (e.key === "0") { if (scale() > 1) zoomTo(1); building(); }
    else if (["+", "=", "-"].includes(e.key) && mode === "section") zoomBy(e.key === "-" ? 1 / 1.5 : 1.5);
    else if (digit > 0) floor(LEVELS[digit - 1][0]);
    else if (step) {
      focus = focus === null ? (step > 0 ? 0 : AGENTS.length - 1) : (focus + step + AGENTS.length) % AGENTS.length;
      paintFocus(session.snapshot);
    } else if (e.key === "Enter" && focus !== null && !e.target.closest?.("a, button")) agentStop(AGENTS[focus][0]);
    else if (e.key === "Escape") back();
    else return;
    e.preventDefault();
  }

  // ---- the stage's gestures (CONSOLE_DESIGN.md section 7): taps reach the scene's own hit test on its canvas
  function upOneStop() {
    if (stop.kind === "agent") floor(AGENT[stop.id][2]);
    else if (stop.kind === "floor") building();
  }
  const fingers = new Map();
  let pinch = null;                                              // two fingers' first spread and the scale then
  let panEnded = false;                                          // a click right after a pan is no pick
  let many = false;                                              // this gesture had two fingers: nothing else of it counts
  let lastTap = null;
  const spread = () => { const [a, b] = [...fingers.values()]; return Math.hypot(a.x - b.x, a.y - b.y); };
  host.addEventListener("pointerdown", (e) => {
    fingers.set(e.pointerId, { x0: e.clientX, y0: e.clientY, x: e.clientX, y: e.clientY, panned: false });
    if (fingers.size === 2) { pinch = { spread: Math.max(spread(), 1), scale: scale() }; many = true; }
  });
  host.addEventListener("pointermove", (e) => {
    const f = fingers.get(e.pointerId);
    if (!f) return;
    if (!e.buttons) { fingers.delete(e.pointerId); return; }     // released outside the stage: no press is held
    const [x, y] = [f.x, f.y];
    f.x = e.clientX;
    f.y = e.clientY;
    const box = host.getBoundingClientRect();
    if (pinch !== null && fingers.size === 2) {                  // continuous, about the fingers' midpoint
      const [a, b] = [...fingers.values()];
      zoomTo(pinch.scale * spread() / pinch.spread, (a.x + b.x) / 2 - box.left, (a.y + b.y) / 2 - box.top);
    } else if (!many && fingers.size === 1 && scale() > 1) {      // zoomed in, one finger pans: no tap, double tap or flick
      session.scene.panBy(f.x - x, f.y - y);
      if (Math.hypot(f.x - f.x0, f.y - f.y0) > 10) f.panned = true;
    }
  });
  host.addEventListener("click", (e) => { if (panEnded) e.stopPropagation(); }, true);
  stage.addEventListener("wheel", (e) => {                       // desktop and trackpad pinch (ctrlKey) alike
    if (!session.scene || mode !== "section") return;
    e.preventDefault();
    const box = host.getBoundingClientRect();
    zoomTo(scale() * Math.exp(-e.deltaY / 500), e.clientX - box.left, e.clientY - box.top);
  }, { passive: false });
  function lift(e) {
    const f = fingers.get(e.pointerId);
    if (!f) return;
    const together = pinch !== null && pinch.scale <= 1 && fingers.size === 2 && e.type === "pointerup"
      && spread() < pinch.spread * 0.75;
    pinch = null;
    fingers.delete(e.pointerId);
    if (many) {
      if (fingers.size === 0) many = false;
      if (together) upOneStop();
      return;
    }
    if (e.type !== "pointerup") return;
    if (f.panned) {
      lastTap = null;
      panEnded = true;
      e.stopPropagation();                                       // the scene's own pointerup would pick
      setTimeout(() => { panEnded = false; }, 50);
      return;
    }
    const dx = f.x - f.x0;
    const dy = f.y - f.y0;
    if (stop.kind === "floor" && Math.abs(dy) >= FLICK_PX && Math.abs(dy) > Math.abs(dx)) {
      const next = LEVELS[LEVELS.findIndex((row) => row[0] === stop.id) + (dy < 0 ? 1 : -1)];
      if (next) floor(next[0]);
      return;
    }
    if (Math.hypot(dx, dy) > 10) { lastTap = null; return; }
    if (lastTap && e.timeStamp - lastTap.t < TAP_MS && Math.hypot(e.clientX - lastTap.x, e.clientY - lastTap.y) < 30) {
      lastTap = null;
      if (scale() > 1) zoomTo(1, e.clientX - host.getBoundingClientRect().left, e.clientY - host.getBoundingClientRect().top);
      else building();
      return;
    }
    lastTap = { t: e.timeStamp, x: e.clientX, y: e.clientY };
  }
  host.addEventListener("pointerup", lift, true);                // capture: before the scene's own pointerup
  host.addEventListener("pointercancel", lift);
  const swipes = (on) => {
    const sdk = window.Telegram?.WebApp;
    if (!sdk?.isVersionAtLeast?.("7.7")) return;
    if (on) sdk.enableVerticalSwipes(); else sdk.disableVerticalSwipes();
  };

  function open() {
    studioError = null;
    paint();
    session.open({ run_id: null, project: null }, { signal }).then(paint, (error) => {
      if (signal.aborted || error?.status === 401) return;       // left, or the expired panel shows (api.js)
      studioError = error instanceof ApiError ? error : new ApiError(0, "client", `The studio failed: ${error?.message}`);
      paint();
      if (!(error instanceof ApiError)) setTimeout(() => { throw error; }, 0);
    });
  }

  // ---- open: the stage, S4's panels, the session's reads. S3's scene can throw here (attach, setStop, levels, setOcclusion):
  // the cleanup is built first, so a throw leaves nothing mounted or registered; the keys and the swipes come last.
  let release = null;
  let timer = 0;
  const cleanup = () => {
    clearInterval(timer);
    off();
    release?.();
    document.removeEventListener("keydown", onKey);
    wide.removeEventListener("change", occlude);
    kpi.hidden = true;
    live.hidden = true;
    swipes(true);
    for (const end of cleanups.splice(0)) end();
  };
  try {
    release = session.mountStage(host, { stop });
    const later = (box, load, start) => laterPanel(box, load, start, signal).then((stopPanel) => {
      if (stopPanel) { if (signal.aborted) stopPanel(); else cleanups.push(stopPanel); }
    });
    if (mode === "roster") later(modeBox, () => import("../studio/ui/roster.js"), (m) => m.mountRoster(modeBox, { session, signal }));
    if (mode === "list") later(modeBox, () => import("../studio/ui/list.js"), (m) => m.mountList(modeBox, { session, signal }));
    if (stop.kind === "floor") {
      later(card, () => import("../studio/ui/cards.js"), (m) => m.mountFloorCard(card, { level: stop.id, session, signal }));
    }
    if (stop.kind === "agent") {
      later(card, () => import("../studio/ui/cards.js"), (m) => m.mountAgentCard(card, { agent: stop.id, session, signal }));
    }
    open();
    occlude();
  } catch (e) { cleanup(); throw e; }
  document.addEventListener("keydown", onKey);
  swipes(false);
  timer = setInterval(paint, 1000);                               // the clock, the ages, levels() and the footer
  return cleanup;
}
