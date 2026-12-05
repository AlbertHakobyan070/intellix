// studio/scene/scene.js: the studio scene (docs/contracts/M7.md section 30.4's Scene, which holds the full contract;
// docs/CONSOLE_DESIGN.md sections 3 to 8; docs/AGENT_STUDIO.md sections 8 and 10; the art brief of 2026-11-19). In brief:
// - createScene(stage, {quality, reducedMotion, signal, onPick, onEvent}) paints flat.js's 2D section at once, imports
//   three's bundle and the engine and resolves the Scene; the canvas cross-fades in at its first frame after the first
//   snapshot (info().firstFrameMs). Without WebGL2, the bundle or the engine it is the 2D tier, the code in .degraded and
//   on a strip (studio_webgl_unavailable, studio_engine_unavailable, studio_engine_error, studio_context_lost). It rejects
//   only for an abort that comes first. One Scene per page, one WebGL2 context per page (dispose() keeps it).
// - Tiers: "auto" starts low under reduced motion, medium at 4 or fewer cores or GB, else high, and steps down once when
//   the p90 of the first second's frame work (20 frames or more, the first left out) is above 24 ms.
// - setStop glides the drawn camera and the labels over 550 ms (a 140 ms dip instead under reduced motion and at low).
// - The frame is the engine's, a pure function of the records, view, stop, orbit, motion and t; time comes only from
//   setTime (null: the live clock, re-anchored at each frame's at_ms, never back). Frames run on a change and while the
//   engine animates or a bot's walk, gesture, sit-down or crossfade runs (30 fps for loops, the bots and at low), never
//   hidden, inactive, stale (frozen, saturate(.4)) or detached. The agents are bots.js's skinned bots at the medium and
//   high tiers, on the stage and in the roster's tiles alike; if the asset does not load the procedural figures are drawn
//   and .degraded is studio_bots_unavailable (a banner, the 3D tier kept).
// - Words are textContent; a style is written only when it changes. Each agent, station and mark is a 44 px button
//   (onPick); a tap elsewhere picks the nearest anchor within 28 px; a horizontal drag at the floor and agent stops orbits.
// - Zoom: V(p) = s p + o, s in [1, 4], o inside the stage; setZoom keeps (cx, cy), panBy moves o above 1x, setStop resets
//   it; anchors, labels and targets follow V; an anchor outside the stage less its insets is hidden. levelAt(x, y) names
//   the level drawn at a stage point (Home's zoom into a floor), a function of the drawn view alone.
// - What is labelled is detail(stop, scale)'s, the owner's tiers of 2026-11-20, in 3D and 2D alike: the building's
//   overview (under 1.5x) the marks' badges and the agents waiting for the owner or blocked (pip, badge, callout), the
//   others' buttons kept with no visible part; from 1.5x the marks named and counted, every agent in view named, the run
//   strings and the datum; station icons from 2.5x. The floor and agent stops as below, notes in callouts from 2x at the
//   floor (always at the agent stop).
// - Labels in priority order: level marks, agents' tags, run strings, station chips with room by their place, callouts,
//   the other chips. None covers an earlier one or a shown agent's figure (its own tag excepted): it slides along its
//   row, a callout or a named tag tries the rows near it, a station chip the row above under its level's ceiling; else
//   it hides (a chip keeps its button, a tag its pip). Level chip: ▽, badge, name (980 px wide, or the focused level),
//   count, bell and circle-x badges. Agent tag: pip and state icon with its bubble (section 17; edged by state),
//   named in 2D and on the focused level at the floor and agent stops. Callouts (3 under 980 px, else 6: waiting_owner,
//   blocked, focused, working by since; at a 3D floor or agent stop its level's agents only) sit over their pip, the
//   leader as tail. Station chips carry section 4.2's words; "+n" marks overflow; "±0.00" the datum. Under 400 px tall: marks and pips only.
// - The floor and agent stops cut the levels above (gl.js's clip). A move between two cuts opens: over the lower cut the
//   levels rise and dissolve as it goes down (and come back as it goes up), the cut alone at the end; a cut under reduced
//   motion, and at low (no glide there, so no opening: the low tier's named degradation, in info().tier). A label or tap
//   above the cut is off, and another level's agent below it keeps its button with no visible part.
// - Colours are the theme's tokens (gl.js's TOKENS and FALLBACK), read again on each data-theme change, with --scene-night.
// - AGENT_STUDIO.md section 17: the hover's lift (pointer, level mark, its focus and arrows, hoverLevel(); labels, taps
//   and levelAt follow it; a tap on the building picks its level), the bots posed at now() from state and since.

import { AGENT, ANCHOR, ARENA, EVENT, FAMILY, LEVEL, OUT, STATION, TIER } from "../engine/abi.js";
import { BUILDING as B, DESKS, LEVEL_H, STATIONS } from "../engine/layout.js";
import { Encoder, timeMs } from "../engine/encode.js";
import { createFlat, fromCamera, frontFit } from "./flat.js";
import { createGl, FALLBACK, TOKENS } from "./gl.js";
import { levelUnder, liftGap, liftTargets, spring } from "./lift.js";

const QUALITY = ["auto", ...TIER];
const STOPS = ["building", "floor", "agent"];
const WEBGL = "studio_webgl_unavailable";
const LOST = "studio_context_lost";
const ERROR = "studio_engine_error";
const WIDE = 980;  // CONSOLE_DESIGN.md section 5: the phone layout below
const COMPACT = 400;  // a stage less tall: only level marks and pips
const NO_CUT = B.roof_y + 2;  // a cut above everything: none
const HIT_PX = 28;
const DRAG_PX = 8;
const ZOOM_MAX = 4;
const GAP_PX = 2;  // between two labels a moved one is put clear of
const OVERLAP_PX = 1;  // an intersection above this is a collision
const STEP_P90_MS = 24;
const MIN_SAMPLE = 20;  // frames before the step-down's p90 is read
const ORBIT_MRAD = 436;  // 25 degrees; the engine clamps it as well
const MRAD_PER_PX = 3;
const FADE_MS = 300;
const MOVE_MS = 550;  // --t-slow: a move between stops (section 4.4)
const DIP_MS = 140;  // --t-fast: the opacity dip that marks a cut
const [MATRICES, ANCHORS, CAMERA, LIGHTS, EVENTS] = [1, 2, 4, 8, 16];
const ALL = MATRICES | ANCHORS | CAMERA | LIGHTS;
const LOOPING = 1 << 30;
const NAME = AGENT.map((a) => a[0].toUpperCase() + a.slice(1).replace("_", " "));
const MARK = ["±0", "+1", "+2", "+3", "+4", "R"];
const ICON = { door: "mail", dag_board: "workflow", vault: "layers", window: "telescope", kernels: "cpu", ledger: "gauge",
  clock: "timer", outbox: "share-2", owner: "user" };
const ALERT = "triangle-alert";  // a degraded station's badge (section 4.2)
// section 3.4's state icons, and the flags' when the state has none
const STATE_ICON = { waiting_owner: "bell", blocked: "circle-x", paused: "pause", thinking: "brain", queued: "hourglass",
  done: "circle-check" };
const FLAG_ICON = { retrying: "rotate-ccw", degraded: ALERT, provider_degraded: ALERT };
const WORD = { waiting_owner: "needs you", handing_off: "handing off" };
const DATUM = [B.dims.x + 2 * B.dims.step + 0.4, 0, B.depth];  // the datum line's right end (section 3.1)
const ALERT_STATES = ["waiting_owner", "blocked"];  // the attention the building's overview still shows
const [NEAR, ICONS, NOTES] = [1.5, 2.5, 2];  // the zoom scales where the building names, shows station icons; notes
const LIFT = 3;  // u: how far the first level over a floor stop rises as it opens (each next one half a level more)
const SPRING = 16;  // rad/s
const BUBBLE = { waiting_owner: "Needs you", blocked: "Stuck", done: "Done", thinking: "…" };

/** What the scene labels at a stop ("building" | "floor" | "agent") and zoom scale, and nothing else: the same view gets
 *  the same labels whatever gesture led there (the owner, 2026-11-20). marks: "short" (the badge alone), "auto" (named
 *  when 980 px wide or the focused level) or "named"; count: the marks' present count; tags: "alert" (a pip and badge
 *  only for waiting_owner and blocked), "name" (every agent in view named) or "focus" (the focused level's, with their
 *  state word); stations: "none", "icon" or "words"; callouts: "alert" or "all" (section 4.7's order); notes: a
 *  callout's note (else its title); runs and datum: the roof's run strings and the "±0.00". */
export function detail(stop, scale) {
  if (stop === "building") {
    const near = scale >= NEAR;
    return { marks: near ? "named" : "short", count: near, tags: near ? "name" : "alert", stations: scale >= ICONS ? "icon"
      : "none", callouts: "alert", notes: false, runs: near, datum: near };
  }
  return { marks: "auto", count: true, tags: "focus", stations: "words", callouts: "all", notes: stop === "agent"
    || scale >= NOTES, runs: true, datum: true };
}

const page = { canvas: null, renderer: null, lost: false, engine: null, live: null };

const ABS = { position: "absolute", left: "0", top: "0" };
const BUTTON = { ...ABS, display: "flex", "align-items": "center", gap: "4px", "min-width": "44px", "min-height": "44px",
  padding: "0", margin: "0", border: "0", background: "transparent", color: "var(--ink)", cursor: "pointer",
  "pointer-events": "auto", "white-space": "nowrap", font: "inherit", "touch-action": "manipulation" };
const CHIP = { background: "var(--panel)", color: "var(--ink)", border: "1px solid var(--line)", "border-radius": "4px",
  padding: "1px 6px", "font-size": "13px", "line-height": "18px", "box-shadow": "var(--shadow)" };
const ROW = { display: "inline-flex", "align-items": "center", gap: "4px" };
const PIP = 10;  // an agent's pip, px
const TAG_PAD = 12;  // an agent button's left padding (its 44 px target)
const fallback = (t) => (FALLBACK[t] ? `var(${t}, ${fallback(FALLBACK[t])})` : `var(${t})`);
// the site's ground and its vignette, as the canvas's CSS background (none behind the roster's tiles): no fill to draw
const GROUND = `radial-gradient(ellipse 75% 85% at 50% 45%, ${fallback("--site-ground")} 50%, ${fallback("--site-edge")} 100%)`;
const MONO = { "font-family": "var(--mono)", "font-variant-numeric": "tabular-nums" };

function css(el, props) {
  for (const [key, value] of Object.entries(props)) el.style.setProperty(key, value);
  return el;
}

const DISPLAY = new WeakMap();  // the display each element was made with, which show() restores

function make(tag, props = {}, text = null) {
  const el = css(document.createElement(tag), props);
  DISPLAY.set(el, props.display ?? "");
  if (text !== null) el.textContent = text;
  return el;
}

const STYLE = new WeakMap();
const MARKED = new WeakMap();  // each level mark's and agent tag's parts as last written (no attribute: axe's selectors)
/** A style write only when the value changes: a steady frame touches no style. */
function restyle(el, prop, value) {
  let s = STYLE.get(el);
  if (!s) STYLE.set(el, (s = {}));
  if (s[prop] === value) return;
  s[prop] = value;
  el.style.setProperty(prop, value);
}

function show(el, on) {
  restyle(el, "display", on ? DISPLAY.get(el) ?? "" : "none");
}

const why = (err) => `${err && err.name}: ${err && err.message}`.slice(0, 200);
const cut = (text, n) => (text.length > n ? text.slice(0, n - 1) + "…" : text);
const mins = (s) => Math.max(1, Math.round(s / 60));
const band = (p50, p80) => {  // "~6–9 min", or "~1 min" when both round alike
  if (p50 == null || p80 == null) return "";
  const [a, b] = [mins(p50), mins(p80)];
  return a === b ? `~${a} min` : `~${a}–${b} min`;
};
const ease = (k) => (k < 0.5 ? 4 * k ** 3 : 1 - (2 - 2 * k) ** 3 / 2);  // --ease-io, cubic-bezier(.65,0,.35,1)

function glyph(name) {  // the kit's icon, rendered by UI.init into this span
  const span = make("span", { display: "inline-flex" });
  span.dataset.glyph = name;
  const icon = document.createElement("i");
  icon.dataset.icon = name;
  span.append(icon);
  return span;
}

function startTier(reducedMotion) {
  if (reducedMotion) return "low";
  const cores = navigator.hardwareConcurrency;
  const memory = navigator.deviceMemory;
  return (cores && cores <= 4) || (memory && memory <= 4) ? "medium" : "high";
}

/** The Scene of docs/contracts/M7.md section 30.4. */
export async function createScene(stage, { quality = "auto", reducedMotion = false, signal = null, onPick = null,
  onEvent = null } = {}) {
  if (!QUALITY.includes(quality)) throw new TypeError("unknown studio quality: " + String(quality).slice(0, 20));
  if (page.live) throw new Error("one studio scene per page: dispose the other first");
  if (signal) signal.throwIfAborted();
  const studio = new Studio(stage, quality, Boolean(reducedMotion), onPick, onEvent);
  page.live = studio;
  try {
    await studio.load(signal);
  } catch (err) {
    studio.dispose();
    throw err;
  }
  if (signal) studio.listen(signal, "abort", () => studio.dispose());
  return studio.api;
}

class Studio {
  constructor(stage, quality, reduced, onPick, onEvent) {
    Object.assign(this, { quality, reduced, onPick, onEvent, tier: quality === "auto" ? startTier(reduced) : quality });
    Object.assign(this, { degraded: null, engine: null, encoder: null, gl: null, three: null, palette: null, disposed: false });
    Object.assign(this, { stop: { kind: "building", id: null, idx: 0 }, orbit: 0, occl: 0, w: 1, h: 1, roster: null, tiles: false });
    Object.assign(this, { stale: false, inactive: false, raf: 0, last: -1e9, force: ALL, looping: false, frames: 0 });
    Object.assign(this, { firstFrameMs: null, work: [], drawCalls: 0, triangles: 0, hasData: false, drag: null });
    Object.assign(this, { aLast: 0, pLast: 0, epoch: null, pinned: null, frozen: null, timeline: null, kf: 0 });
    this.data = { at: null, agents: new Map(), stations: new Map(), runs: [] };
    this.anchors = new Float32Array(ANCHOR.count * 3);  // the engine's anchors, in the unzoomed stage's px
    this.vis = new Float32Array(ANCHOR.count * 3);  // the same through V, with the visible flag
    this.zm = { s: 1, x: 0, y: 0 };  // the zoom: V(p) = s * p + (x, y)
    this.inset = 0;  // the right inset (the phone's floor rail), CSS px
    this.zcam = new Float32Array(32);
    this.sizes = new Map();  // each label's [width, height, row height, pip width]
    this.want = new WeakMap();  // each agent tag's [icon, name, state word] wanted
    this.cam = new Float32Array(32);  // the camera gl.js drew last: view, then projection
    this.glide = null;  // a move between stops: {from, anchors, start}
    this.fit = [1, 0, -1, 0];  // the 2D elevation's fit
    this.levelCounts = new Float32Array(3 * LEVEL.length);
    this.feet = new Float32Array(AGENT.length);  // each agent's foot y, from the engine's body matrix
    this.clipNow = null;  // the cut gl.js draws (null: none)
    this.botsLive = false;  // the bots breathe: 30 fps
    this.sinces = new Float64Array(AGENT.length);  // in the scene's ms
    this.offs = new Float32Array(ANCHOR.count);  // place()'s own y offsets, px
    this.hoverWant = -1;
    this.hoverBy = null;
    this.rise = new Float32Array(LEVEL.length);  // u, and the springs' velocities
    this.riseV = new Float32Array(LEVEL.length);
    this.lifting = false;
    this.lastStamp = null;
    this.off = [];
    this.tick = (stamp) => this.frame(stamp);

    this.root = make("div", { position: "relative", width: "100%", height: "100%", overflow: "hidden",
      background: "linear-gradient(var(--sky-top, var(--ground)), var(--sky-bottom, var(--panel)))",
      "touch-action": "pan-y pinch-zoom", "user-select": "none", "-webkit-user-select": "none" });
    this.root.dataset.studio = "";
    this.flat = createFlat();
    css(this.flat.el, { transition: `opacity ${reduced ? 0 : FADE_MS}ms, visibility 0s` });
    this.layer = make("div", { ...ABS, width: "100%", height: "100%", "pointer-events": "none", ...MONO, "font-size": "12px" });
    // the degraded notice sits at the stage's foot, above what the page occludes (setOcclusion), never under the page's
    // controls at the top (Home's zoom row and strips; the owner's phone, 2026-11-20)
    this.banner = make("p", { position: "absolute", left: "0", right: "0", bottom: "0", margin: "6px", ...CHIP,
      "border-color": "var(--status-serious)" });
    this.banner.dataset.degraded = "";
    this.banner.setAttribute("role", "status");
    show(this.banner, false);
    this.probe = make("span");
    this.probe.hidden = true;
    this.labels();
    this.root.append(this.flat.el, this.layer, this.banner, this.probe);
    stage.append(this.root);
    if (window.UI && typeof window.UI.init === "function") window.UI.init(this.layer);  // the kit's icons
    this.measure();
    this.relabel();
    this.place(this.jsAnchors());

    if (document.fonts && document.fonts.ready) {  // a late font changes the labels' widths
      const remeasure = () => {
        if (this.disposed) return;
        this.sizes.clear();
        this.place(this.anchors);
      };
      document.fonts.ready.then(remeasure);
      this.listen(document.fonts, "loadingdone", remeasure);  // a face first used after ready (E2E-7)
    }
    this.resizer = new ResizeObserver(() => this.resize());
    this.resizer.observe(this.root);
    this.listen(document, "visibilitychange", () => this.wake(ALL));
    this.listen(this.root, "pointerdown", (e) => this.down(e));
    this.listen(this.root, "pointermove", (e) => this.move(e));
    this.listen(this.root, "pointerup", (e) => this.up(e));
    this.listen(this.root, "pointercancel", () => { this.drag = null; });
    this.listen(this.root, "pointerleave", () => this.hover(-1, "pointer"));
    const sdk = window.Telegram?.WebApp;
    if (sdk && typeof sdk.onEvent === "function") {
      const deactivated = () => { this.inactive = true; };
      const activated = () => { this.inactive = false; this.wake(ALL); };
      sdk.onEvent("deactivated", deactivated);
      sdk.onEvent("activated", activated);
      this.off.push(() => {
        if (typeof sdk.offEvent === "function") {
          sdk.offEvent("deactivated", deactivated);
          sdk.offEvent("activated", activated);
        }
      });
    }
  }

  listen(target, name, fn) {
    target.addEventListener(name, fn);
    this.off.push(() => target.removeEventListener(name, fn));
  }

  // --- loading ---------------------------------------------------------------------------------------------------------

  async load(signal) {
    if (page.engine && page.engine.degraded) page.engine = null;
    const gl2 = typeof WebGL2RenderingContext !== "undefined";
    const wants3d = this.tier !== "2d" && gl2;
    const [three, loaded] = await Promise.all([
      wants3d ? import("./three.js").catch((err) => ({ failed: err })) : null,
      page.engine ? { engine: page.engine, degraded: null } : import("../engine/engine.js").then((m) => m.loadEngine(),
        (err) => ({ engine: null, degraded: { code: ERROR, message: "engine.js could not be loaded: " + why(err) } })),
    ]);
    if (signal) signal.throwIfAborted();
    if (this.disposed) throw new DOMException("the studio scene was disposed while it loaded", "AbortError");
    if (loaded.engine) {
      page.engine = loaded.engine;
      this.engine = loaded.engine;
      this.encoder = new Encoder();
      this.engine.init();
      this.engine.view(this.w, this.h, this.occl, Math.round((window.devicePixelRatio || 1) * 1000));
      this.motion();
    }
    if (this.tier === "2d") {
      return loaded.engine ? this.toFlat(null) : this.toFlat(loaded.degraded.code, loaded.degraded.message);
    }
    if (!gl2) return this.toFlat(WEBGL, "this browser has no WebGL2");
    if (three.failed) return this.toFlat(WEBGL, "three's bundle could not be loaded: " + why(three.failed));
    if (!loaded.engine) return this.toFlat(loaded.degraded.code, loaded.degraded.message);
    if (!page.renderer || page.lost) {
      const canvas = document.createElement("canvas");
      const context = canvas.getContext("webgl2", { alpha: true, antialias: this.tier !== "low", depth: true,
        stencil: false, premultipliedAlpha: true, preserveDrawingBuffer: false });
      if (!context) return this.toFlat(WEBGL, "the browser gave no WebGL2 context");
      page.renderer = new three.WebGLRenderer({ canvas, context, alpha: true });
      Object.assign(page, { canvas, lost: false });
    }
    this.three = three;
    this.gl = createGl(three, page.renderer, this.tier, { reduced: this.reduced });
    this.gl.size(this.w, this.h);
    this.gl.stations(this.data.stations, this.data.agents);
    const canvas = css(page.canvas, { ...ABS, width: "100%", height: "100%", display: "block", opacity: "0",
      filter: "none", background: this.tiles ? "none" : GROUND, transition: `opacity ${this.reduced ? 0 : FADE_MS}ms` });
    canvas.setAttribute("aria-hidden", "true");
    this.root.insertBefore(canvas, this.layer);
    this.listen(canvas, "webglcontextlost", () => {
      page.lost = true;
      this.toFlat(LOST, "the browser lost the WebGL context");
    });
    this.retheme();
    const observer = new MutationObserver(() => this.retheme());
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    this.off.push(() => observer.disconnect());
    return null;
  }

  /** The 2D tier, `code` named (null: the caller's choice); the engine, if any, draws its front elevation. */
  toFlat(code, message = "") {
    this.tier = "2d";
    this.degraded = code;
    this.glide = null;
    this.banner.textContent = code ? `${code}: ${message}` : "";
    show(this.banner, Boolean(code));
    if (this.engine && this.engine.degraded) {
      page.engine = null;
      this.engine = null;
    }
    if (page.canvas && page.canvas.parentNode === this.root) show(page.canvas, false);
    css(this.flat.el, { opacity: "1", visibility: "visible", transition: `opacity ${this.reduced ? 0 : FADE_MS}ms, visibility 0s` });
    if (this.engine) this.motion();
    this.relabel();
    this.place(this.jsAnchors());
    this.wake(ALL);
    return null;
  }

  motion() {
    this.engine.motion(this.reduced ? 1 : 0, TIER.indexOf(this.tier));
  }

  retheme() {
    if (!this.gl || this.disposed) return;
    if (!this.probe.isConnected) { this.unthemed = true; return; }  // a detached probe reads no colour: attach() re-reads
    this.unthemed = false;
    const tokens = new Map(TOKENS.map((token) => {
      this.probe.style.setProperty("color", fallback(token));
      return [token, new this.three.Color().setStyle(getComputedStyle(this.probe).color)];
    }));
    const root = getComputedStyle(document.documentElement);
    const flag = root.getPropertyValue("--scene-night").trim();
    this.gl.theme(tokens, flag ? Number(flag) > 0 : root.colorScheme.includes("dark"));
    this.wake(ALL);
  }

  // --- the clock and the records -----------------------------------------------------------------------------------------

  now() {
    if (this.pinned !== null) return this.pinned;
    if (this.frozen !== null) return this.frozen;
    return this.aLast + (performance.now() - this.pLast);
  }

  /** Section 30.4's live clock, re-anchored at a received frame: never back, never before the frame's at_ms. */
  anchorAt(at) {
    const atMs = timeMs(at) - this.encoder.epoch;
    const live = this.aLast + (performance.now() - this.pLast);
    this.aLast = this.epoch === this.encoder.epoch ? Math.max(live, atMs) : atMs;
    this.pLast = performance.now();
    this.epoch = this.encoder.epoch;
  }

  ingest(records) {
    if (this.engine && !this.engine.ingest(records)) this.toFlat(ERROR, this.engine.degraded.message);
  }

  fold(delta) {
    const d = this.data;
    if (delta.kind === "presence") d.agents.set(delta.presence.agent, delta.presence);
    else if (delta.kind === "station") d.stations.set(delta.station.station, delta.station);
    else if (delta.kind === "run") d.runs = [...d.runs.filter((r) => r.run_id !== delta.run.run_id), delta.run];
    else if (delta.kind === "run_removed") d.runs = d.runs.filter((r) => r.run_id !== delta.run_id);
    else if (delta.kind !== "transient" && delta.kind !== "banner") throw new TypeError("unknown delta kind: " + delta.kind);
    d.at = delta.at;
  }

  sinced() {
    const epoch = this.encoder ? this.encoder.epoch : 0;
    AGENT.forEach((id, a) => {
      const p = this.data.agents.get(id);
      this.sinces[a] = p ? timeMs(p.since) - epoch : -1e12;
    });
  }

  changed() {
    this.hasData = true;
    this.sinced();
    this.flat.setLedger(this.data.stations.get("ledger"));
    if (this.gl) this.gl.stations(this.data.stations, this.data.agents);
    this.relabel();
    if (!this.engine) this.place(this.jsAnchors());
    this.wake(ALL);
  }

  replayTo(t) {
    const tl = this.timeline;
    const start = timeMs(tl.start);
    if (this.kf > 0 && timeMs(tl.keyframes[this.kf - 1].at) - start > t) this.restart();
    while (this.kf < tl.keyframes.length && timeMs(tl.keyframes[this.kf].at) - start <= t) {
      const kf = tl.keyframes[this.kf];
      this.kf += 1;
      if (this.encoder) this.ingest(this.encoder.keyframe(kf));
      for (const p of kf.agents) this.data.agents.set(p.agent, p);
      for (const s of kf.stations) this.data.stations.set(s.station, s);
      this.data.at = kf.at;
    }
  }

  restart() {
    if (this.encoder) this.ingest(this.encoder.timeline(this.timeline));
    this.data = { at: this.timeline.start, agents: new Map(), stations: new Map(), runs: [] };
    this.kf = 0;
  }

  // --- the loop ----------------------------------------------------------------------------------------------------------

  paused() {
    return this.disposed || !this.engine || this.stale || this.inactive || document.hidden || !this.root.isConnected
      || (this.tier !== "2d" && !this.hasData);
  }

  wake(force = 0) {
    this.force |= force;
    if (!this.raf && !this.paused()) this.raf = requestAnimationFrame(this.tick);
  }

  frame(stamp) {
    this.raf = 0;
    if (this.paused()) return;
    const cap = this.tier === "low" || ((this.looping || this.botsLive) && !this.glide && !this.lifting) ? 1000 / 30 : 0;
    if (stamp - this.last < cap - 2) {
      this.raf = requestAnimationFrame(this.tick);
      return;
    }
    this.last = stamp;
    const started = performance.now();
    const bits = this.engine.step(this.now());
    if (this.engine.degraded) {
      this.toFlat(ERROR, this.engine.degraded.message);
      return;
    }
    const out = this.engine.out();
    const dirty = bits | this.force | (this.glide ? CAMERA | ANCHORS : 0);
    this.force = 0;
    let anchors = out.subarray(OUT.anchors, OUT.anchors + ANCHOR.count * 3);
    if (this.tier === "2d") {
      if (dirty & CAMERA) this.setFit(fromCamera(out, this.w, this.h));
      if (dirty & LIGHTS) this.flat.setLights(out.subarray(OUT.lights, OUT.lights + LEVEL.length));
    } else {
      for (let i = 0; i < AGENT.length; i += 1) this.feet[i] = out[FAMILY[0].matrices + 16 * i + 13] - 0.47;
      if (dirty & CAMERA) anchors = this.drawn(out, anchors, stamp);
      this.cutAt();
      this.lifted(stamp);
      this.gl.lift(this.rise, this.hoverWant);
      this.gl.frame(out, dirty, this.zoomCam(), this.clock());
      ({ calls: this.drawCalls, triangles: this.triangles } = this.gl.render(this.roster));
      this.botsLive = this.gl.animating();  // the roster's tiles draw the same bots: their clips run there too
    }
    if (dirty & LIGHTS) {
      this.levelCounts.set(out.subarray(OUT.levels, OUT.levels + 3 * LEVEL.length));
      this.marks();  // before the placing: a mark's "blocked" chip is its width
    }
    if (dirty & (ANCHORS | LIGHTS) || this.lifting) this.place(anchors);
    this.frames += 1;
    if (this.tier !== "2d") this.measured(started);
    const moves = [];
    if (bits & EVENTS) {
      const ev = this.engine.events();
      for (let i = 0; i + 3 < ev.length; i += 4) {
        if (ev[i] === EVENT.floor_move) moves.push({ kind: "floor_move", agent: AGENT[ev[i + 1]], from: LEVEL[ev[i + 2]], to: LEVEL[ev[i + 3]] });
      }
    }
    this.looping = (bits & LOOPING) !== 0;
    if (bits >>> 31 || this.glide || this.botsLive || this.lifting) this.raf = requestAnimationFrame(this.tick);
    if (this.onEvent) for (const move of moves) this.onEvent(move);
  }

  clock() {
    return { t: this.now(), since: (a) => this.sinces[a] };
  }

  /** The hover's lift: each level's spring (a cut: reduced motion, a move, another stop); true while one moves. */
  lifted(stamp) {
    const dt = this.lastStamp === null ? 0 : Math.min(0.05, (stamp - this.lastStamp) / 1000);
    this.lastStamp = stamp;
    const on = this.stop.kind === "building" && !this.glide && this.tier !== "2d" && this.hoverWant >= 0;
    const v = this.cam;
    const gap = on ? liftGap(-v[6], -v[10], B.depth, LEVEL_H) : 0;
    const want = liftTargets(on ? this.hoverWant : -1, gap, LEVEL.length);
    let moving = false;
    for (let l = 0; l < LEVEL.length; l += 1) {
      if (this.reduced || this.glide || this.stop.kind !== "building") [this.rise[l], this.riseV[l]] = [want[l], 0];
      else [this.rise[l], this.riseV[l]] = spring(this.rise[l], this.riseV[l], want[l], dt, SPRING);
      if (Math.abs(this.rise[l] - want[l]) < 2e-3 && Math.abs(this.riseV[l]) < 2e-2) [this.rise[l], this.riseV[l]] = [want[l], 0];
      else moving = true;
    }
    const was = this.lifting;
    this.lifting = moving;
    return moving || was;
  }

  /** Hover level l (-1: none) from `by`; a pointer's hover never clears a mark's or the API's. */
  hover(l, by) {
    if (l < 0 && by !== this.hoverBy && this.hoverBy !== null) return;
    const next = l >= 0 && this.stop.kind === "building" ? l : -1;
    this.hoverBy = next >= 0 ? by : null;
    if (next === this.hoverWant) return;
    this.hoverWant = next;
    this.marksEl.forEach((b) => restyle(b.firstChild, "border-color", LEVEL.indexOf(b.dataset.level) === next
      ? "var(--ink)" : "var(--line)"));
    this.lifting = true;
    this.wake(ANCHORS);
  }

  /** The camera gl.js draws (this.cam) and the labels' anchors: the engine's, but during a move between stops eased over
   *  550 ms from where the last frame drew it (section 4.4); only the drawing is blended. */
  drawn(out, anchors, stamp) {
    const cam = out.subarray(OUT.camera, OUT.camera + 32);
    const m = this.glide;
    if (m && m.start === null) m.start = stamp;
    const k = m ? Math.min(1, (stamp - m.start) / MOVE_MS) : 1;
    if (k >= 1) {
      this.glide = null;
      this.cam.set(cam);
      return anchors;
    }
    const e = ease(k);
    m.e = e;
    this.cam.set(m.from.map((v, i) => v + (cam[i] - v) * e));
    return anchors.map((v, i) => (i % 3 === 2 || !m.anchors[i - (i % 3) + 2] ? v : m.anchors[i] + (v - m.anchors[i]) * e));
  }

  /** The cut above the floor stop's level or the agent's (riding with it; brief 2.2, 2.3), gliding during a move. */
  cutAt() {
    const { kind, idx } = this.stop;
    let to = NO_CUT;
    if (kind === "floor") to = (idx + 1) * LEVEL_H - 0.3;
    else if (kind === "agent") {
      const f = this.feet[idx] / LEVEL_H;  // seated, the body's centre is lower by half the seat
      to = (Math.abs(f - Math.round(f)) < 0.06 ? Math.round(f) : f) * LEVEL_H + LEVEL_H - 0.3;
    }
    const m = this.glide;
    if (m && Math.abs(m.clip - to) > 1e-3) {
      // the opening (an exploded view, the owner's 2026-11-20): over the lower cut the levels rise and dissolve as the move
      // goes down into a floor, and come back as it goes up; above the higher cut nothing is drawn. The labels over the
      // lower cut are off from the start. The end state is the cut alone.
      const [lo, hi] = [Math.min(m.clip, to), Math.max(m.clip, to)];
      const e = m.e ?? 0;
      this.clipNow = lo;
      this.gl.clip(hi >= NO_CUT - 1e-3 ? null : hi, { from: lo, k: to < m.clip ? e : 1 - e, lift: LIFT });
      return;
    }
    this.clipNow = to >= NO_CUT - 1e-3 ? null : to;
    this.gl.clip(this.clipNow);
  }

  /** setStop's change of view: a 550 ms move, or (reduced motion, the low tier) a cut with a 140 ms dip; 2D, or no 3D frame
   *  yet, simply cut. */
  cut() {
    if (this.tier === "2d" || !this.gl || this.firstFrameMs === null) return;
    if (this.reduced || this.tier === "low") page.canvas.animate([{ opacity: 1 }, { opacity: 0.6 }, { opacity: 1 }], DIP_MS);
    else if (this.zm.s === 1) this.glide = { from: this.cam.slice(), anchors: this.anchors.slice(), start: null };
    else {  // zoomed: from the view the owner sees (V is reset after), less place()'s own offsets
      const a = this.vis.slice();
      for (let i = 0; i < ANCHOR.count; i += 1) a[3 * i + 1] -= this.offs[i];
      this.glide = { from: this.zoomCam().slice(), anchors: a, start: null };
      this.anchors.set(a);
    }
    if (this.glide) this.glide.clip = this.clipNow ?? NO_CUT;
  }

  /** The first 3D frame cross-fades (never sampled: shader compiles); the next second's frames (at least MIN_SAMPLE) step
   *  an auto tier down when their p90 is too high. */
  measured(started) {
    const now = performance.now();
    if (this.firstFrameMs === null) {
      this.firstFrameMs = now;
      css(page.canvas, { opacity: "1" });
      css(this.flat.el, { opacity: "0", visibility: "hidden", transition: `opacity ${this.reduced ? 0 : FADE_MS}ms, `
        + `visibility 0s ${this.reduced ? 0 : FADE_MS}ms` });
      return;
    }
    if (!this.work) return;
    this.work.push(now - started);
    if (now - this.firstFrameMs <= 1000 || this.work.length < MIN_SAMPLE) return;
    const work = this.work.sort((a, b) => a - b);
    this.work = null;
    const p90 = work[Math.min(work.length - 1, Math.floor(0.9 * work.length))];
    if (this.quality === "auto" && p90 > STEP_P90_MS && this.tier !== "low") {
      this.tier = this.tier === "high" ? "medium" : "low";
      this.gl.setTier(this.tier);
      this.motion();
      this.wake(ALL);
    }
  }

  // --- size and input ----------------------------------------------------------------------------------------------------

  measure() {
    this.w = Math.max(1, this.root.clientWidth);
    this.h = Math.max(1, this.root.clientHeight);
    this.zm = this.clamped(this.zm.s, this.zm.x, this.zm.y);
    this.sizes.clear();
    this.setFit(frontFit(this.w, this.h, this.occl));
  }

  /** The 2D elevation's fit (this.fit: the engine's, unzoomed) with V composed in. */
  setFit(fit) {
    this.fit = fit;
    const [a, b, c, e] = fit;
    const { s, x, y } = this.zm;
    this.flat.setFit([s * a, s * b + x, s * c, s * e + y]);
  }

  /** The zoom, o clamped inside the unzoomed stage; 1x is the identity. */
  clamped(s, x, y) {
    if (s <= 1) return { s: 1, x: 0, y: 0 };
    return { s, x: Math.min(0, Math.max(this.w * (1 - s), x)), y: Math.min(0, Math.max(this.h * (1 - s), y)) };
  }

  /** setZoom's rule: the content under the stage point (cx, cy) stays under it. */
  zoomAt(scale, cx, cy) {
    const { s: s0, x, y } = this.zm;
    const s = Math.min(ZOOM_MAX, Math.max(1, scale));
    this.zm = this.clamped(s, cx - s * (cx - x) / s0, cy - s * (cy - y) / s0);
    this.zoomed();
  }

  zoomed() {
    this.setFit(this.fit);
    if (JSON.stringify(this.tiers()) !== this.tierKey) this.relabel();  // a zoom past a tier's scale: its words and callouts
    else this.place(this.anchors);
    // a stale scene's loop is frozen: the zoom redraws the camera once, from the engine's last frame
    if (this.stale && this.gl && this.engine && this.firstFrameMs !== null && !this.disposed) {
      this.gl.frame(this.engine.out(), CAMERA, this.zoomCam(), this.clock());
      this.gl.render(this.roster);
    }
    this.wake(ALL);
  }

  /** The drawn camera with V on its projection (orthographic: exact). */
  zoomCam() {
    const { s, x, y } = this.zm;
    if (s === 1) return this.cam;
    const [tx, ty] = [s - 1 + 2 * x / this.w, 1 - s - 2 * y / this.h];
    const out = this.zcam;
    out.set(this.cam);
    for (let p = 16; p < 32; p += 4) {
      out[p] = s * this.cam[p] + tx * this.cam[p + 3];
      out[p + 1] = s * this.cam[p + 1] + ty * this.cam[p + 3];
    }
    return out;
  }

  /** The level whose part of the building is drawn at stage point (x, y) (CSS px, as shown, V included), or null: the drawn
   *  camera's ray through it (2D: the elevation's fit) meets the front face (z = depth) or the right end (the chute's outer
   *  face), and the height there names the level. A function of the drawn view alone. */
  levelAt(x, y) {
    const { s, x: ox, y: oy } = this.zm;
    const [qx, qy] = [(x - ox) / s, (y - oy) / s];
    const [right, depth] = [B.chute.x + B.chute.w / 2, B.depth];
    let p = null;
    if (this.tier === "2d" || this.firstFrameMs === null) {
      const [a, b, c, e] = this.fit;
      p = [(qx - b) / a, (qy - e) / c, depth];
    } else {
      const v = this.cam;  // view, then the orthographic projection (column-major)
      const [vx, vy] = [((qx / this.w) * 2 - 1 - v[28]) / v[16], (1 - (qy / this.h) * 2 - v[29]) / v[21]];
      const at = (vz) => [0, 1, 2].map((j) => v[4 * j] * (vx - v[12]) + v[4 * j + 1] * (vy - v[13]) + v[4 * j + 2] * (vz - v[14]));
      const [o, d] = [at(0), [v[2], v[6], v[10]]];
      const meet = (axis, value) => (Math.abs(d[axis]) < 1e-9 ? null : o.map((c, j) => c + d[j] * (value - o[axis]) / d[axis]));
      p = meet(2, depth);
      if (p && p[0] > right) p = meet(0, right);
    }
    if (!p || p[0] < -0.2 || p[0] > right + 1e-3 || p[2] < -1e-3 || p[2] > depth + 1e-3) return null;
    const l = levelUnder(p[1], this.rise, LEVEL_H);
    return l < 0 || p[1] > B.roof_y + this.rise[LEVEL.length - 1] ? null : LEVEL[l];
  }

  /** The datum's right end in stage px (the drawn camera; 2D's fit). */
  datum() {
    const [x, y, z] = DATUM;
    if (this.tier === "2d" || this.firstFrameMs === null) return [this.fit[0] * x + this.fit[1], this.fit[2] * y + this.fit[3]];
    const v = this.cam;
    const [vx, vy, vz] = [0, 1, 2].map((i) => v[i] * x + v[4 + i] * y + v[8 + i] * z + v[12 + i]);
    const ndc = (i) => v[16 + i] * vx + v[20 + i] * vy + v[24 + i] * vz + v[28 + i];
    return [(ndc(0) + 1) / 2 * this.w, (1 - ndc(1)) / 2 * this.h];
  }

  resize() {
    const [w, h, wide] = [this.w, this.h, this.w >= WIDE];
    this.measure();
    if (this.w === w && this.h === h) return;
    this.view();
    if (wide !== this.w >= WIDE) this.relabel();
  }

  view() {
    if (this.engine) this.engine.view(this.w, this.h, this.occl, Math.round((window.devicePixelRatio || 1) * 1000));
    if (this.gl) this.gl.size(this.w, this.h);
    if (!this.engine || (this.tier !== "2d" && !this.hasData)) this.place(this.jsAnchors());
    this.wake(ALL);
  }

  down(e) {
    if (e.target.closest("button")) return;
    if (this.drag && e.pointerId !== this.drag.id) {  // a second finger: a pinch, never an orbit nor a tap
      this.drag.multi = true;
      this.drag.moved = true;
      return;
    }
    this.drag = { id: e.pointerId, x: e.clientX, orbit: this.orbit, moved: false, multi: false };
  }

  move(e) {
    const d = this.drag;
    if (!d && e.pointerType !== "touch" && !e.buttons) {  // a hovering pointer: the level under it (a mark's own level)
      const mark = e.target.closest && e.target.closest("button[data-level]");
      if (mark) return this.hover(LEVEL.indexOf(mark.dataset.level), "pointer");
      const r = this.root.getBoundingClientRect();
      const level = this.firstFrameMs === null ? null : this.levelAt(e.clientX - r.left, e.clientY - r.top);
      return this.hover(level === null ? -1 : LEVEL.indexOf(level), "pointer");
    }
    if (!d || e.pointerId !== d.id) return;
    const dx = e.clientX - d.x;
    if (!d.moved && Math.abs(dx) > DRAG_PX) {
      d.moved = true;
      if (this.root.setPointerCapture) this.root.setPointerCapture(e.pointerId);
    }
    if (d.moved && this.stop.kind !== "building" && this.engine && this.zm.s === 1 && !d.multi) {  // above 1x the drag is a pan
      this.orbit = Math.max(-ORBIT_MRAD, Math.min(ORBIT_MRAD, Math.round(d.orbit + dx * MRAD_PER_PX)));
      this.engine.orbit(this.orbit);
      this.wake();
    }
  }

  up(e) {
    const d = this.drag;
    this.drag = null;
    if (!d || d.moved || e.target.closest("button")) return;
    const r = this.root.getBoundingClientRect();
    const [x, y] = [e.clientX - r.left, e.clientY - r.top];
    let best = null;
    let near = HIT_PX;
    for (const [kind, ids, base] of [["agent", AGENT, ANCHOR.agents], ["station", STATION, ANCHOR.stations],
      ["level", LEVEL, ANCHOR.levels]]) {
      ids.forEach((id, i) => {
        const o = 3 * (base + i);
        const dist = Math.hypot(this.vis[o] - x, this.vis[o + 1] - y);
        if (this.vis[o + 2] > 0 && dist <= near) [best, near] = [{ kind, id }, dist];
      });
    }
    if (best) this.pick(best.kind, best.id);
    else if (this.stop.kind === "building" && this.tier !== "2d" && this.firstFrameMs !== null) {  // the floor itself
      const level = this.levelAt(x, y);
      if (level !== null) this.pick("level", level);
    }
  }

  pick(kind, id) {
    if (this.onPick) this.onPick({ kind, id });
  }

  // --- labels and callouts (CONSOLE_DESIGN.md section 4.7) ----------------------------------------------------------------

  labels() {
    this.leaders = [];
    this.callouts = [];
    for (let i = 0; i < 6; i += 1) {
      const leader = make("div", { ...ABS, height: "2px", background: "var(--ink-dim)", "transform-origin": "0 0" });
      leader.dataset.leader = String(i);
      const callout = make("div", { ...ABS, ...CHIP, "font-family": "var(--body)", "font-size": "12.5px", "max-width": "220px",
        "white-space": "normal", "border-color": "var(--ink-dim)", "border-radius": "0" });
      callout.dataset.callout = "";
      // a waiting_owner agent's "!" tag: a 16 px bell square edged in --status-warning
      const bang = make("span", { display: "inline-flex", "align-items": "center", "justify-content": "center", width: "16px",
        height: "16px", "box-sizing": "border-box", border: "1px solid var(--status-warning)", "vertical-align": "-3px",
        "margin-right": "5px", "font-size": "11px" });
      bang.append(glyph("bell"));
      callout.append(bang, make("span"));
      this.leaders.push(leader);
      this.callouts.push(callout);
    }
    this.runs = [0, 1, 2].map((k) => {
      const el = make("span", { ...ABS, ...CHIP, padding: "0 4px" });
      el.dataset.run = String(k);
      return el;
    });
    this.runsMore = make("span", { ...ABS, ...CHIP, padding: "0 4px" });  // the runs past the three slots ("+n")
    this.runsMore.dataset.run = "more";
    this.datumEl = make("span", { ...ABS, ...MONO, "font-size": "11px", color: "var(--ink-dim)", padding: "0 2px" }, "±0.00");
    this.datumEl.dataset.datum = "";
    // a level chip (art brief section 7): ▽, badge, name, count; a waiting and a blocked badge. The counts are drawn from
    // data-n (app.css's [data-n]::after): the visible label is "▽ +3 BENCH", which the name starts with (WCAG 2.5.3), and
    // the name says the counts in words
    const count = (icon, edge) => {
      const el = make("span", { ...CHIP, ...ROW, gap: "2px", padding: "0 4px", "border-color": edge });
      el.append(glyph(icon), make("span"));
      return el;
    };
    this.marksEl = [...LEVEL].reverse().map((level) => {
      const l = LEVEL.indexOf(level);
      const b = make("button", { ...BUTTON, ...MONO, "font-size": "12px" });
      b.type = "button";
      b.dataset.level = level;
      const chip = make("span", { ...CHIP, ...ROW, height: "24px", "box-sizing": "border-box", padding: "0 6px 0 4px" });
      chip.append(make("span", { color: "var(--ink-dim)" }, "▽"), " ",
        make("span", { display: "inline-flex", "align-items": "center", "justify-content": "center", width: "20px",
          height: "20px", "border-radius": "4px", background: fallback(`--lv-${l}`), color: "var(--lv-ink, var(--panel))",
          "font-size": "11px", "font-weight": "600", "box-shadow": "0 0 0 1px rgba(255,255,255,.35)" }, MARK[l]), " ",
        make("span", { "font-family": "var(--disp)", "font-weight": "600", "letter-spacing": "var(--track-kicker)" },
          level.toUpperCase()),
        make("span", { color: "var(--ink-dim)" }));
      b.append(chip, count("bell", "var(--status-warning)"), count("circle-x", "var(--status-critical)"));
      this.listen(b, "click", () => this.pick("level", level));
      this.listen(b, "focus", () => this.hover(l, "mark"));
      this.listen(b, "blur", () => this.hover(-1, "mark"));
      this.listen(b, "keydown", (e) => {  // the arrows move along the marks (up the building for up); Enter is the click
        const step = { ArrowUp: 1, ArrowRight: 1, ArrowDown: -1, ArrowLeft: -1 }[e.key];
        if (!step) return;
        e.preventDefault();
        const next = this.marksEl.find((m) => m.dataset.level === LEVEL[Math.max(0, Math.min(LEVEL.length - 1, l + step))]);
        if (next) next.focus();
      });
      return b;
    });
    this.stationsEl = STATION.map((id) => {
      const b = make("button", BUTTON);
      b.type = "button";
      b.dataset.station = id;
      const text = make("span", { "font-family": "var(--body)" });
      text.dataset.label = "";
      b.append(make("span", { ...CHIP, display: "inline-flex", "align-items": "center", gap: "4px" }));
      b.firstChild.append(glyph(ICON[id]), glyph(ALERT), text);
      // "+n": the waiting agents queued behind the counter's three slots (section 4.5), the kernels past the rack's 16
      const more = make("span", { ...CHIP, ...MONO, "margin-left": "4px" });
      more.dataset.more = "";
      b.append(more);
      this.listen(b, "click", () => this.pick("station", id));
      return b;
    });
    this.agentsEl = AGENT.map((id, i) => {
      const b = make("button", { ...BUTTON, gap: "3px", "padding-left": `${TAG_PAD}px`, "padding-right": "6px" });
      b.type = "button";
      b.dataset.agent = id;
      const dot = make("span", { display: "block", width: `${PIP}px`, height: `${PIP}px`, "border-radius": "50%", flex: "none",
        background: `var(--c${i + 1})`, "box-shadow": "0 0 0 1px var(--ink)" });
      dot.dataset.dot = "";  // the 10 px pip; the button is the 44 px target
      const badge = make("span", { ...CHIP, display: "inline-flex", "align-items": "center", gap: "2px", padding: "1px 3px" });
      badge.dataset.badge = "";  // section 3.4's state icon, at every stop
      const name = make("span", { ...CHIP, "font-family": "var(--body)" }, NAME[i]);
      name.dataset.name = "";
      const state = make("span", { ...CHIP, color: "var(--ink-dim)" });
      b.append(dot, badge, name, " ", state);  // the space: the visible text reads "Analyst working", as the name does
      this.listen(b, "click", () => this.pick("agent", id));
      return b;
    });
    this.layer.append(...this.leaders, ...this.callouts, ...this.runs, this.runsMore, this.datumEl, ...this.marksEl,
      ...this.stationsEl, ...this.agentsEl);
  }

  /** The labels' words and which show (on a change of data, stop, tier or width class). */
  relabel() {
    this.sizes.clear();
    const tier = this.tiers();
    this.tierKey = JSON.stringify(tier);
    const wide = this.w >= WIDE;
    const at = this.data.at ? timeMs(this.data.at) : null;
    this.agentsEl.forEach((b, i) => {
      const p = this.data.agents.get(AGENT[i]);
      const state = p ? p.state : "idle";
      const act = p && p.activities && p.activities[0];
      const word = WORD[state] || state.replace("_", " ");
      const since = p ? timeMs(p.since) : 0;
      const minutes = at !== null && since > 0 ? Math.floor((at - since) / 60000) : 0;
      b.setAttribute("aria-label", `${NAME[i]}, ${word}` + (act ? `: ${act.title}, run ${act.run_tag}` : "")
        + (minutes >= 1 ? `, for ${minutes} minute${minutes === 1 ? "" : "s"}` : ""));
      const [, badge, name, chip] = b.children;
      const icon = STATE_ICON[state] || ((p && p.flags) || []).map((f) => FLAG_ICON[f.kind]).find(Boolean) || "";
      if (badge.dataset.badge !== icon) {
        badge.dataset.badge = icon;
        const glyphEl = document.createElement("i");
        glyphEl.dataset.icon = icon;
        const word = document.createElement("span");  // the bubble's word (section 17); tag() hides it by the state word
        word.dataset.bubble = word.textContent = BUBBLE[state] || "";
        badge.replaceChildren(...(icon ? [glyphEl, word] : []));
        if (icon && window.UI && typeof window.UI.init === "function") window.UI.init(badge);
      }
      chip.textContent = word;
      const edge = state === "blocked" ? "var(--status-critical)" : state === "waiting_owner" ? "var(--status-warning)"
        : "var(--line)";
      restyle(badge, "border-color", edge);
      restyle(chip, "border-color", edge);
      this.want.set(b, [Boolean(icon), state !== "idle"]);  // place() shows them as the stop and room allow
    });
    // the engine's counter: the waiting_owner agents by since take three slots, the rest queue behind ("+n")
    const queued = Math.max(0, AGENT.filter((id) => (this.data.agents.get(id) || {}).state === "waiting_owner").length - 3);
    this.stationsEl.forEach((b, i) => {
      const id = STATION[i];
      const s = this.data.stations.get(id);
      const d = (s && s.detail) || {};
      let label = s ? s.label : id.replace("_", " ");
      // section 4.2: the clock's dial shows the p50-p80 band and the owner's wait, the vault's plate its evidence count
      if (id === "clock") label = (band(d.p50_s, d.p80_s) || label) + (d.owner_wait ? " + your approval" : "");
      if (id === "vault" && Number.isFinite(d.evidence)) label += ` · ${d.evidence}`;
      const more = id === "owner" ? queued : id === "kernels" ? Math.max(0, (d.kernels || []).length - ARENA.kernels) : 0;
      b.setAttribute("aria-label", `${label}, ${s ? s.state : "idle"}`
        + (more ? `, +${more} ${id === "owner" ? "queued" : "more"}` : ""));
      const [own, alert, text] = b.firstChild.children;
      show(own, !s || s.state !== "degraded");
      show(alert, Boolean(s) && s.state === "degraded");
      text.textContent = label;
      show(text, tier.stations === "words");  // the building stop's chips are icons, at every width
      b.lastChild.textContent = `+${more}`;
      show(b.lastChild, more > 0);
    });
    const rows = ((this.data.stations.get("dag_board") || {}).detail || {}).runs || [];
    this.runs.forEach((el, k) => {
      const row = rows[k];
      if (!row) return;
      const steps = row.steps || [];
      const chip = this.data.runs.find((r) => r.tag === row.tag);
      const over = steps.length > ARENA.board_steps ? `+${steps.length - ARENA.board_steps}` : "";  // cut from the board
      const parts = wide ? [row.tag, `${steps.filter((s) => s.state === "done").length}/${steps.length}`,
        chip ? band(chip.eta_p50_s, chip.eta_p80_s) : "", over] : [row.tag, over];
      el.textContent = parts.filter(Boolean).join(" · ");
    });
    this.runsMore.textContent = `+${rows.length - ARENA.run_slots}`;
    // callouts: waiting_owner, blocked, the focused agent, then working by since; at most 3 on a phone, 6 when wide; at a
    // floor or agent stop the focused level's agents only, before the cap (place() picks again when an agent's level changes)
    const order = [];
    const states = AGENT.map((id) => this.data.agents.get(id));
    const level = this.focus();
    this.levelsAt = AGENT.map((_, i) => this.levelOf(i)).join();
    const add = (i) => {
      if (!order.includes(i) && (level === null || this.levelOf(i) === level) && states[i] && states[i].activities
        && states[i].activities.length) order.push(i);
    };
    for (const state of ALERT_STATES) states.forEach((p, i) => { if (p && p.state === state) add(i); });
    if (tier.callouts === "all") {
      if (this.stop.kind === "agent") add(this.stop.idx);
      states.map((p, i) => [p, i]).filter(([p]) => p && p.state === "working")
        .sort(([a], [b]) => timeMs(a.since) - timeMs(b.since)).forEach(([, i]) => add(i));
    }
    this.calloutFor = order.slice(0, wide ? 6 : 3);
    this.callouts.forEach((el, k) => {
      const a = this.calloutFor[k];
      if (a === undefined) return;
      const act = states[a].activities[0];
      const [bang, text] = el.children;
      const note = tier.notes && act.note !== null && act.note !== undefined;  // the title until the tier shows notes
      text.textContent = cut(note ? act.note : act.title, wide ? 140 : 60);
      // the "!" tag of a waiting_owner agent pulses three times at 1 Hz from its since, as the engine's ring does
      const ring = states[a].state === "waiting_owner" ? `${a} ${states[a].since}` : "";
      show(bang, Boolean(ring));
      if (ring && bang.dataset.ring !== ring) {
        bang.dataset.ring = ring;
        const e = at === null ? 3000 : at - timeMs(states[a].since);
        if (!this.reduced && e >= 0 && e < 3000) {
          bang.animate([{ transform: "scale(1)" }, { transform: "scale(1.3)" }, { transform: "scale(1)" }],
            { duration: 1000, iterations: 3, delay: -e });
        }
      }
    });
    this.marks();
    this.place(this.anchors);
  }

  /** The level chips' counts and badges (the engine's [present, waiting, blocked]): a compact stage ▽ and the badge, a
   *  stage under 980 px wide no name but the focused level's. */
  marks() {
    const counts = this.levels();
    const compact = this.compact();
    const [wide, focus, d] = [this.w >= WIDE, this.focus(), this.tiers()];
    const short = d.marks === "short" && !wide;  // the phone's overview: the badge (wide: the named floor chips)
    this.marksEl.forEach((b, k) => {
      const row = counts[k];
      const l = LEVEL.indexOf(row.level);
      const [chip, waiting, blocked] = b.children;
      const named = !compact && (d.marks === "named" || (d.marks !== "named" && (wide || l === focus)));
      const key = `${row.present} ${row.waiting} ${row.blocked} ${compact} ${named} ${short} ${d.count || wide}`;
      if (MARKED.get(b) === key) return;  // unchanged: no write, no layout (no attribute: axe's selectors stay stable)
      this.sizes.delete(b);
      MARKED.set(b, key);
      chip.lastElementChild.dataset.n = String(row.present);
      waiting.lastElementChild.dataset.n = String(row.waiting);
      blocked.lastElementChild.dataset.n = String(row.blocked);
      show(chip.firstElementChild, !short);
      show(chip.children[2], named);
      show(chip.lastElementChild, !compact && (d.count || wide));  // the overview counts when wide (the floor chips)
      show(waiting, !compact && row.waiting > 0);
      show(blocked, !compact && row.blocked > 0);
      b.setAttribute("aria-label", `${MARK[l]} ${row.level.toUpperCase()}: ${row.present} here, ${row.waiting} waiting for you,`
        + ` ${row.blocked} blocked`);
    });
  }

  /** detail() at this stop and zoom. */
  tiers() {
    return detail(this.stop.kind, this.zm.s);
  }

  compact() {
    return this.h < COMPACT;
  }

  /** The focused level: the floor stop's, the agent stop's agent's; none at the building stop and in 2D. */
  focus() {
    const { kind, idx } = this.stop;
    return this.tier === "2d" ? null : kind === "floor" ? idx : kind === "agent" ? this.levelOf(idx) : null;
  }

  /** An agent tag's parts as relabel() wants, the stop names and the room allows: compact or small leave the pip (and,
   *  but compact, the icon). */
  tag(b, compact, small, named, worded) {
    const [icon, busy] = this.want.get(b) || [false, false];
    const [, badge, name, chip] = b.children;
    show(badge, icon && !compact);
    show(name, named && !compact && !small);
    show(chip, named && busy && !compact && !small && worded);  // the state word: floor, agent
    const bubble = badge.querySelector("[data-bubble]");
    if (bubble) show(bubble, !(named && busy && !small && worded));
  }

  /** Agent i's level: its foot's, rounded. */
  levelOf(i) {
    return Math.max(0, Math.min(LEVEL.length - 1, Math.round(this.feet[i] / LEVEL_H)));
  }

  /** Unzoomed CSS px per unit across the screen and per world-vertical unit (the drawn camera's P[0], P[5] x up; 2D's fit). */
  scales() {
    if (this.tier === "2d" || this.firstFrameMs === null) return [this.fit[0], -this.fit[2]];
    const v = this.cam;
    return [v[16] * this.w / 2, v[21] * v[5] * this.h / 2];
  }

  /** The anchors ([x, y, visible], unzoomed stage px, ANCHOR order) through V, then the labels placed (the header's). */
  place(anchors) {
    if (anchors !== this.anchors) this.anchors.set(anchors);
    show(this.layer, !this.tiles);
    if (this.tiles) return;
    if (this.focus() !== null && AGENT.map((_, i) => this.levelOf(i)).join() !== this.levelsAt) return this.relabel();
    const { s, x: ox, y: oy } = this.zm;
    const [maxX, maxY] = [this.w - this.inset, this.h - this.occl];
    const wide = this.w >= WIDE;
    const compact = this.compact();
    // the focused level: only its station chips and callouts show, its agents are named (at the agent stop, that agent only)
    const focus = this.focus();
    const d = this.tiers();  // what this stop and zoom label (detail())
    const namedOf = (i) => d.tags === "name" || (d.tags === "focus" && (this.tier === "2d"
      || (this.stop.kind === "floor" ? this.levelOf(i) === focus : this.stop.kind === "agent" && i === this.stop.idx)));
    // the overview: an agent neither waiting for the owner nor blocked keeps its button with no visible part
    const quiet = (i) => d.tags === "alert" && !ALERT_STATES.includes((this.data.agents.get(AGENT[i]) || {}).state);
    const cutY = this.tier === "2d" ? null : this.clipNow;
    const above = (y) => cutY !== null && y > cutY + 1e-3;  // an anchor the cut removes
    const [a, v] = [this.anchors, this.vis];
    const inside = (x, y) => x >= 0 && x <= maxX && y >= 0 && y <= maxY;
    // an anchor's world height (ANCHOR order): above the cut it is off for up()'s hit test as for the labels
    const high = (i) => (i < ANCHOR.stations ? this.feet[i] + 2.05 : i < ANCHOR.levels ? STATIONS[i - ANCHOR.stations].anchor[1]
      : i < ANCHOR.runs ? (i - ANCHOR.levels) * LEVEL_H + 0.5 : i < ANCHOR.callouts ? B.roof_y + 0.6
        : this.feet[i - ANCHOR.callouts] + 2.6);
    const cv = this.cam;  // px per world-vertical unit of the drawn camera (0 before its first frame, and in 2D)
    const lp = this.tier === "2d" ? 0 : cv[21] * cv[5] * this.h / 2;
    const up = (h) => (lp ? this.rise[Math.max(0, Math.min(LEVEL.length - 1, Math.floor((h + 0.3) / LEVEL_H)))] * lp : 0);
    for (let i = 0; i < ANCHOR.count; i += 1) {
      this.offs[i] = -up(high(i));
      const [x, y] = [s * a[3 * i] + ox, s * (a[3 * i + 1] + this.offs[i]) + oy];
      v.set([x, y, a[3 * i + 2] > 0 && inside(x, y) && !above(high(i)) ? 1 : 0], 3 * i);
    }
    const at = (i) => [v[3 * i], v[3 * i + 1], v[3 * i + 2] > 0];
    const rows = ((this.data.stations.get("dag_board") || {}).detail || {}).runs || [];
    // a label: its element, whether its anchor shows, and its box ({l, t, w, h}, stage px; {ex, ey} from the element's
    // top-left) from its measured size [W, H, C: its row's height]
    const label = (el, on, fit, extra = {}) => ({ el, on, fit, ...extra });
    const marks = this.marksEl.map((el, k) => {
      const l = LEVEL.length - 1 - k;
      let [x, y, on] = at(ANCHOR.levels + l);
      // the floor stop frames the plate: a level's mark beside it stays at the stage's edge, on its level's height
      if (!on && this.stop.kind === "floor" && this.tier !== "2d" && y >= 0 && y <= maxY) {
        [x, on] = [Math.min(Math.max(x, 0), maxX), true];
      }
      return label(el, on && !above(l * LEVEL_H + 0.5), ([W, H, C]) => ({ l: wide || compact ? x - W : x, t: y - C / 2, w: W,
        h: C, ex: 0, ey: (H - C) / 2 }));
    });
    const [dx, dy] = this.datum();  // "±0.00" above the datum's right end
    const [vdx, vdy] = [s * dx + ox, s * dy + oy];
    const datum = label(this.datumEl, d.datum && !compact && inside(vdx, vdy), ([W, H]) => ({ l: vdx - W, t: vdy - H, w: W,
      h: H, ex: 0, ey: 0 }), { fixed: true });
    const agents = this.agentsEl.map((el, i) => {
      const [x, y, on] = at(ANCHOR.agents + i);
      const named = namedOf(i);
      const parts = `${named} ${d.tags}`;
      if (MARKED.get(el) !== parts) {
        MARKED.set(el, parts);
        this.sizes.delete(el);
      }
      this.tag(el, compact, false, named, d.tags === "focus");
      // the floor and agent stops tag their level's agents only: another level's drawn agent keeps its button, untagged
      return label(el, on, ([W, H, C]) => ({ l: x - PIP / 2, t: y - C / 2, w: W - TAG_PAD - 6, h: C, ex: TAG_PAD,
        ey: (H - C) / 2 }), { keep: true, rows: (named || Boolean(BUBBLE[(this.data.agents.get(AGENT[i]) || {}).state]))
        && !compact, agent: true, named, self: i, fig: on,
        ghost: (focus !== null && this.levelOf(i) !== focus) || quiet(i) });
    });
    // each drawn agent's figure, from under its pip (the anchor is the foot + 2.05 u) to its foot, 0.76 u wide
    const [px, py] = this.scales().map((k) => k * s);
    const figures = agents.filter((it) => it.fig).map((it) => {
      const [x, y] = at(ANCHOR.agents + it.self);
      return [x - 0.38 * px, y + 0.55 * py, x + 0.38 * px, y + 2.05 * py, it.self];
    });
    // a callout over its agent's pip (the tag is placed first), the leader its tail; moved, the leader reaches back
    const callouts = this.callouts.map((el, k) => {
      const i = this.calloutFor ? this.calloutFor[k] : undefined;
      const on = i !== undefined && !compact && at(ANCHOR.agents + i)[2] && at(ANCHOR.callouts + i)[2]
        && (focus === null || this.levelOf(i) === focus);
      return label(el, on, ([W, H]) => {
        const p = agents[i].at || { l: 0, t: 0 };
        return { l: p.l + PIP / 2 - 9, t: p.t - H - 6, w: W, h: H, ex: 0, ey: 0 };
      }, { rows: true });
    });
    const runs = this.runs.map((el, k) => {
      const [x, y, on] = at(ANCHOR.runs + k);
      const yy = y - (wide ? 20 * k : 0);
      return label(el, on && d.runs && !compact && Boolean(rows[k]), ([W, H]) => ({ l: x - W / 2, t: yy - H, w: W, h: H, ex: 0,
        ey: 0 }));
    });
    const [cx, cy, con] = at(ANCHOR.runs + ARENA.run_slots - 1);  // "+n" beside the last run string
    runs.push(label(this.runsMore, con && d.runs && !compact && rows.length > ARENA.run_slots, ([W, H]) => (wide
      ? { l: cx - W / 2, t: cy - 20 * ARENA.run_slots - H, w: W, h: H, ex: 0, ey: 0 }
      : { l: cx + 12, t: cy - H, w: W, h: H, ex: 0, ey: 0 })));
    const stations = this.stationsEl.map((el, i) => {
      const [x, y, on] = at(ANCHOR.stations + i);
      const { level, anchor } = STATIONS[i];
      const room = (level + 1) * LEVEL_H - anchor[1];  // to its level's ceiling over the anchor (the ledger's is above: none)
      return label(el, on, ([W, H, C]) => ({ l: x - W / 2, t: y - C / 2, w: W, h: C, ex: 0,
        ey: (H - C) / 2 }), { chipOnly: true, station: true,
        none: compact || d.stations === "none" || (focus !== null && level !== focus),
        top: room > 0 ? y - room * py : -1e9 });
    });
    const all = [...marks, datum, ...agents, ...callouts, ...runs, ...stations];
    // sizes are measured once per text (relabel, marks, resize, a font forget them), all shown then read: a steady frame
    // does no layout; an agent's 4th is its pip and badge
    for (const it of all) if (it.on && !this.sizes.has(it.el)) show(it.el, true);
    for (const it of all) {
      if (!it.on) continue;
      if (!this.sizes.has(it.el)) {
        const { el } = it;
        const [w, h] = [(e) => e.getBoundingClientRect().width, (e) => e.getBoundingClientRect().height];  // unrounded:
        const kids = [...el.children].filter((c) => c.style.display !== "none");  // a placed box is the drawn one
        const tall = kids.length ? Math.max(...kids.map(h)) : h(el);
        const [dot, badge] = el.children;
        const pip = it.agent ? w(dot) + (badge.style.display === "none" ? 0 : 3 + w(badge)) : 0;
        this.sizes.set(el, [w(el), h(el), tall || h(el), pip]);
      }
      it.size = this.sizes.get(it.el);
    }
    // the placed boxes [l, t, r, b], the figures first ([..., agent]): g ignores its agent's (g.self), or all when g.loose
    const placed = [...figures];
    const hits = (l, g) => placed.filter((b) => (b[4] === undefined || (b[4] !== g.self && !g.loose))
      && l < b[2] - OVERLAP_PX && l + g.w > b[0] + OVERLAP_PX && g.t < b[3] - OVERLAP_PX && g.t + g.h > b[1] + OVERLAP_PX);
    const slot = (g) => {  // the nearest free left on g's row, or null
      const hi = maxX - g.w;
      if (g.t < 0 || g.t + g.h > maxY || hi < 0) return null;
      let [right, left] = [null, null];
      for (let l = Math.max(g.l, 0); l <= hi;) {
        const hit = hits(l, g);
        if (!hit.length) {
          right = l;
          break;
        }
        l = Math.max(...hit.map((b) => b[2])) + GAP_PX;
      }
      for (let l = Math.min(g.l, hi); l >= 0;) {
        const hit = hits(l, g);
        if (!hit.length) {
          left = l;
          break;
        }
        l = Math.min(...hit.map((b) => b[0])) - GAP_PX - g.w;
      }
      if (right === null || left === null) return right ?? left;
      return Math.abs(left - g.l) < Math.abs(right - g.l) ? left : right;  // the nearer side; the right on a tie
    };
    const nearRow = (g0) => {  // the nearest row above or below with room
      for (let k = 1; k <= 6; k += 1) {
        const g = { ...g0, t: g0.t + Math.ceil(k / 2) * (g0.h + GAP_PX) * (k % 2 ? -1 : 1) };
        const l = slot(g);
        if (l !== null) return [g, l];
      }
      return [g0, null];
    };
    /** Where label `it` goes from box g: [g, l, small], l null when there is no room. */
    const fitted = (it, g) => {
      let l = it.fixed ? g.l : it.none ? null : slot(g);
      if (it.station && l !== null && Math.abs(l - g.l) > 1) {  // the row above (under its ceiling), when nearer
        const up = { ...g, t: g.t - g.h - GAP_PX };
        const lu = up.t < it.top ? null : slot(up);
        if (lu !== null && Math.abs(lu - g.l) + g.h < Math.abs(l - g.l)) [g, l] = [up, lu];
      }
      // a callout (or a named agent's tag) whose row has no room tries the rows above and below it, nearest first
      if (l === null && it.rows) [g, l] = nearRow(g);
      let small = false;
      if (l === null && it.agent && it.rows) {  // then its pip and badge alone (E2E-5)
        small = true;
        g = { ...g, w: it.size[3] };
        l = slot(g);
        if (l === null) [g, l] = nearRow(g);
      }
      return [g, l, small];
    };
    const veil = (it, g, on) => {  // off: the button stays (keys, names) with no visible part, a tap falls to up()
      restyle(it.el, "pointer-events", on ? "auto" : "none");
      restyle(it.el, "z-index", on ? "auto" : "1");  // no visible part, no pointer: it never lies under a shown target
      for (const c of it.el.children) restyle(c, "visibility", on ? "" : "hidden");
      show(it.el, true);
      if (!on) restyle(it.el, "transform", `translate(${g.l - g.ex}px, ${g.t - g.ey}px)`);
    };
    const commit = (it, g, l) => {
      if (it.chipOnly || it.agent) veil(it, g, true);
      show(it.el, true);
      placed.push([l, g.t, l + g.w, g.t + g.h]);
      restyle(it.el, "transform", `translate(${l - g.ex}px, ${g.t - g.ey}px)`);
      it.at = { l, t: g.t, w: g.w, h: g.h };
      it.done = true;
    };
    // a station chip with room within its width on its row (or exactly one or two rows up) takes it before the callouts
    const exact = stations.map((it) => ({ exact: it }));
    for (const entry of [...marks, datum, ...agents, ...runs, ...exact, ...callouts, ...stations]) {
      if (entry.exact) {
        const it = entry.exact;
        const g = it.on && !it.none ? it.fit(it.size) : null;
        const l = g && slot(g);
        const free = l !== null && Math.abs(l - g.l) <= g.w ? { ...g, l } : g && [1, 2].map((k) => ({ ...g, t: g.t - k
          * (g.h + GAP_PX) })).find((c) => c.l >= 0 && c.l + c.w <= maxX && c.t >= Math.max(0, it.top) && c.t + c.h <= maxY
          && !hits(c.l, c).length);
        if (free) commit(it, free, free.l);
        continue;
      }
      const it = entry;
      if (it.done) continue;
      if (!it.on) {
        show(it.el, false);
        continue;
      }
      if (it.ghost) {
        veil(it, it.fit(it.size), false);
        continue;
      }
      const g0 = { ...it.fit(it.size), self: it.self };
      let [g, l, small] = fitted(it, g0);
      if (l === null && !it.none) [g, l, small] = fitted(it, { ...g0, loose: true });  // no room clear of the figures
      if (it.agent) this.tag(it.el, compact, small, it.named, d.tags === "focus");
      if (l === null && it.keep) {  // an agent's tag is never hidden by a collision: clamped
        g = { ...g, t: Math.max(0, Math.min(g.t, maxY - g.h)), loose: true };
        l = slot(g) ?? Math.max(0, Math.min(g.l, maxX - g.w));
      }
      if (l !== null) {
        commit(it, g, l);
        continue;
      }
      if (it.chipOnly) {  // no room: the chip goes, the button stays
        veil(it, g, false);
        continue;
      }
      show(it.el, false);
      it.on = false;
    }
    callouts.forEach((c, k) => {  // the leader: from the agent's pip to the callout's nearer edge, under the pip's x if it can
      const i = this.calloutFor ? this.calloutFor[k] : undefined;
      const [dot, box] = [i === undefined ? null : agents[i].at, c.at];
      const on = c.on && Boolean(dot);
      show(c.el, on);
      show(this.leaders[k], on);
      if (!on) return;
      const [x0, y0] = [dot.l + PIP / 2, dot.t + dot.h / 2];
      const [x1, y1] = [Math.min(Math.max(x0, box.l + 4), box.l + box.w - 4), box.t + box.h <= y0 ? box.t + box.h : box.t];
      restyle(this.leaders[k], "width", `${Math.hypot(x1 - x0, y1 - y0)}px`);
      restyle(this.leaders[k], "transform", `translate(${x0}px, ${y0}px) rotate(${Math.atan2(y1 - y0, x1 - x0)}rad)`);
    });
  }

  /** Anchors from layout.js alone: the building's front elevation, every agent at its desk. */
  jsAnchors() {
    const [fa, fb, fc, fe] = frontFit(this.w, this.h, this.occl);
    const out = new Float32Array(ANCHOR.count * 3);
    const put = (i, x, y, present = true) => {
      const [px, py] = [fa * x + fb, fc * y + fe];
      out.set([px, py, present && px >= 0 && px <= this.w && py >= 0 && py <= this.h - this.occl ? 1 : 0], 3 * i);
    };
    const rows = ((this.data.stations.get("dag_board") || {}).detail || {}).runs || [];
    DESKS.forEach(({ pos: [x, y] }, i) => {
      put(ANCHOR.agents + i, x, y + 2.05);
      put(ANCHOR.callouts + i, x + 0.8, y + 2.6);
    });
    STATIONS.forEach(({ anchor: [x, y] }, i) => put(ANCHOR.stations + i, x, y));
    LEVEL.forEach((_, l) => put(ANCHOR.levels + l, B.mark_x, l * LEVEL_H + 0.5));
    [0, 1, 2].forEach((k) => put(ANCHOR.runs + k, B.dims.x + B.dims.step * k, B.roof_y + 0.6, Boolean(rows[k])));
    return out;
  }

  levels() {
    if (this.engine) {
      return [...LEVEL].reverse().map((level) => {
        const o = 3 * LEVEL.indexOf(level);
        return { level, present: this.levelCounts[o], waiting: this.levelCounts[o + 1], blocked: this.levelCounts[o + 2] };
      });
    }
    // no engine: each agent sits at its home desk
    return [...LEVEL].reverse().map((level) => {
      const here = DESKS.filter((d) => LEVEL[d.level] === level).map((d) => this.data.agents.get(d.agent));
      return { level, present: here.length, waiting: here.filter((p) => p && p.state === "waiting_owner").length,
        blocked: here.filter((p) => p && p.state === "blocked").length };
    });
  }

  // --- the Scene ---------------------------------------------------------------------------------------------------------

  get api() {
    const self = this;
    const live = (fn) => (...args) => (self.disposed ? undefined : fn(...args));
    return Object.freeze({
      get tier() { return self.tier; },
      get degraded() { return self.degraded; },
      setSnapshot: live((snapshot) => {
        const records = self.encoder ? self.encoder.snapshot(snapshot) : null;
        self.data = { at: snapshot.at, agents: new Map(snapshot.agents.map((p) => [p.agent, p])),
          stations: new Map(snapshot.stations.map((s) => [s.station, s])), runs: [...snapshot.runs] };
        self.timeline = null;
        self.pinned = null;
        if (records) {
          self.ingest(records);
          self.anchorAt(snapshot.at);
        }
        self.changed();
      }),
      applyDelta: live((delta) => {
        const records = self.encoder ? self.encoder.delta(delta) : null;
        self.fold(delta);
        if (records) {
          self.ingest(records);
          self.anchorAt(delta.at);
        }
        self.changed();
      }),
      setTimeline: live((timeline) => {
        self.timeline = timeline;
        self.restart();
        self.replayTo(0);
        self.pinned = 0;
        self.changed();
      }),
      setTime: live((tMs) => {
        if (tMs === null) {
          if (self.pinned !== null) [self.aLast, self.pLast] = [self.pinned, performance.now()];
          self.pinned = null;
        } else {
          if (!Number.isFinite(tMs)) throw new TypeError("setTime takes null or a number of ms");
          if (self.timeline) self.replayTo(tMs);
          self.pinned = tMs;
          if (self.timeline) self.changed();
        }
        self.wake(ALL);
      }),
      setStop: live((kind, id = null) => {
        const k = STOPS.indexOf(kind);
        const ids = kind === "floor" ? LEVEL : kind === "agent" ? AGENT : null;
        const idx = ids ? ids.indexOf(id) : 0;
        if (k < 0 || idx < 0) throw new TypeError(`unknown stop: ${String(kind).slice(0, 20)} ${String(id).slice(0, 40)}`);
        const same = self.stop.kind === kind && self.stop.idx === idx && self.orbit === 0;  // no move, so no cut
        self.stop = { kind, id: ids ? id : null, idx };
        self.orbit = 0;
        if (kind !== "building") self.hover(-1, self.hoverBy);  // a stop's cut replaces the hover's lift
        if (!same || self.zm.s !== 1) self.cut();  // from the drawn view, so before the lens resets
        self.zm = { s: 1, x: 0, y: 0 };  // a stop change is a camera move: the lens resets
        self.setFit(self.fit);
        if (self.engine) {
          self.engine.stop(k, idx);
          self.engine.orbit(0);
        }
        self.relabel();
        self.wake(ALL);
      }),
      setRoster: live((tiles) => {
        if (tiles !== null && !(Array.isArray(tiles) && tiles.every((t) => AGENT.includes(t.agent) && t.rect
          && ["x", "y", "width", "height"].every((key) => Number.isFinite(t.rect[key]))))) {
          throw new TypeError("setRoster takes null or [{agent, rect: {x, y, width, height}}]");
        }
        // the low and 2d tiers draw no 3D figure in a tile (AGENT_STUDIO.md section 8): S4 shows its glyphs there
        self.roster = tiles && (self.tier === "high" || self.tier === "medium")
          ? tiles.map((t) => ({ a: AGENT.indexOf(t.agent), rect: t.rect })) : null;
        self.tiles = Boolean(tiles);
        show(self.layer, !self.tiles);
        if (page.canvas && page.canvas.parentNode === self.root) {
          css(page.canvas, { background: self.tiles ? "none" : GROUND });
        }
        self.wake(ALL);
      }),
      setStale: live((flag) => {
        self.stale = Boolean(flag);
        self.frozen = self.stale ? self.now() : null;
        const filter = self.stale ? "saturate(.4)" : "none";
        css(self.flat.el, { filter });
        if (page.canvas && page.canvas.parentNode === self.root) css(page.canvas, { filter });
        self.wake(ALL);
      }),
      setZoom: live((scale, cx, cy) => {
        if (![scale, cx, cy].every(Number.isFinite)) throw new TypeError("setZoom takes a scale and a stage point, all finite");
        self.zoomAt(scale, cx, cy);
      }),
      panBy: live((dx, dy) => {
        if (![dx, dy].every(Number.isFinite)) throw new TypeError("panBy takes finite CSS px");
        if (self.zm.s <= 1) return;
        self.zm = self.clamped(self.zm.s, self.zm.x + dx, self.zm.y + dy);
        self.zoomed();
      }),
      zoom: () => ({ scale: self.zm.s, x: self.zm.x, y: self.zm.y }),
      levelAt: (x, y) => {  // the level drawn at a stage point (Home's zoom into a floor), or null
        if (![x, y].every(Number.isFinite)) throw new TypeError("levelAt takes a stage point, finite");
        return self.levelAt(x, y);
      },
      setOcclusion: live((px, rightPx = 0) => {
        self.inset = Math.max(0, Math.round(Number(rightPx) || 0));
        self.occl = Math.max(0, Math.round(Number(px) || 0));
        css(self.banner, { bottom: `${self.occl}px`, right: `${self.inset}px` });
        self.setFit(frontFit(self.w, self.h, self.occl));
        self.view();
      }),
      attach: live((stage) => {
        stage.append(self.root);
        if (self.unthemed) self.retheme();
        self.measure();
        self.view();
      }),
      detach: live(() => self.root.remove()),
      levels: () => self.levels(),
      /** Hover a level (the LEVELS rail's row; null: none): the levels above it lift at the building stop. */
      hoverLevel: live((level) => {
        if (level !== null && !LEVEL.includes(level)) throw new TypeError("hoverLevel takes a level or null");
        self.hover(level === null ? -1 : LEVEL.indexOf(level), "api");
      }),
      info: () => ({ contexts: page.renderer && !page.lost ? 1 : 0, drawCalls: self.drawCalls, triangles: self.triangles,
        tier: self.tier, frames: self.frames, firstFrameMs: self.firstFrameMs,
        zoom: { scale: self.zm.s, x: self.zm.x, y: self.zm.y } }),
      dispose: () => self.dispose(),
    });
  }

  dispose() {
    if (this.disposed) return;
    this.disposed = true;
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = 0;
    if (this.resizer) this.resizer.disconnect();
    for (const off of this.off.splice(0)) off();
    if (this.gl) this.gl.dispose();
    this.gl = null;
    if (page.canvas && page.canvas.parentNode === this.root) page.canvas.remove();
    this.root.remove();
    if (page.live === this) page.live = null;
  }
}
