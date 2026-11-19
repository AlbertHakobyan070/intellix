// The floor and agent cards (docs/contracts/M7.md section 30.3's 6.5, section 30.5's S4 and section 30.11; docs/
// CONSOLE_DESIGN.md sections 2, 3.2, 3.4, 4.7, 5.1, 6 and 11; AGENT_STUDIO.md sections 4 and 8; S4). views/home.js mounts
// them in the sheet (the CONTEXT panel at 980 px or more) at the floor and agent stops.
//
//   mountFloorCard(el, {level, session, signal}) -> cleanup
//     The level's agents (section 2's home desks), each with its name (a link to its agent stop), the state's icon
//     (section 3.4) and AgentPresence.state, and the run tag and the note, else the title (None under local_only), of
//     activities[0], the activity its state comes from; then the level's stations (the ledger is the spine, on no level),
//     each with its id, StationState.state and .label.
//   mountAgentCard(el, {agent, session, signal}) -> cleanup
//     AgentPresence.state and .since; every activity in order with its run tag (Activity.run_tag: the run's title in
//     single-run scope), title, state, desk, tool, model, attempt, note (shown when set) and ETA band, and its step strip:
//     the dag_board row whose tag is the RunChip.tag of the activity's run_id, never Activity.run_tag (projector.py:1006
//     against :958), one peg per step by its state (section 4.2's pegboard), the activity's step marked, done / all; the
//     flags; the desk chips, each a link to #/artifact/<alias>; then Open step (the first activity with a step), Open gate
//     (an activity in waiting_owner with a gate_id) and Show floor (its home level).
// Both are built once and updated in place when what they show changed, on any change of the session: their links are
// never replaced by an update (unless the desk chips or actions change), so a focused link keeps the focus and fires no
// focus event; before the first snapshot they are a skeleton. Every served text goes through textContent, every link through routeHref, every
// number names its served field in a title (section 6), and nothing of section 11 is shown. A status colour only on
// waiting_owner, blocked and done (AGENT_STUDIO.md:136-138), on the badge's shape, icon and edge, its label in --ink
// (app.css's .status-badge); every other state is ink; a station's attention, degraded and down carry a colour and an
// icon (CONSOLE_DESIGN.md section 3.2), busy and idle are ink. The cards deep-link and approve nothing (AGENT_STUDIO.md:31) and
// add no key handler (the keys are Home's, S1). An unknown level or agent throws a RangeError; the cleanup stops the
// repaints.
import { h, routeHref, skeleton } from "../../views/common.js";

// [home agents, stations] per level (CONSOLE_DESIGN.md section 2)
const FLOORS = { lobby: [["intake"], ["door", "owner"]], drafting: [["planner"], ["dag_board"]],
  stacks: [["researcher"], ["vault", "window"]], bench: [["data_engineer", "analyst"], ["kernels"]],
  press: [["reporter"], ["outbox"]], review: [["critic"], ["clock"]] };
const HOME = Object.fromEntries(Object.entries(FLOORS).flatMap(([level, [agents]]) => agents.map((a) => [a, level])));
const ICON = { waiting_owner: "bell", blocked: "circle-x", paused: "pause", thinking: "brain", queued: "hourglass",
  done: "circle-check" };                                        // section 3.4's state icons
// AGENT_STUDIO.md:136-138: a status colour on these three states only; every other state is ink (the kit's "idle")
const TONE = { waiting_owner: "warning", blocked: "critical", done: "good" };
const STATION = { idle: ["idle", null], busy: ["idle", null], attention: ["warning", "bell"],
  degraded: ["serious", "triangle-alert"], down: ["critical", "circle-x"] };   // CONSOLE_DESIGN.md 3.2: a colour carries an icon
// a flag's [tone, icon] (AGENT_STUDIO.md section 4's flags; section 3.4: retrying and degraded)
const FLAG = { degraded: ["serious", "triangle-alert"], provider_degraded: ["serious", "triangle-alert"],
  retrying: ["idle", "rotate-ccw"], check_failed: ["critical", "triangle-alert"], check_warned: ["warning", "triangle-alert"],
  injection_suspect: ["critical", "triangle-alert"] };
const TARGET = { display: "inline-flex", "align-items": "center", "min-width": "44px", "min-height": "44px" };   // section 8
const PEG = { display: "inline-block", width: "8px", height: "8px", margin: "0 1px", border: "1px solid var(--ink-dim)",
  background: "transparent", "vertical-align": "middle" };
const PEG_STATE = { done: { background: "var(--ink-dim)" }, running: { "border-color": "var(--accent)" },
  failed: { background: "repeating-linear-gradient(135deg, var(--ink-dim) 0 2px, transparent 2px 4px)" },
  skipped: { "border-style": "dashed" } };
const CURRENT = { outline: "2px solid var(--accent)", "outline-offset": "1px" };

const name = (agent) => agent[0].toUpperCase() + agent.slice(1).replace("_", " ");
const hms = (iso) => new Date(iso).toTimeString().slice(0, 8);  // the database's instant, in the client's time zone
const mins = (s) => Math.max(1, Math.round(s / 60));

function css(el, props) {
  for (const [key, value] of Object.entries(props)) el.style.setProperty(key, value);
  return el;
}

// An element showing a served value: data-f names it for the tests, the title names its field (section 6).
function field(tag, className, f, text, source) {
  const el = h(tag, className, text);
  el.dataset.f = f;
  if (source) el.title = source;
  return el;
}

// (Re)draw a badge in place: its tone, then its icon and text when the text changed.
function shape(b, text, tone, icon) {
  b.dataset.s = tone;
  if (b.textContent === text) return b;
  const glyph = h("i");
  glyph.dataset.icon = icon;
  b.replaceChildren(...(icon ? [glyph] : []), text);             // .status is inline-flex with a gap: no space needed
  if (icon && typeof window.UI?.init === "function") window.UI.init(b);   // the kit's Lucide icon, aria-hidden
  return b;
}

const badge = (text, tone, icon, f, source) => shape(field("span", "status status-badge", f, null, source), text, tone, icon);
const stateBadge = (state, source) => badge(state, TONE[state] ?? "idle", ICON[state], "state", source);
const stateShape = (b, state) => shape(b, state, TONE[state] ?? "idle", ICON[state]);

// Make `container`'s links match specs ([text, href, kind, className, title]), rebuilding them only when the list of
// [text, href] changed, so a link that has the focus is never replaced by a repaint.
function links(container, specs) {
  const now = JSON.stringify(specs);
  if (container.dataset.links === now) return;
  container.dataset.links = now;
  container.replaceChildren(...specs.map(([text, parts, kind, className, title]) => {
    const a = link(text, parts, kind, className);
    if (title) a.title = title;
    return a;
  }));
}

function put(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

function link(text, parts, kind, className = "btn") {
  const a = css(h("a", className, text), TARGET);
  a.setAttribute("href", routeHref(parts));
  if (kind) a.dataset.kind = kind;
  return a;
}

function list(part) {
  const ul = h("ul", "act-list");
  ul.dataset.part = part;
  return ul;
}

function row(...parts) {
  const li = h("li", "act-row");
  parts.forEach((part, i) => li.append(...(i ? [" ", part] : [part])));
  return li;
}

// Build the card once (make() -> {root, update}) and update(snapshot) it in place whenever key(snapshot) changes; the
// session's listener is the cleanup. The links are never replaced by an update, so a focused link keeps the focus and
// fires no focus event (section 8, the keyboard).
function follow(el, session, key, make) {
  let shown = null;
  let card = null;
  function paint() {
    const snap = session.snapshot;
    if (snap === null) {
      if (shown === null) skeleton(el, "text");
      return;
    }
    const now = JSON.stringify(key(snap));
    if (now === shown) return;
    shown = now;
    if (card === null) {
      card = make();
      el.replaceChildren(card.root);
    }
    card.update(snap);
  }
  paint();
  return session.on(paint);
}

const presenceOf = (snap, agent) => snap.agents.find((p) => p.agent === agent);
const stationOf = (snap, id) => snap.stations.find((s) => s.station === id);

export function mountFloorCard(el, { level, session }) {
  if (typeof level !== "string" || !Object.hasOwn(FLOORS, level)) throw new RangeError(`The studio has no level ${level}`);
  const [agents, stations] = FLOORS[level];
  const key = (snap) => [agents.map((a) => presenceOf(snap, a)), stations.map((s) => stationOf(snap, s))];
  return follow(el, session, key, () => {
    const box = h("section", "studio-card");
    Object.assign(box.dataset, { card: "floor", level });
    box.setAttribute("aria-label", `${level.toUpperCase()}: its agents and stations`);
    const who = list("agents");
    const where = list("stations");
    const cells = new Map();                                     // the level's rows, built once: id -> its cells
    for (const agent of agents) {
      const go = link(name(agent), ["studio", "agent", agent], null, "");
      go.dataset.f = "name";
      const c = { state: field("span", "status status-badge", "state", null, "AgentPresence.state"),
        tag: field("span", "num", "tag", "", "Activity.run_tag"),
        doing: field("span", "", "doing", "", "Activity.note, else Activity.title") };
      cells.set(agent, c);
      who.append(row(go, c.state, c.tag, c.doing));
    }
    for (const id of stations) {
      const c = { state: field("span", "status status-badge", "state", null, "StationState.state"),
        label: field("span", "", "label", "", "StationState.label") };
      cells.set(id, c);
      where.append(row(field("span", "", "name", id), c.state, c.label));
    }
    box.append(who, where);
    return { root: box, update(snap) {
      for (const agent of agents) {
        const p = presenceOf(snap, agent);
        const act = p.activities[0];
        const c = cells.get(agent);
        stateShape(c.state, p.state);
        put(c.tag, act ? act.run_tag : "");
        put(c.doing, act ? act.note ?? act.title : "");
      }
      for (const id of stations) {
        const s = stationOf(snap, id);
        const c = cells.get(id);
        shape(c.state, s.state, ...STATION[s.state]);
        put(c.label, s.label);
      }
    } };
  });
}

// The activity's run on the board (CONSOLE_DESIGN.md section 6): the row whose tag is its run's RunChip.tag.
function strip(snap, act) {
  if (act.step_id === null) return null;
  const tag = snap.runs.find((run) => run.run_id === act.run_id)?.tag;
  const board = stationOf(snap, "dag_board")?.detail.runs ?? [];
  const runRow = tag === undefined ? undefined : board.find((one) => one.tag === tag);
  if (runRow === undefined) return null;
  const box = field("p", "meta", "strip", null,
    "the dag_board row of RunChip.tag: detail.runs[].steps[].state, the activity's step_id marked; done / all");
  const pegs = h("span");
  pegs.setAttribute("aria-hidden", "true");
  for (const step of runRow.steps) {
    const peg = css(css(h("i"), PEG), PEG_STATE[step.state] ?? {});
    Object.assign(peg.dataset, { step: step.id, state: step.state });
    if (step.id === act.step_id) {
      peg.dataset.current = "";
      css(peg, CURRENT);
    }
    pegs.append(peg);
  }
  const done = runRow.steps.filter((step) => step.state === "done").length;
  box.append(field("span", "num", "board", runRow.tag), " ", field("span", "num", "step", act.step_id), " ", pegs, " ",
    field("span", "num", "done", `${done}/${runRow.steps.length}`));
  return box;
}

function activity(snap, act) {
  const li = h("li", "act-row");
  const head = h("p");
  head.append(field("span", "num", "tag", act.run_tag, "Activity.run_tag"), " ", field("b", "", "title", act.title, "Activity.title"),
    " ", stateBadge(act.state, "Activity.state"));
  const facts = h("p", "meta");
  const shown = [["desk", act.desk], ["tool", act.tool], ["model", act.model], ["attempt", `try ${act.attempt}`]]
    .filter(([, value]) => value !== null);
  shown.forEach(([f, value], i) => facts.append(...(i ? [" · "] : []), field("span", "", f, value, `Activity.${f}`)));
  li.append(head, facts);
  if (act.note !== null) li.append(field("p", "", "note", act.note, "Activity.note"));
  if (act.eta_p50_s !== null && act.eta_p80_s !== null) {
    li.append(field("p", "meta num", "eta", `~${mins(act.eta_p50_s)}–${mins(act.eta_p80_s)} min`,
      "Activity.eta_p50_s–eta_p80_s"));
  }
  const steps = strip(snap, act);
  if (steps) li.append(steps);
  return li;
}

export function mountAgentCard(el, { agent, session }) {
  if (typeof agent !== "string" || !Object.hasOwn(HOME, agent)) throw new RangeError(`The studio has no agent ${agent}`);
  const key = (snap) => [presenceOf(snap, agent), snap.runs.map((run) => [run.run_id, run.tag]),
    stationOf(snap, "dag_board")?.detail];
  return follow(el, session, key, () => {
    const box = h("section", "studio-card");
    Object.assign(box.dataset, { card: "agent", agent });
    box.setAttribute("aria-label", name(agent));
    const head = h("p");
    head.dataset.part = "head";
    const acts = h("ol", "act-list");
    acts.dataset.part = "activities";
    const flags = list("flags");
    const desk = h("p", "btn-row");
    desk.dataset.part = "desk";
    const actions = h("p", "btn-row");
    actions.dataset.part = "actions";
    box.append(head, acts, actions);
    // the optional parts go in and out of the card around the links, which stay where they are
    const toggle = (part, on, put) => {
      if (!on) part.remove();
      else if (!part.isConnected) put(part);
    };
    return { root: box, update(snap) {
      const p = presenceOf(snap, agent);
      head.replaceChildren(stateBadge(p.state, "AgentPresence.state"));
      if (Date.parse(p.since) > 0) {                             // never active in scope: since is 1970 (projector.py:102)
        const since = field("time", "num", "since", `since ${hms(p.since)}`, "AgentPresence.since");
        since.dateTime = p.since;
        head.append(" ", since);
      }
      acts.replaceChildren(...p.activities.map((act) => activity(snap, act)));
      flags.replaceChildren(...p.flags.map((flag) => {
        const [tone, icon] = FLAG[flag.kind];
        return row(badge(`${flag.kind} · ${flag.label}`, tone, icon, "flag", "Flag.kind · Flag.label"));
      }));
      toggle(flags, p.flags.length > 0, (part) => acts.after(part));
      links(desk, p.desk.map((chip) => [`${chip.alias.split("/").pop()} · ${chip.kind}`, ["artifact", chip.alias], null, "chip",
        `ArtifactChip.alias and .kind (run ${chip.run_tag})`]));
      toggle(desk, p.desk.length > 0, (part) => actions.before(part));
      const step = p.activities.find((act) => act.step_id !== null);
      const gate = p.activities.find((act) => act.state === "waiting_owner" && act.gate_id !== null);
      links(actions, [...(step ? [["Open step", ["run", step.run_id, "step", step.step_id], "step", "btn"]] : []),
        ...(gate ? [["Open gate", ["run", gate.run_id, "gate", gate.gate_id], "gate", "btn"]] : []),
        ["Show floor", ["studio", "floor", HOME[agent]], "floor", "btn"]]);
    } };
  });
}
