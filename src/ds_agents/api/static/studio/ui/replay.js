// Replay (docs/contracts/M7.md section 30.3's 6.5, section 30.4's setTimeline and setTime with section 30.11, section
// 9.1's StudioTimeline and 9.3's route; AGENT_STUDIO.md section 8's replay; CONSOLE_DESIGN.md sections 5.1, 6 and 8; S4).
// views/run.js mounts it in an ended run's studio tab, the page's stage mounted with live: false (session.js).
//
//   mountReplay(el, {run, session, signal}) -> cleanup
//     GET /api/runs/{run}/studio/timeline; a refusal is its problem panel with a retry (a 401 is the expired panel).
//     Then the session's one scene, once it exists, gets setTimeline(timeline) and setTime(t), t in ms after
//     timeline.start (a number only after setTimeline, section 30.11), and setTime(t) at each change of t; nothing
//     else. The take-back to live is the session's, at the next live mount. The controls: the header "Replay ·
//     <hh:mm:ss>" (start + t in the client's time zone, where the live dot would be; Run never shows that dot); the
//     scrubber over [0, end - start], its last notch the end to the ms; under it one tick per keyframe, a gate (an
//     agent entering waiting_owner on an activity with a gate_id) and a failure (an agent entering blocked) marked by
//     shape and colour; play and pause at 1x, 10x, 60x or 600x (timeline ms per ms), stopping at the end; "Next gate"
//     and "Next failure", to the first such keyframe after t, disabled when there is none, which also focus the scene
//     on the agent that entered it (its agent stop: the levels above are cut, AGENT_STUDIO.md section 17); a pick on the
//     stage selects it (a level: its floor stop, an agent: its agent stop) and "Whole tower" returns to the building.
//     Native controls only: no key handler. The cleanup ends the read and the play.
import { api } from "../../api.js";
import { h, problemPanel, skeleton } from "../../views/common.js";

const SPEEDS = [1, 10, 60, 600];
const TARGET = { "min-width": "44px", "min-height": "44px" };   // CONSOLE_DESIGN.md section 8
// a tick's shape: a bar for a change, a diamond for a gate, a square for a failure; colour is never the only signal
const MARK = { change: { width: "2px", height: "12px", background: "var(--ink-dim)" },
  gate: { width: "8px", height: "8px", background: "var(--status-warning)", border: "1px solid var(--ink)", rotate: "45deg" },
  failure: { width: "9px", height: "9px", background: "var(--status-critical)", border: "1px solid var(--ink)" } };

const hms = (ms) => new Date(ms).toTimeString().slice(0, 8);    // the database's instant, in the client's time zone

function css(el, props) {
  for (const [key, value] of Object.entries(props)) el.style.setProperty(key, value);
  return el;
}

function button(text, className = "", kind = null) {
  const b = css(h("button", className, text), TARGET);
  b.type = "button";
  if (kind) b.dataset.kind = kind;
  return b;
}

// Each keyframe's offset, and whether an agent enters waiting_owner on a gate or enters blocked there
function ticksOf(timeline, t0) {
  const was = new Map();
  return timeline.keyframes.map((kf) => {
    const tick = { ms: Date.parse(kf.at) - t0, gate: false, failure: false, agent: null };
    for (const p of kf.agents) {
      const before = was.get(p.agent);
      was.set(p.agent, p.state);
      if (p.state === before) continue;
      const failure = p.state === "blocked";
      const gate = p.state === "waiting_owner" && p.activities.some((a) => a.gate_id !== null);
      if ((failure || gate) && tick.agent === null) tick.agent = p.agent;
      tick.failure ||= failure;
      tick.gate ||= gate;
    }
    return tick;
  });
}

function start(el, timeline, session) {
  const t0 = Date.parse(timeline.start);
  const span = Math.max(0, Date.parse(timeline.end) - t0);
  const ticks = ticksOf(timeline, t0);
  let t = 0;
  let speed = 1;
  let playing = false;
  let from = 0;                                                  // t and performance.now() when the play (re)started
  let at = 0;
  let raf = 0;
  let scene = null;

  const box = h("section", "replay");
  box.dataset.replay = "";
  box.setAttribute("aria-label", "Replay");
  const head = h("p", "num");
  head.dataset.f = "time";
  head.title = "StudioTimeline.start + the scrubber's time; a tick is a Keyframe.at";
  const range = css(h("input"), { width: "100%", "min-height": "44px", margin: "0" });
  // a range's value keeps to its step grid, so its max is the end rounded up to it; seek() brings that notch back to span
  Object.assign(range, { type: "range", min: "0", max: String(Math.ceil(span / 100) * 100), step: "100" });
  range.setAttribute("aria-label", "Replay time");
  const track = css(h("div"), { position: "relative", height: "14px", margin: "0 8px 8px" });
  track.dataset.ticks = "";
  track.setAttribute("aria-hidden", "true");
  for (const tick of ticks) {
    const kind = tick.failure ? "failure" : tick.gate ? "gate" : "change";
    const mark = css(h("i"), { position: "absolute", top: "1px", left: `${span ? (tick.ms / span) * 100 : 0}%`,
      translate: "-50% 0", "box-sizing": "border-box", ...MARK[kind] });
    Object.assign(mark.dataset, { tick: String(tick.ms), kind });
    track.append(mark);
  }
  const play = button("Play", "btn btn-s", "play");
  const speeds = h("span", "seg seg-s");
  speeds.setAttribute("role", "group");
  speeds.setAttribute("aria-label", "Speed");
  const bySpeed = SPEEDS.map((x) => {
    const b = button(`${x}×`);
    b.dataset.speed = String(x);
    b.addEventListener("click", () => setSpeed(x));
    return b;
  });
  speeds.append(...bySpeed);
  const nextGate = button("Next gate", "btn btn-s", "gate");
  const nextFailure = button("Next failure", "btn btn-s", "failure");
  const tower = button("Whole tower", "btn btn-s", "building");
  const row = h("p", "btn-row");
  row.append(play, speeds, nextGate, nextFailure, tower);
  box.append(head, range, track, row);
  el.replaceChildren(box);

  function seek(ms) {
    t = Math.min(span, Math.max(0, Math.round(ms)));
    range.value = String(t);
    range.setAttribute("aria-valuetext", hms(t0 + t));
    head.textContent = `Replay · ${hms(t0 + t)}`;
    nextGate.disabled = !ticks.some((k) => k.gate && k.ms > t);
    nextFailure.disabled = !ticks.some((k) => k.failure && k.ms > t);
    scene?.setTime(t);
  }

  function frame() {
    seek(from + (performance.now() - at) * speed);
    raf = t < span ? requestAnimationFrame(frame) : 0;
    if (!raf) setPlaying(false);
  }

  function setPlaying(on) {
    playing = on;
    play.textContent = on ? "Pause" : "Play";                   // the label names the action: no aria-pressed (APG)
    cancelAnimationFrame(raf);
    raf = 0;
    if (!on) return;
    if (t >= span) seek(0);
    [from, at] = [t, performance.now()];
    raf = requestAnimationFrame(frame);
  }

  function setSpeed(x) {
    speed = x;
    for (const b of bySpeed) b.setAttribute("aria-pressed", String(b.dataset.speed === String(x)));
    [from, at] = [t, performance.now()];
  }

  function jump(marked) {
    const next = ticks.find((k) => marked(k) && k.ms > t);
    if (!next) return;
    setPlaying(false);
    seek(next.ms);
    if (next.agent) scene?.setStop("agent", next.agent);
  }

  function drive() {
    if (!session.scene || session.scene === scene) return;
    scene = session.scene;
    scene.setTimeline(timeline);
    scene.setTime(t);
  }

  range.addEventListener("input", () => {
    setPlaying(false);
    seek(Number(range.value));
  });
  play.addEventListener("click", () => setPlaying(!playing));
  nextGate.addEventListener("click", () => jump((k) => k.gate));
  nextFailure.addEventListener("click", () => jump((k) => k.failure));
  tower.addEventListener("click", () => scene?.setStop("building"));
  setSpeed(1);
  setPlaying(false);
  seek(0);
  drive();
  const off = session.on((change) => {
    if (change.kind === "scene") drive();
    const { kind, id } = change.kind === "pick" ? change.pick : {};
    if (kind === "level") scene?.setStop("floor", id);
    else if (kind === "agent") scene?.setStop("agent", id);
  });
  return () => {
    off();
    cancelAnimationFrame(raf);
  };
}

export function mountReplay(el, { run, session, signal }) {
  const ended = new AbortController();
  const end = () => ended.abort();
  signal?.addEventListener("abort", end, { once: true });
  let stop = () => {};
  function load() {
    skeleton(el, "text");
    api("GET", `/api/runs/${encodeURIComponent(run)}/studio/timeline`, { signal: ended.signal }).then((timeline) => {
      if (!ended.signal.aborted) stop = start(el, timeline, session);
    }, (error) => {
      if (!ended.signal.aborted && error?.status !== 401) problemPanel(el, error, { retry: load });
    });
  }
  load();
  return () => {
    end();
    signal?.removeEventListener("abort", end);
    stop();
  };
}
