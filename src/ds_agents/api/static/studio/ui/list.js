// The List (docs/contracts/M7.md section 30.3's 6.5 and section 30.5's S4; docs/CONSOLE_DESIGN.md sections 3.2, 3.4, 4.8,
// 5.1, 6, 8 and 11; AGENT_STUDIO.md sections 10 and 12; S4). views/home.js mounts it over the stage for #/?view=list.
//
//   mountList(el, {session, signal}) -> cleanup
//     The accessible equivalent of the scene, every word of it DOM text (no canvas, no image; a badge's icon is the kit's
//     aria-hidden svg): one row per agent of session.snapshot.agents (all seven, catalogue order) with its name (a link
//     to its agent stop, by routeHref), AgentPresence.state (section 3.4's icon, a status colour on waiting_owner, blocked
//     and done only: AGENT_STUDIO.md:136-138), and the run tag and the note, else the title (None under local_only,
//     section 4), of activities[0], the activity its state comes from; then one row per station of snapshot.stations with
//     StationState.station, .state and .label. Each cell is the served value as it is, written by textContent and named
//     in its title (section 6); nothing of section 11. Above the rows, Home's strips, which the List covers (views/
//     home.js's paintStrips; section 4.8 and section 5.5's banners): the stale stream, the polling reason, each
//     snapshot.banners name and the scene's .degraded. Below 980 px the sheet's peek covers the stage's foot, so the List
//     ends that much lower. The rows are repainted in place on every change of the session, so a focused link keeps its
//     focus; before the first snapshot the panel is a skeleton. The cleanup stops the repaints. No key handler: the keys
//     and the polite region are Home's (S1).
import { h, routeHref, skeleton } from "../../views/common.js";

const ICON = { waiting_owner: "bell", blocked: "circle-x", paused: "pause", thinking: "brain", queued: "hourglass",
  done: "circle-check" };
// the kit's status shapes: the colour on the badge's shape, icon and edge, its label in --ink; every other state is ink
const AGENT_TONE = { waiting_owner: "warning", blocked: "critical", done: "good" };
const STATION = { idle: ["idle", null], busy: ["idle", null], attention: ["warning", "bell"],
  degraded: ["serious", "triangle-alert"], down: ["critical", "circle-x"] };   // CONSOLE_DESIGN.md 3.2: a colour carries an icon
const TARGET = { display: "inline-flex", "align-items": "center", "min-width": "44px", "min-height": "44px" };   // section 8
const STALE = ["reconnecting", "offline"];
const POLLING = { ios: "Live updates: checked every 2 s on iOS", quick_tunnel: "Live updates: checked every 2 s (quick tunnel)",
  failures: "Live updates: the stream failed; checked every 2 s" };             // as views/home.js words them
const name = (agent) => agent[0].toUpperCase() + agent.slice(1).replace("_", " ");
const hms = (ms) => new Date(ms).toTimeString().slice(0, 8);     // the database's instant, in the client's time zone

function cell(source, className = "") {
  const td = h("td", className);
  td.title = source;
  return td;
}

function set(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

function table(kind, caption, heads) {
  const wrap = h("div", "tw dense");
  const box = h("table");
  box.dataset.list = kind;
  const row = h("tr");
  for (const head of heads) {
    const th = h("th", "", head);
    th.scope = "col";
    row.append(th);
  }
  const thead = h("thead");
  thead.append(row);
  const body = h("tbody");
  box.append(h("caption", "", caption), thead, body);
  wrap.append(box);
  return [wrap, body];
}

function badge(source) {
  const b = h("span", "status status-badge");
  b.title = source;
  return b;
}

// an agent's state badge: section 3.4's icon, then the state; redrawn only when the state changes
function shape(b, state, tone, icon) {
  b.dataset.s = tone;
  if (b.textContent === state) return;
  const glyph = h("i");
  glyph.dataset.icon = icon;
  b.replaceChildren(...(icon ? [glyph] : []), state);
  if (icon && typeof window.UI?.init === "function") window.UI.init(b);
}
const agentState = (b, state) => shape(b, state, AGENT_TONE[state] ?? "idle", ICON[state]);

// Home's strips (views/home.js's paintStrips), which this panel covers: [name, text]
function named(session) {
  const snap = session.snapshot;
  const { state, reason } = session.state;
  const out = [];
  if (snap && STALE.includes(state)) out.push([state, `Live view paused, ${state} · last update ${hms(Date.parse(snap.at))}`]);
  if (state === "polling" && POLLING[reason]) out.push([`live_polling:${reason}`, POLLING[reason]]);
  for (const one of snap?.banners ?? []) out.push([one, `Degraded: ${one}`]);
  if (session.scene?.degraded) out.push([session.scene.degraded, `Degraded: ${session.scene.degraded}`]);
  return out;
}

export function mountList(el, { session }) {
  const box = h("section", "studio-list");
  box.setAttribute("aria-label", "The studio as a list");
  const strips = h("div", "lab-strips");
  strips.style.setProperty("margin-bottom", "8px");
  const wide = matchMedia("(min-width: 980px)");
  const pad = () => box.style.setProperty("padding-bottom", wide.matches ? "0px" : "calc(var(--peek, 112px) + 12px)");
  let built = null;                                              // the ids the rows were built for
  let listed = null;                                             // the strips shown
  let agents = new Map();                                        // AgentId -> its cells
  let stations = new Map();

  function build(snap) {
    const [agentTable, agentBody] = table("agents", "Agents", ["Agent", "State", "Run", "Doing"]);
    const [stationTable, stationBody] = table("stations", "Stations", ["Station", "State", "Label"]);
    agents = new Map(snap.agents.map((p) => {
      const link = h("a", "", name(p.agent));
      for (const [k, v] of Object.entries(TARGET)) link.style.setProperty(k, v);
      link.setAttribute("href", routeHref(["studio", "agent", p.agent]));
      const first = h("td");
      first.append(link);
      const cells = { state: badge("AgentPresence.state"), tag: cell("Activity.run_tag", "num"),
        doing: cell("Activity.note, else Activity.title (no note under local_only)") };
      const state = cell("AgentPresence.state");
      state.append(cells.state);
      const row = h("tr");
      row.append(first, state, cells.tag, cells.doing);
      agentBody.append(row);
      return [p.agent, cells];
    }));
    stations = new Map(snap.stations.map((s) => {
      const cells = { state: badge("StationState.state"), label: cell("StationState.label") };
      const state = cell("StationState.state");
      state.append(cells.state);
      const row = h("tr");
      row.append(h("td", "", s.station), state, cells.label);
      stationBody.append(row);
      return [s.station, cells];
    }));
    box.replaceChildren(strips, agentTable, stationTable);
    if (box.parentNode !== el) el.replaceChildren(box);
  }

  function paint() {
    const snap = session.snapshot;
    if (snap === null) {
      if (built === null) skeleton(el, "list");
      return;
    }
    const ids = JSON.stringify([snap.agents.map((p) => p.agent), snap.stations.map((s) => s.station)]);
    if (ids !== built) {
      build(snap);
      built = ids;
    }
    const now = named(session);
    if (JSON.stringify(now) !== listed) {
      listed = JSON.stringify(now);
      strips.replaceChildren(...now.map(([one, text]) => {
        const strip = h("p", "strip", text);
        strip.dataset.name = one;
        if (STALE.includes(one)) strip.title = "snapshot.at";
        return strip;
      }));
    }
    for (const p of snap.agents) {
      const cells = agents.get(p.agent);
      const act = p.activities[0];
      agentState(cells.state, p.state);
      set(cells.tag, act ? act.run_tag : "");
      set(cells.doing, act ? act.note ?? act.title : "");
    }
    for (const s of snap.stations) {
      const cells = stations.get(s.station);
      shape(cells.state, s.state, ...STATION[s.state]);
      set(cells.label, s.label);
    }
  }

  pad();
  wide.addEventListener("change", pad);                          // the phone's sheet covers its peek
  paint();
  const off = session.on(paint);
  return () => {
    off();
    wide.removeEventListener("change", pad);
  };
}
