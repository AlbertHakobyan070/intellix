// Run (docs/contracts/M7.md section 30.3's 6.3 and 6.5, sections 3.3, 5.1, 5.2 and 6.2; docs/CONSOLE_DESIGN.md sections
// 5.1, 5.3 and 6; S1).
//
// mount(el, {params: {id}, query, signal}) for #/run/:id (?tab=overview, steps, events or studio):
// - GET /api/runs/{id} (RunDetail). A refusal is the router's problem panel: an unknown run is not_found, a 401 the
//   expired panel.
// - On top, a mini section scoped to the run: the page's studio session (studio/ui/session.js) opened on {run_id} with
//   its stage at the building stop. Its own named states (the scene not available; the studio's read refused, with a
//   retry) show there; nothing else of the page waits on it. Nothing covers that stage, so it sends the scene its own
//   occlusion, setOcclusion(0, 0), at the mount and when the scene arrives: the page's one scene keeps the last one, and
//   Home's sheet would squeeze the building into a band at the top (the owner's phone, 2026-11-25). The engine then fits
//   the building to the whole stage. The stage zooms as Home's does (section 30.12's Z2), with no stops: Home's zoom
//   control (app.css's .zoom-ctl, a group "Zoom" with Zoom in, Zoom out and Reset zoom, 44 px, x1.5 about the centre;
//   Reset zoom is 1x), shown while there is a scene; two fingers zoom about their midpoint and never go up a stop; a
//   ctrlKey wheel (a trackpad pinch, Ctrl+wheel) zooms by exp(-deltaY / 500) about the cursor and is prevented, a plain
//   wheel scrolls the page; above 1x one finger pans. No double tap, flick or key handler (the buttons are native). The
//   client's vertical swipes are off while the page is mounted (Bot API 7.7), so a pan is not the swipe that closes the
//   app. A zoom is instant, so reduced motion needs nothing more.
// - The tabs, each a route (routeHref), so each is a deep link:
//   overview: the status (status_label), tier and meter, the check counts, the waiting items (each a link to its gate),
//     RunDetail.banners and .withheld as named strips, Tables, the request. Tables (F7 of the owner's session, 2026-11-26)
//     links each table (a kind artifacts.py's VIEWERS shows as a table) to #/artifact/<ref>: the run's inputs from
//     GET /api/runs/{id}/plan's ir.inputs (by identity, {RunCard.project_id}/sha256/{RunInput.sha256}: under redacted the
//     IR's strings, RunInput.alias included, have flagged words aliased; no read before the first plan), then each bound
//     step output (OutputRef.ref: its sha256 is set or, where RunDetail.withheld names it, under local_only, its step has
//     finished).
//     Under local_only the plan's ir is withheld, so no input is linked and the named state "withheld" says so. Its own
//     states: a skeleton while the plan is read, "No tables yet", the plan read's problem panel with a retry;
//   steps: StepRow in plan order, each a link to #/run/:id/step/:sid ("No plan yet" before the first plan);
//   events: GET /api/runs/{id}/events from seq 0 until a page is shorter than its limit, then the run stream (section
//     5.1) from the last seq; a reset reads again; a withheld summary says "withheld";
//   studio: S4's replay (../studio/ui/replay.js, mountReplay) once the run has ended, "This panel is not available yet"
//     when it cannot be loaded; before the end, "The replay opens when the run ends". With the replay the stage is
//     mounted with live: false, so the session leaves the scene's time to it (session.js).
// - MainButton "Review gate" (the oldest waiting item's gate) while RunDetail.waiting is not empty; else none.
import { ApiError, api } from "../api.js";
import { openStream } from "../stream.js";
import { studioSession } from "../studio/ui/session.js";
import { fmtTime, h, laterPanel, namedState, problemPanel, routeHref, setMainButton, skeleton } from "./common.js";
import { meter, statusBadge } from "./runs.js";

const TABS = [["overview", "Overview"], ["steps", "Steps"], ["events", "Events"], ["studio", "Studio"]];
const ENDED = ["completed", "failed", "cancelled"];
const PAGE = 200;
const TABLES = new Set(["dataset.tabular", "table.parquet"]);   // the kinds artifacts.py's VIEWERS shows as a table
const FINISHED = ["succeeded", "degraded"];                     // a step whose outputs are bound
const ZOOM_STEP = 1.5;
const STEP_TONE = { succeeded: "good", degraded: "serious", failed: "critical", waiting_gate: "warning", running: "good",
  pending: "idle", ready: "idle", skipped: "idle", cancelled: "idle" };

function strip(name, text) {
  const box = h("p", "strip", text);
  box.dataset.name = name;
  return box;
}

function fact(list, term, value, source) {
  const dd = h("dd");
  if (source) dd.title = source;
  dd.append(value);
  list.append(h("dt", "", term), dd);
}

function tableRow(ref, name, facts, source) {
  const row = h("li");
  const link = h("a", "", name);
  link.setAttribute("href", routeHref(["artifact", ...ref.split("/")]));
  const line = h("span", "meta", ` · ${facts}`);
  line.title = source;
  row.append(link, line);
  return row;
}

// Tables (the module's head): the inputs once the plan is read, then the outputs RunDetail already holds.
function tables(list, id, detail, signal) {
  const hashes = detail.withheld.includes("steps[*].outputs[*].sha256");
  const outputs = [];
  for (const step of detail.steps) {
    for (const o of step.outputs) {
      if (TABLES.has(o.kind) && (o.sha256 !== null || (hashes && FINISHED.includes(step.state)))) {
        outputs.push(tableRow(o.ref, o.name, `${step.step_id} · ${o.kind}`, "OutputRef.name, kind; StepRow.step_id"));
      }
    }
  }
  const paint = (inputs, note = null) => {
    const rows = [...inputs, ...outputs];
    const ul = h("ul", "gate-list");
    ul.append(...rows);
    list.replaceChildren(...(note ? [note] : []), rows.length ? ul : h("p", "meta empty", "No tables yet"));
  };
  const read = () => {
    if (detail.current_revision === null) { paint([]); return; }
    skeleton(list, "text");
    api("GET", `/api/runs/${encodeURIComponent(id)}/plan`, { signal }).then((plan) => {
      if (signal.aborted) return;
      if (plan.ir === null) {
        paint([], namedState("withheld", "The run's input files are withheld under the data policy: open them on the PC"));
        return;
      }
      // By identity: under redacted plan_ir_view rewrites flagged words in every IR string, the alias included.
      const project = detail.run.project_id;
      paint(plan.ir.inputs.filter((i) => TABLES.has(i.kind))
        .map((i) => tableRow(`${project}/sha256/${i.sha256}`, i.name, `input · ${i.kind}`, "RunInput.name, kind")));
    }, (e) => {
      if (signal.aborted || e?.status === 401) return;            // left, or the expired panel shows
      problemPanel(list, e, { retry: read });
    });
  };
  read();
}

function overview(box, id, detail, signal) {
  const out = [];
  for (const name of detail.banners) out.push(strip(name, `Degraded: ${name}`));
  if (detail.withheld.length) out.push(strip("withheld", `Withheld under the data policy: ${detail.withheld.join(", ")}`));
  const facts = h("dl", "run-facts");
  const { passed, warned, failed } = detail.checks;
  fact(facts, "Checks", `passed ${passed} · warned ${warned} · failed ${failed}`, "RunDetail.checks");
  fact(facts, "Created", fmtTime(detail.run.created_at), "RunCard.created_at");
  if (detail.published_path) fact(facts, "Published", detail.published_path, "RunDetail.published_path");
  out.push(facts);
  if (detail.waiting.length) {
    out.push(h("h2", "pane-head", "Waiting for you"));
    for (const item of detail.waiting) {
      const link = h("a", "wait-card");
      link.setAttribute("href", routeHref(["run", item.run_id, "gate", item.id]));
      const kind = item.object === "gate" ? `${item.gate_kind} gate` : "Questions";
      const line = h("span", "wait-line num", `◆ ${kind} · opened ${fmtTime(item.opened_at)}`);
      line.title = "WaitingItem.gate_kind, opened_at";
      link.append(line, h("span", "wait-title", item.title));
      out.push(link);
    }
  }
  const section = h("section", "run-tables");
  const list = h("div");
  section.append(h("h2", "pane-head", "Tables"), list);
  out.push(section);
  if (detail.request_text) out.push(h("h2", "pane-head", "Request"), h("p", "", detail.request_text));
  box.replaceChildren(...out);
  tables(list, id, detail, signal);
}

function steps(box, id, detail) {
  if (!detail.steps.length) { box.replaceChildren(h("p", "meta empty", "No plan yet")); return; }
  const list = h("ul", "runlist");
  for (const step of detail.steps) {
    const row = h("li");
    const link = h("a", "run-row");
    link.setAttribute("href", routeHref(["run", id, "step", step.step_id]));
    const state = h("span", "status status-badge run-st", step.state);
    state.dataset.s = STEP_TONE[step.state] ?? "idle";
    state.title = "StepRow.state";
    const facts = [step.step_id, step.agent, `layer ${step.depth}`, step.degradation].filter(Boolean).join(" · ");
    const shown = h("span", "run-m meta num", facts);
    shown.title = "StepRow.step_id, agent, depth, degradation";
    link.append(h("span", "run-t", step.title), shown, state);
    row.append(link);
    list.append(row);
  }
  box.replaceChildren(list);
}

function events(box, id, signal, cleanups) {
  const path = `/api/runs/${encodeURIComponent(id)}`;
  const list = h("ol", "event-list");
  list.setAttribute("role", "log");                              // implicitly polite: the streamed events are announced
  const state = h("p", "meta");
  const seen = new Set();
  let last = 0;
  const add = (one) => {
    if (seen.has(one.seq)) return;
    seen.add(one.seq);
    last = Math.max(last, one.seq);
    const row = h("li");
    const summary = one.withheld.includes("summary") ? "withheld" : one.summary;
    const ts = h("time", "num", fmtTime(one.ts));
    ts.title = "EventView.ts";
    row.append(ts, h("span", "kind", one.kind), h("span", "meta", one.actor), h("span", "", summary));
    list.append(row);
  };
  const read = async () => {
    for (let after = last; ;) {
      const page = await api("GET", `${path}/events?after=${after}&limit=${PAGE}`, { signal });
      page.events.forEach(add);
      if (page.events.length < PAGE) return;
      after = page.events[page.events.length - 1].seq;
    }
  };
  box.replaceChildren(state, list);
  read().then(() => {
    if (signal.aborted) return;
    const stream = openStream({ url: `${path}/stream`, pollUrl: `${path}/events`, lastId: last,
      onEvent(kind, data) {
        if (kind !== "reset") { add(data); return; }
        list.replaceChildren();                                   // a restored database: read the run's events again
        seen.clear();
        last = 0;
        read().catch((e) => { if (!signal.aborted && e?.status !== 401) problemPanel(box, e, { retry: () => events(box, id, signal, cleanups) }); });
      },
      onState(st, reason) { state.textContent = st === "live" ? "" : `Live updates: ${st}${reason ? ` (${reason})` : ""}`; } });
    cleanups.push(stream.close);
  }, (e) => {
    if (signal.aborted || e?.status === 401) return;              // left, or the expired panel shows
    problemPanel(box, e, { retry: () => events(box, id, signal, cleanups) });
  });
}

// Home's zoom on Run's stage (the module's head): -> cleanup
function zoom(stage, host, session) {
  const scale = () => session.scene?.zoom().scale ?? 1;
  function zoomTo(next, x, y) {                                  // about (x, y) in CSS px of the stage, else its centre
    if (!session.scene) return;
    const box = host.getBoundingClientRect();
    session.scene.setZoom(next, x ?? box.width / 2, y ?? box.height / 2);
  }
  const ctl = h("div", "zoom-ctl");
  ctl.setAttribute("role", "group");
  ctl.setAttribute("aria-label", "Zoom");
  for (const [label, icon, go] of [["Zoom in", "plus", () => zoomTo(scale() * ZOOM_STEP)],
    ["Zoom out", "minus", () => zoomTo(scale() / ZOOM_STEP)], ["Reset zoom", "rotate-ccw", () => zoomTo(1)]]) {
    const button = h("button", "zoom-btn");
    button.type = "button";
    button.setAttribute("aria-label", label);
    const mark = h("i");
    mark.dataset.icon = icon;
    button.append(mark);
    button.addEventListener("click", go);
    ctl.append(button);
  }
  const shown = () => { ctl.hidden = !session.scene; };
  shown();
  stage.append(ctl);
  const fingers = new Map();
  let pinch = null;                                              // two fingers' first spread and the scale then
  let many = false;                                              // this gesture had two fingers: no pan until all lift
  const spread = () => { const [a, b] = [...fingers.values()]; return Math.hypot(a.x - b.x, a.y - b.y); };
  const down = (e) => {
    fingers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (fingers.size === 2) { pinch = { spread: Math.max(spread(), 1), scale: scale() }; many = true; }
  };
  const move = (e) => {
    const f = fingers.get(e.pointerId);
    if (!f) return;
    if (!e.buttons) { fingers.delete(e.pointerId); return; }     // released outside the stage: no press is held
    const [x, y] = [f.x, f.y];
    [f.x, f.y] = [e.clientX, e.clientY];
    const box = host.getBoundingClientRect();
    if (pinch !== null && fingers.size === 2) {
      const [a, b] = [...fingers.values()];
      zoomTo(pinch.scale * spread() / pinch.spread, (a.x + b.x) / 2 - box.left, (a.y + b.y) / 2 - box.top);
    } else if (!many && fingers.size === 1 && scale() > 1) session.scene.panBy(f.x - x, f.y - y);
  };
  const lift = (e) => {
    fingers.delete(e.pointerId);
    pinch = null;
    if (fingers.size === 0) many = false;
  };
  const wheel = (e) => {
    if (!session.scene || !e.ctrlKey) return;                     // a plain wheel scrolls the page
    e.preventDefault();
    const box = host.getBoundingClientRect();
    zoomTo(scale() * Math.exp(-e.deltaY / 500), e.clientX - box.left, e.clientY - box.top);
  };
  const on = [[host, "pointerdown", down], [host, "pointermove", move], [host, "pointerup", lift],
    [host, "pointercancel", lift], [stage, "wheel", wheel, { passive: false }]];
  for (const [target, name, fn, options] of on) target.addEventListener(name, fn, options);
  const sdk = window.Telegram?.WebApp;
  const swipes = (allowed) => {
    if (!sdk?.isVersionAtLeast?.("7.7")) return;
    if (allowed) sdk.enableVerticalSwipes(); else sdk.disableVerticalSwipes();
  };
  swipes(false);
  const off = session.on((change) => { if (change.kind === "scene") shown(); });
  return () => {
    off();
    for (const [target, name, fn, options] of on) target.removeEventListener(name, fn, options);
    swipes(true);
    ctl.remove();
  };
}

export async function mount(el, { params, query, signal }) {
  const id = params.id;
  const tab = TABS.some(([name]) => name === query.get("tab")) ? query.get("tab") : "overview";
  const detail = await api("GET", `/api/runs/${encodeURIComponent(id)}`, { signal });
  const { run } = detail;
  const cleanups = [];
  const item = detail.waiting[0];
  if (item) setMainButton({ text: "Review gate", onClick() { location.hash = routeHref(["run", item.run_id, "gate", item.id]); }, signal });

  const page = h("div", "run-page");
  const head = h("div", "run-head");
  head.append(statusBadge(run), Object.assign(h("span", "num", run.tier), { title: "RunCard.tier" }),
    meter(run.usd, run.reserved_usd, run.cap_usd, "RunCard.usd + RunCard.reserved_usd / RunCard.cap_usd"));
  const mini = h("section", "run-mini");
  mini.setAttribute("aria-label", "The run in the studio");
  const stage = h("div", "lab-stage mini");
  const host = h("div", "lab-canvas");
  const state = h("div", "stage-state");
  stage.append(host, state);
  mini.append(stage);
  const nav = h("nav", "run-tabs");
  nav.setAttribute("aria-label", "Run");
  for (const [name, label] of TABS) {
    const link = h("a", "", label);
    link.setAttribute("href", routeHref(["run", id], { tab: name }));
    if (name === tab) link.setAttribute("aria-current", "page");
    nav.append(link);
  }
  const body = h("div", "run-body");
  page.append(h("h1", "run-title", run.title), head, mini, nav, body);
  el.replaceChildren(page);

  // the mini section: the page's session on this run (section 30.3's 6.5)
  const session = studioSession();
  let refused = null;
  const paintMini = () => {
    if (signal.aborted) return;
    if (refused) { problemPanel(state, refused, { retry: openMini }); return; }
    const error = session.sceneError;
    state.replaceChildren(...(error ? [namedState(error.code, error.message)] : []));
  };
  function openMini() {
    refused = null;
    paintMini();
    session.open({ run_id: id, project: null }, { signal }).then(paintMini, (error) => {
      if (signal.aborted || error?.status === 401) return;
      refused = error instanceof ApiError ? error : new ApiError(0, "client", `The studio failed: ${error?.message}`);
      paintMini();
    });
  }
  const replay = tab === "studio" && ENDED.includes(run.status);
  const unoccluded = () => session.scene?.setOcclusion(0, 0);
  cleanups.push(session.mountStage(host, { stop: { kind: "building" }, live: !replay }), session.on((change) => {
    if (change.kind !== "scene") return;
    unoccluded();
    paintMini();
  }), zoom(stage, host, session));
  unoccluded();
  openMini();

  if (tab === "overview") overview(body, id, detail, signal);
  else if (tab === "steps") steps(body, id, detail);
  else if (tab === "events") events(body, id, signal, cleanups);
  else if (!replay) body.replaceChildren(h("p", "meta empty", "The replay opens when the run ends"));
  else {
    laterPanel(body, () => import("../studio/ui/replay.js"), (m) => m.mountReplay(body, { run: id, session, signal }), signal)
      .then((cleanup) => { if (cleanup) { if (signal.aborted) cleanup(); else cleanups.push(cleanup); } });
  }
  return () => { for (const cleanup of cleanups.splice(0)) cleanup(); };
}
