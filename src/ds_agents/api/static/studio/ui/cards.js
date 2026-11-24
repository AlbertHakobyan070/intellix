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
//     Tabs (WAI; the pick is kept for the page load). Status: AgentPresence.state and .since; every activity in order
//     with its run tag (Activity.run_tag: the run's title in
//     single-run scope), title, state, desk, tool, model, attempt, note (shown when set) and ETA band, and its step strip:
//     the dag_board row whose tag is the RunChip.tag of the activity's run_id, never Activity.run_tag (projector.py:1006
//     against :958), one peg per step by its state (section 4.2's pegboard), the activity's step marked, done / all; the
//     flags; the desk chips, each a link to #/artifact/<alias>; Open step (the first activity with a step), Show floor;
//     Recent events: its steps' among each run's last TAIL events, as of their read. Talk, built while shown: Review
//     gate, Answer questions (Home's live HomeView.waiting), per run Cancel run (not ended; the kit's dialog, CancelIn)
//     or Continue run (cancelled, its latest run.cancelled resumable: M7.md section 8.4). Steering needs an ADR first.
// Both are built once and updated in place when what they show changed, on any change of the session: their links are
// never replaced by an update (unless the desk chips or actions change), so a focused link keeps the focus and fires no
// focus event; before the first snapshot they are a skeleton. Every served text goes through textContent, every link through routeHref, every
// number names its served field in a title (section 6), and nothing of section 11 is shown. A status colour only on
// waiting_owner, blocked and done (AGENT_STUDIO.md:136-138), on the badge's shape, icon and edge, its label in --ink
// (app.css's .status-badge); every other state is ink; a station's attention, degraded and down carry a colour and an
// icon (CONSOLE_DESIGN.md section 3.2), busy and idle are ink. The cards deep-link and approve nothing (AGENT_STUDIO.md:31) and
// add no key handler but the tablist's and the dialog's (the keys are Home's, S1). An unknown level or agent throws a
// RangeError; the cleanup stops the repaints and the reads.
import { api, newKey } from "../../api.js";
import { h, problemPanel, routeHref, skeleton, toast } from "../../views/common.js";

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
const ENDED = ["completed", "failed", "cancelled"];
const TAIL = 200;
let shownTab = "status";                                         // the tab picked last, for this page load only
let serial = 0;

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
const chipOf = (snap, run) => snap.runs.find((one) => one.run_id === run);
const runPath = (run, rest = "") => `/api/runs/${encodeURIComponent(run)}${rest}`;

// The run's last TAIL events (section 5.2's page): one read for last_seq, one for the tail.
async function tail(run, signal) {
  const read = (after, limit) => api("GET", runPath(run, `/events?after=${after}&limit=${limit}`), { signal });
  const { last_seq: last } = await read(0, 1);
  return (await read(Math.max(0, last - TAIL), TAIL)).events;
}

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
  const tag = chipOf(snap, act.run_id)?.tag;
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
  const key = (snap) => [presenceOf(snap, agent), snap.runs.map((run) => [run.run_id, run.tag, run.status]),
    stationOf(snap, "dag_board")?.detail, session.home?.waiting];
  const gone = new AbortController();
  let last = null;
  let box, panes, tabs, recent, problem, dialog, reading;
  let tails = new Map();
  let readAt = null;
  let loaded = "";
  let readFault = null;
  let sendFault = null;
  const doing = () => presenceOf(last, agent).activities;
  const runsOf = () => [...new Set(doing().map((act) => act.run_id))];
  const retry = () => { loaded = ""; load(); };

  function pick(tab) {
    shownTab = tab;
    for (const [one, b] of Object.entries(tabs)) {
      b.setAttribute("aria-selected", String(one === tab));
      b.tabIndex = one === tab ? 0 : -1;
      panes[one].hidden = one !== tab;
    }
    if (tab !== "talk") {                                         // Talk's controls exist only while it shows
      panes.talk.replaceChildren();
      delete panes.talk.dataset.spec;
    }
    paintTalk();
    load();
  }

  // Read each of its runs' tail; again when its activities (their note too) or its runs' status changed.
  function load() {
    const want = JSON.stringify([doing().map((a) => [a.run_id, a.step_id, a.state, a.attempt, a.note]),
      runsOf().map((run) => chipOf(last, run)?.status)]);
    if (want === loaded) return;
    loaded = want;
    reading?.abort();
    reading = new AbortController();
    const { signal } = reading;
    const t = new Map();
    Promise.all(runsOf().map(async (run) => t.set(run, await tail(run, signal)))).then(() => {
      [tails, readAt, readFault] = [t, session.now(), null];
    }, (e) => {
      if (signal.aborted || e?.status === 401) throw e;           // left, or the expired panel shows
      readFault = { e, retry };
    }).then(() => { paintRecent(); paintTalk(); }, () => {});
  }

  function paintRecent() {
    if (readFault) { problemPanel(recent, readFault.e, { retry }); return; }
    const mine = new Set(doing().filter((a) => a.step_id !== null).map((a) => `${a.run_id} ${a.step_id}`));
    const rows = [...tails].flatMap(([run, events]) => events.filter((e) => mine.has(`${run} ${e.step_id}`)).map((e) => [run, e]))
      .sort((a, b) => Date.parse(b[1].ts) - Date.parse(a[1].ts)).slice(0, 8);
    const ol = h("ol", "act-list");
    ol.append(...rows.map(([run, e]) => {
      const at = field("time", "num", "ts", hms(e.ts), "EventView.ts");
      at.dateTime = e.ts;
      return row(at, field("span", "num", "tag", chipOf(last, run)?.tag ?? "", "RunChip.tag"),
        field("span", "meta", "kind", e.kind, "EventView.kind"),
        field("span", "", "summary", e.withheld.includes("summary") ? "withheld" : e.summary, "EventView.summary"));
    }));
    const asof = readAt === null || !tails.size ? []
      : [field("p", "meta num", "asof", `as of ${hms(readAt)}`, "the session's clock at the read")];
    recent.replaceChildren(h("h2", "pane-head", "Recent events"), ...asof,
      rows.length ? ol : h("p", "meta empty", "No recent events of its steps"));
  }

  function button(text, kind, go, className = "btn") {
    const b = css(h("button", className, text), TARGET);
    b.type = "button";
    b.dataset.kind = kind;
    if (go) b.addEventListener("click", go);
    return b;
  }

  // Talk is rebuilt only when what it shows changed, so a focused control keeps the focus.
  function paintTalk() {
    if (shownTab !== "talk" || last === null) return;
    const talk = panes.talk;
    const open = new Map();
    for (const a of doing()) {
      if (a.state === "waiting_owner" && a.gate_id !== null) open.set(a.gate_id, ["Review gate", ["run", a.run_id, "gate", a.gate_id], "gate"]);
      for (const item of a.reason === "question" ? session.home?.waiting ?? [] : []) {   // as Home's waitCard matches it
        if (item.object === "questions" && item.run_id === a.run_id) {
          open.set(item.id, ["Answer questions", ["run", a.run_id, "gate", item.id], "questions"]);
        }
      }
    }
    const controls = runsOf().filter((run) => chipOf(last, run)).map((run) => {
      const { tag, status } = chipOf(last, run);
      const resumable = tails.get(run)?.findLast((e) => e.kind === "run.cancelled")?.data.resumable === true;
      return [run, tag, status, !ENDED.includes(status) ? "cancel" : status === "cancelled" && resumable ? "continue" : null];
    });
    const fault = sendFault ?? readFault;
    const spec = JSON.stringify([[...open.values()], controls, fault?.e.message]);
    if (talk.dataset.spec === spec) return;
    talk.dataset.spec = spec;
    const go = h("p", "btn-row");
    go.dataset.part = "open";
    links(go, [...open.values()]);
    const runs = h("ul", "act-list");
    runs.dataset.part = "runs";
    runs.append(...controls.map(([run, tag, status, can]) => {
      const facts = field("span", "num", "run", `Run ${tag} · ${status}`, "RunChip.tag · RunChip.status");
      if (can === "cancel") return row(facts, button(`Cancel run ${tag}`, can, () => confirmCancel(run, tag)));
      return can ? row(facts, button(`Continue run ${tag}`, can, () => send("continue", run))) : row(facts);
    }));
    const said = !controls.length && !runsOf().length ? "No run in scope: nothing to review, answer, cancel or continue."
      : open.size ? null : "Nothing of this agent waits for you.";
    if (fault) problemPanel(problem, fault.e, { retry: fault.retry }); else problem.replaceChildren();
    talk.replaceChildren(...(open.size ? [go] : []), ...(said ? [h("p", "meta empty", said)] : []),
      ...(controls.length ? [runs] : []), problem,
      h("p", "meta", "Asking, steering or pausing an agent mid-run is planned; it is not built yet."));
  }

  async function send(kind, run, body, key = newKey()) {
    sendFault = null;
    try {
      await api("POST", runPath(run, `/${kind}`), { body, key, signal: gone.signal });
      toast(kind === "cancel" ? "Cancel sent" : "Continue sent");
    } catch (e) {
      if (gone.signal.aborted || e?.status === 401) return;
      sendFault = { e, retry: () => send(kind, run, body, key) };   // a retry is the same action: its key (section 3.1)
    }
    paintTalk();
  }

  // The kit's dialog (never window.confirm); its keys stay in it (Escape closes it, a digit is no floor).
  function confirmCancel(run, tag) {
    dialog?.remove();
    const d = (dialog = h("dialog", "dlg danger"));
    const form = h("form");
    form.method = "dialog";
    const top = h("div", "dlg-h");
    const title = h("h2", "", `Cancel run ${tag}?`);
    title.id = `cancel-${++serial}`;
    d.setAttribute("aria-labelledby", title.id);
    top.append(title);
    const how = h("fieldset");
    how.title = "CancelIn.mode";
    how.append(h("legend", "", "How to stop"));
    for (const [mode, text] of [["drain", "drain: its running steps finish"], ["now", "now: its running steps stop too"]]) {
      const input = h("input");
      Object.assign(input, { type: "radio", name: "mode", value: mode, checked: mode === "drain" });
      const label = css(h("label"), { ...TARGET, display: "flex", gap: "8px" });
      label.append(input, text);
      how.append(label);
    }
    const body = h("div", "dlg-b");
    body.append(h("p", "", "The run ends cancelled and keeps its open gates; Continue can resume it."), how);
    const foot = h("div", "dlg-f");
    foot.append(button("Keep running", "keep", null), button(`Cancel run ${tag}`, "confirm", null, "btn btn-a"));
    for (const [b, value] of [[foot.firstChild, "keep"], [foot.lastChild, "cancel"]]) Object.assign(b, { type: "submit", value });
    form.append(top, body, foot);
    d.append(form);
    d.addEventListener("keydown", (e) => e.stopPropagation());
    d.addEventListener("close", () => {
      const mode = form.elements.mode.value;
      d.remove();
      if (d.returnValue === "cancel") send("cancel", run, { mode });
    });
    box.append(d);
    window.UI?.init?.(d);                                         // a click on the backdrop closes it
    d.showModal();
  }

  const off = follow(el, session, key, () => {
    box = h("section", "studio-card");
    Object.assign(box.dataset, { card: "agent", agent });
    box.setAttribute("aria-label", name(agent));
    const bar = h("div", "tablist");
    bar.setAttribute("role", "tablist");
    bar.setAttribute("aria-label", name(agent));
    tabs = {};
    panes = {};
    for (const [tab, text] of [["status", "Status"], ["talk", "Talk"]]) {
      const b = (tabs[tab] = button(text, tab, () => pick(tab), ""));
      b.id = `agent-${tab}-${++serial}`;
      b.dataset.tab = tab;
      b.setAttribute("role", "tab");
      const pane = (panes[tab] = h("div"));
      Object.assign(pane, { id: `${b.id}-pane`, tabIndex: 0 });
      pane.dataset.pane = tab;
      pane.setAttribute("role", "tabpanel");
      pane.setAttribute("aria-labelledby", b.id);
      b.setAttribute("aria-controls", pane.id);
      bar.append(b);
    }
    bar.addEventListener("keydown", (e) => {                     // one tab stop; the arrows, Home and End move it
      const keys = Object.keys(tabs);
      const i = keys.indexOf(e.target.dataset.tab);
      const to = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: keys.length - 1 }[e.key];
      if (i < 0 || to === undefined) return;
      e.preventDefault();                                         // Home's keys see it handled
      const tab = keys[(to + keys.length) % keys.length];
      pick(tab);
      tabs[tab].focus();
    });
    recent = h("div");
    recent.dataset.part = "events";
    problem = h("div");
    problem.dataset.part = "problem";
    const head = h("p");
    head.dataset.part = "head";
    const acts = h("ol", "act-list");
    acts.dataset.part = "activities";
    const flags = list("flags");
    const desk = h("p", "btn-row");
    desk.dataset.part = "desk";
    const actions = h("p", "btn-row");
    actions.dataset.part = "actions";
    panes.status.append(head, acts, actions, recent);
    box.append(bar, panes.status, panes.talk);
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
      links(actions, [...(step ? [["Open step", ["run", step.run_id, "step", step.step_id], "step", "btn"]] : []),
        ["Show floor", ["studio", "floor", HOME[agent]], "floor", "btn"]]);
      const first = last === null;
      last = snap;
      if (first) pick(shownTab); else { paintTalk(); load(); }
    } };
  });
  return () => { off(); gone.abort(); reading?.abort(); dialog?.remove(); };
}
