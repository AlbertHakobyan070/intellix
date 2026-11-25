// The Roster (docs/contracts/M7.md section 30.3's 6.5, section 30.4's setRoster and attach; AGENT_STUDIO.md section 8;
// CONSOLE_DESIGN.md sections 3.4, 5, 6, 8 and 11; S4). views/home.js mounts it over the stage for #/?view=roster.
//
//   mountRoster(el, {session, signal}) -> cleanup
//     Eight tiles: the seven agents in catalogue order (never sorted by state), then Services; one tile per row while the
//     Roster itself is under 600 px wide (Services a full-width section under the agents), two columns from 600 px (the
//     grid's own width, read on each resize). An agent's tile: its figure's window (88 px square, at the left), then its
//     name (a link to its stop, by routeHref) with its state chip (AgentPresence.state, section 3.4's icon) on one row,
//     and of activities[0], the activity the state comes from, the activity line (the note, else the title: no note under local_only), then the run tag and the ETA band. Services:
//     each station's id, StationState.state and .label. Every value names its served field in its title; nothing of
//     section 11. The figures: el overlays the stage, so a layer filling el has the stage's box. The session's one scene
//     is attached to that layer, under the tiles, and scene.setRoster gets each window's rect in stage px, again whenever
//     one moves (a scroll, a resize, a repaint); the high and medium tiers draw the agents' bots there, the building's
//     figures. At the low and 2d tiers, and with no scene, each window shows a 2D glyph (the identity dot, --c1 to --c7,
//     and the state icon) and the layer is hidden. Above the tiles, Home's strips, which the Roster covers (views/home.js's paintStrips; CONSOLE_DESIGN.md
//     section 4.8 and section 5.5's banners): the stale stream, the polling reason, each snapshot.banners name and the
//     scene's .degraded; with no scene, why (session.sceneError). The tier is read again every second (an auto tier can
//     step down). A status colour on waiting_owner, blocked and done only (AGENT_STUDIO.md:136-138); every other state
//     is ink. The cleanup sends setRoster(null) and detaches the scene if it is still here (the session attaches it to
//     the next view's stage). No key handler and no canvas of its own: the keys and the polite region are Home's (S1).
import { h, routeHref } from "../../views/common.js";

const AGENTS = ["intake", "planner", "researcher", "data_engineer", "analyst", "reporter", "critic"];
const ICON = { waiting_owner: "bell", blocked: "circle-x", paused: "pause", thinking: "brain", queued: "hourglass",
  done: "circle-check" };
const TONE = { waiting_owner: "warning", blocked: "critical", done: "good" };   // every other state: "idle" (ink)
const STATION = { idle: ["idle", null], busy: ["idle", null], attention: ["warning", "bell"],
  degraded: ["serious", "triangle-alert"], down: ["critical", "circle-x"] };   // CONSOLE_DESIGN.md 3.2: a colour carries an icon
const DRAWN = ["high", "medium"];                                // the tiers that draw a figure in a tile (S3)
const FILL = { position: "absolute", inset: "0" };
const TARGET = { display: "inline-flex", "align-items": "center", "min-width": "44px", "min-height": "44px" };   // section 8
const STALE = ["reconnecting", "offline"];
const POLLING = { ios: "Live updates: checked every 2 s on iOS", quick_tunnel: "Live updates: checked every 2 s (quick tunnel)",
  failures: "Live updates: the stream failed; checked every 2 s" };             // as views/home.js words them

const name = (agent) => agent[0].toUpperCase() + agent.slice(1).replace("_", " ");
const mins = (s) => Math.max(1, Math.round(s / 60));
const hms = (ms) => new Date(ms).toTimeString().slice(0, 8);     // the database's instant, in the client's time zone

function css(el, props) {
  for (const [key, value] of Object.entries(props)) el.style.setProperty(key, value);
  return el;
}

function field(tag, className, f, source, text = null) {
  const el = h(tag, className, text);
  el.dataset.f = f;
  el.title = source;
  return el;
}

function set(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

const drawnIcons = new WeakMap();
// el's content: the kit's icon `icon` (none when null), then `text`; redrawn only when they change
function iconText(el, icon, text = "") {
  const key = `${icon} ${text}`;
  if (drawnIcons.get(el) === key) return;
  drawnIcons.set(el, key);
  const glyph = h("i");
  glyph.dataset.icon = icon;
  el.replaceChildren(...(icon ? [glyph] : []), text);
  if (icon && typeof window.UI?.init === "function") window.UI.init(el);
}

// Home's strips (views/home.js's paintStrips), which this panel covers, and why there is no scene: [name, text]
function named(session) {
  const snap = session.snapshot;
  const { state, reason } = session.state;
  const scene = session.scene;
  const out = [];
  if (snap && STALE.includes(state)) out.push([state, `Live view paused, ${state} · last update ${hms(Date.parse(snap.at))}`]);
  if (state === "polling" && POLLING[reason]) out.push([`live_polling:${reason}`, POLLING[reason]]);
  for (const one of snap?.banners ?? []) out.push([one, `Degraded: ${one}`]);
  if (scene?.degraded) out.push([scene.degraded, `Degraded: ${scene.degraded}`]);
  if (!scene && session.sceneError) out.push([session.sceneError.code, session.sceneError.message]);
  return out;
}

function agentTile(agent, i) {
  const tile = css(h("article", "roster-tile"), { display: "flex", "min-width": "0", border: "1px solid var(--line)" });
  tile.dataset.agent = agent;
  tile.setAttribute("aria-label", name(agent));
  const figure = css(h("div"), { flex: "none", width: "88px", height: "88px" });
  figure.dataset.figure = "";
  figure.setAttribute("aria-hidden", "true");
  const glyph = css(h("span"), { display: "flex", "align-items": "center", "justify-content": "center", gap: "4px",
    width: "100%", height: "100%", background: "var(--panel-2)", color: "var(--ink)" });
  glyph.dataset.glyph = "";
  const dot = css(h("span"), { width: "28px", height: "28px", "border-radius": "50%", background: `var(--c${i + 1})`,
    "box-shadow": "0 0 0 1px var(--ink)" });
  dot.dataset.dot = "";
  const icon = h("span");
  glyph.append(dot, icon);
  figure.append(glyph);
  const link = css(h("a", "", name(agent)), { ...TARGET, "font-weight": "600" });
  link.dataset.f = "name";
  link.setAttribute("href", routeHref(["studio", "agent", agent]));
  const state = field("span", "status status-badge", "state", "AgentPresence.state");
  const doing = css(field("span", "", "doing", "Activity.note, else Activity.title (no note under local_only)"),
    { display: "block", "max-width": "100%", overflow: "hidden", "text-overflow": "ellipsis", "white-space": "nowrap",
      "font-size": "13px" });
  const tag = field("span", "num", "tag", "Activity.run_tag");
  const eta = field("span", "num", "eta", "Activity.eta_p50_s–eta_p80_s");
  const line = css(h("span", "meta"), { display: "flex", gap: "8px" });
  line.append(tag, eta);
  const head = css(h("div"), { display: "flex", "flex-wrap": "wrap", "align-items": "center", "column-gap": "8px",
    "max-width": "100%" });
  head.append(link, state);
  const info = css(h("div"), { flex: "1 1 auto", "min-width": "0", display: "flex", "flex-direction": "column",
    "align-items": "flex-start", gap: "2px", padding: "0 8px 6px", background: "var(--panel)" });
  info.append(head, doing, line);
  tile.append(figure, info);
  return { tile, figure, glyph, icon, state, doing, tag, eta };
}

export function mountRoster(el, { session }) {
  const root = css(h("section", "roster"), FILL);
  root.setAttribute("aria-label", "The Roster: each agent alone");
  const layer = css(h("div", "roster-stage"), FILL);                 // the scene's, under the tiles
  const grid = css(h("div", "roster-grid"), { ...FILL, overflow: "auto", display: "grid", gap: "6px", padding: "12px",
    "align-content": "start", "align-items": "start" });
  const strips = css(h("div", "lab-strips"), { "grid-column": "1 / -1" });
  const tiles = AGENTS.map(agentTile);
  const services = css(h("article", "roster-tile"), { "min-width": "0", border: "1px solid var(--line)", padding: "0 8px 6px",
    background: "var(--panel)" });
  services.dataset.agent = "services";
  const stations = h("ul", "act-list");
  services.append(h("h2", "pane-head", "Services"), stations);
  services.setAttribute("aria-label", "Services");
  grid.append(strips, ...tiles.map((t) => t.tile), services);
  root.append(layer, grid);
  el.replaceChildren(root);

  const wide = matchMedia("(min-width: 980px)");
  let attached = null;                                           // the scene put under the tiles
  let drawn = null;                                              // whether that scene draws the figures
  let sent = null;                                               // the rects last given to it
  let listed = null;                                             // the stations shown
  let warned = null;                                             // the strips shown

  function place() {
    const scene = session.scene;
    if (!scene) return;
    const base = layer.getBoundingClientRect();
    const rects = tiles.map(({ figure }, i) => {
      const r = figure.getBoundingClientRect();
      return { agent: AGENTS[i], rect: { x: Math.round(r.left - base.left), y: Math.round(r.top - base.top),
        width: Math.round(r.width), height: Math.round(r.height) } };
    });
    const key = JSON.stringify(rects);
    if (key === sent) return;
    sent = key;
    scene.setRoster(rects);
  }

  function sync() {
    const scene = session.scene;
    if (scene && attached !== scene) {
      attached = scene;
      sent = null;
      scene.attach(layer);
    }
    const draws = Boolean(scene) && DRAWN.includes(scene.tier);
    if (draws !== drawn) {
      drawn = draws;
      layer.style.setProperty("visibility", draws ? "visible" : "hidden");
      for (const t of tiles) t.glyph.style.setProperty("display", draws ? "none" : "flex");
    }
    const now = named(session);
    if (JSON.stringify(now) !== warned) {
      warned = JSON.stringify(now);
      strips.replaceChildren(...now.map(([one, text]) => {
        const strip = h("p", "strip", text);
        strip.dataset.name = one;
        if (STALE.includes(one)) strip.title = "snapshot.at";
        return strip;
      }));
    }
    place();
  }

  function pad() {                                               // the phone's sheet covers its peek
    grid.style.setProperty("padding-bottom", wide.matches ? "12px" : "calc(var(--peek, 112px) + 12px)");
    grid.style.setProperty("grid-template-columns", grid.clientWidth >= 600 ? "repeat(2, minmax(0, 1fr))" : "minmax(0, 1fr)");
    place();
  }

  function paint() {
    const snap = session.snapshot;
    tiles.forEach((t, i) => {
      const p = snap?.agents.find((one) => one.agent === AGENTS[i]);
      const act = p?.activities[0];
      t.state.hidden = !p;
      if (p) {
        t.state.dataset.s = TONE[p.state] ?? "idle";
        iconText(t.state, ICON[p.state] ?? null, p.state);
      }
      iconText(t.icon, ICON[p?.state] ?? null);
      set(t.doing, act ? act.note ?? act.title : "");
      set(t.tag, act ? act.run_tag : "");
      set(t.eta, act && act.eta_p50_s !== null && act.eta_p80_s !== null
        ? `~${mins(act.eta_p50_s)}–${mins(act.eta_p80_s)} min` : "");
    });
    const now = JSON.stringify(snap?.stations ?? null);
    if (now !== listed) {
      listed = now;
      stations.replaceChildren(...(snap?.stations ?? []).map((s) => {
        const li = h("li", "act-row");
        const badge = field("span", "status status-badge", "state", "StationState.state", s.state);
        badge.dataset.s = STATION[s.state][0];
        iconText(badge, STATION[s.state][1], s.state);
        li.append(field("span", "", "name", "StationState.station", s.station), " ", badge, " ",
          field("span", "meta", "label", "StationState.label", s.label));
        return li;
      }));
    }
    sync();
  }

  const resized = new ResizeObserver(pad);                       // the columns follow the Roster's own width
  resized.observe(grid);
  grid.addEventListener("scroll", place, { passive: true });
  wide.addEventListener("change", pad);
  pad();
  paint();
  const off = session.on(paint);
  const timer = setInterval(sync, 1000);
  return () => {
    off();
    clearInterval(timer);
    resized.disconnect();
    wide.removeEventListener("change", pad);
    const scene = session.scene;
    if (!scene) return;
    scene.setRoster(null);
    if (layer.childElementCount) scene.detach();
  };
}
