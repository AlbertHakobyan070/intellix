// studio/scene/scene.js: the studio scene, the entry S1's session and S4's views use (docs/contracts/M7.md section 30.4's
// scene API; docs/CONSOLE_DESIGN.md sections 3 to 8; docs/AGENT_STUDIO.md sections 8 and 10 as its section 16.4 amends
// them; S3).
//
// Contract:
// - createScene(stage, {quality, reducedMotion, signal, onPick, onEvent}) paints the 2D section at once from layout.js
//   (flat.js's elevation, the elevation marks, the stations, each agent's dot and name at its home desk), then loads
//   three's bundle and the engine by dynamic import() and resolves the Scene of section 30.4. The 3D canvas cross-fades in
//   at its first frame after the first snapshot; info().firstFrameMs is performance.now() then (null before, and in 2d).
// - It never rejects for a missing WebGL2 or engine module: the Scene is the 2D tier with the reason in .degraded
//   (studio_webgl_unavailable: no WebGL2 context or three's bundle did not load; studio_engine_unavailable and
//   studio_engine_error: engine.js's; studio_context_lost: webglcontextlost later), named on a strip in the stage. With the
//   engine the 2D tier places the dots at the engine's anchors under its front-elevation camera (tier 3); without it at
//   their home desks, and stops do not move the 2D view. It rejects with the signal's reason when the signal aborts first;
//   an abort later disposes the Scene. One Scene per page: a second createScene before dispose() throws.
// - Tiers (AGENT_STUDIO.md section 8): quality "auto" starts low under reduced motion, medium when hardwareConcurrency or
//   deviceMemory is at most 4, else high, and 2d without WebGL2; it steps down one tier (never to 2d) when the p90 of the
//   scene's own work per frame over the first second of 3D frames is above 24 ms. The first 3D frame (three's shader
//   compiles) is left out and the p90 waits for 20 frames, so a still scene is not stepped down by its first frame. Any
//   other quality is the caller's.
// - setStop moves the drawn camera over 550 ms (--t-slow, --ease-io), the labels with it; under reduced motion and at the
//   low tier the camera cuts and the canvas dips in opacity for 140 ms (CONSOLE_DESIGN.md sections 4.4 and 7). Only the
//   drawing is blended: the engine's frame stays a pure function of its inputs.
// - One WebGL2 context per page: one canvas and one WebGLRenderer, made by the first 3D scene and kept for the next ones,
//   reused across stops, the roster's scissored viewports, theme changes and attach/detach. dispose() frees the scene's
//   geometries, materials, the renderer's lists and every listener, and keeps the context (a lost one is replaced).
// - The frame is the engine's: a pure function of the records (encode.js), the view, stop, orbit and motion settings and
//   t. Time comes only from setTime: null is the live clock of section 30.4 (t = a_last + (performance.now() - p_last),
//   re-anchored at each snapshot and delta to max(t, its at_ms)); a number is replay's ms after the timeline's start. No
//   Date, no Math.random. A frame runs after a change and while eng_step's bit 31 is set, at most 30 fps while only bit
//   30's looping motion runs or at the low tier, and never while the page is hidden, after Telegram's deactivated until
//   activated, while stale (motion frozen at its instant, the canvas at saturate(.4)), or detached.
// - Every word is DOM text set by textContent; positions go through CSSOM. The canvas and the SVG are aria-hidden; each
//   agent, station and elevation mark is a button with an accessible name and a target of at least 44 px (onPick); a tap
//   elsewhere picks the nearest anchor within 28 px, with no raycast; a horizontal drag at the floor and agent stops
//   orbits (eng_orbit) and is never a tap. Callouts (section 4.7): at most 3 below 980 px and 6 at or above, in the order
//   waiting_owner, blocked, the focused agent, then working by since; the note cut to 60 characters below 980 px, the
//   title when the note is None. Each agent's button shows section 3.4's state icon at every stop (a retrying or degraded
//   flag's when the state has none; a "…" beside a thinking agent's); station tags carry section 4.2's words (the clock's
//   p50-p80 band and "+ your approval", the vault's evidence count) and a degraded station's triangle-alert; "+n" marks
//   the runs past the three slots, a run's steps past 64 and the kernels past 16 (section 30.4); "±0.00" labels the datum.
// - Zoom is a view transform applied here, after the engine (its frames, ABI and golden are untouched): a point p in CSS px
//   as the engine's anchors give it is shown at V(p) = s * p + o, s in [1, 4], o inside [w (1 - s), 0] x [h (1 - s), 0].
//   setZoom(scale, cx, cy) keeps the content under (cx, cy) under it, panBy(dx, dy) moves o above 1x, zoom() reads
//   {scale, x, y}, and setStop resets it. 3D takes the equivalent NDC transform on the projection (orthographic: exact), 2D
//   composes V into the elevation's fit, and every anchor, label and hit target follows V. An anchor outside the visible
//   stage (less setOcclusion's bottom and right insets) is hidden.
// - Labels are placed in priority order: the level marks, the agents' tags, the callouts, the run strings, then the station
//   chips. A later label never covers an earlier one: it moves along its own row (to the right, then the left) to the nearest
//   free place, or is hidden when there is none (a station chip keeps its button and accessible name; a callout tries the
//   rows above and below its own first, since section 4.7 shows its callouts); a label is never cut by the stage's edge or
//   the insets. An agent's tag is never hidden by a collision.
// - Colours come from the theme's tokens (abi.js's PALETTE), read at start and on each data-theme change, applied in place.
//   A theme without the scene's own tokens (the kit's, Noetrix's) takes --poche from --line, --lamp from --status-warning
//   and --screen from --accent (CSS var() fallbacks). The sky is a CSS gradient on the stage.

import { AGENT, ANCHOR, ARENA, EVENT, LEVEL, OUT, PALETTE, STATION, TIER } from "../engine/abi.js";
import { BUILDING as B, DESKS, LEVEL_H, STATIONS } from "../engine/layout.js";
import { Encoder, timeMs } from "../engine/encode.js";
import { createFlat, fromCamera, frontFit } from "./flat.js";
import { createGl } from "./gl.js";

const QUALITY = ["auto", ...TIER];
const STOPS = ["building", "floor", "agent"];
const WEBGL = "studio_webgl_unavailable";
const LOST = "studio_context_lost";
const ERROR = "studio_engine_error";
const WIDE = 980;                                                     // CONSOLE_DESIGN.md section 5: the phone layout below
const HIT_PX = 28;
const DRAG_PX = 8;
const ZOOM_MAX = 4;
const GAP_PX = 2;                                                    // between two labels a moved one is put clear of
const OVERLAP_PX = 1;                                                // an intersection above this is a collision
const STEP_P90_MS = 24;
const MIN_SAMPLE = 20;                                               // frames before the step-down's p90 is read
const ORBIT_MRAD = 436;                                              // 25 degrees; the engine clamps it as well
const MRAD_PER_PX = 3;
const FADE_MS = 300;
const MOVE_MS = 550;                                                 // --t-slow: a move between stops (section 4.4)
const DIP_MS = 140;                                                  // --t-fast: the opacity dip that marks a cut
const [MATRICES, ANCHORS, CAMERA, LIGHTS, EVENTS] = [1, 2, 4, 8, 16];
const ALL = MATRICES | ANCHORS | CAMERA | LIGHTS;
const LOOPING = 1 << 30;
const NAME = AGENT.map((a) => a[0].toUpperCase() + a.slice(1).replace("_", " "));
const MARK = ["±0", "+1", "+2", "+3", "+4", "R"];
const ICON = { door: "mail", dag_board: "workflow", vault: "layers", window: "telescope", kernels: "cpu", ledger: "gauge",
  clock: "timer", outbox: "share-2", owner: "user" };
const ALERT = "triangle-alert";                                      // a degraded station's badge (section 4.2)
// section 3.4's state icons, and the flags' when the state has none
const STATE_ICON = { waiting_owner: "bell", blocked: "circle-x", paused: "pause", thinking: "brain", queued: "hourglass",
  done: "circle-check" };
const FLAG_ICON = { retrying: "rotate-ccw", degraded: ALERT, provider_degraded: ALERT };
const WORD = { waiting_owner: "needs you", handing_off: "handing off" };
const FALLBACK = { "--poche": "--line", "--lamp": "--status-warning", "--screen": "--accent" };
const DATUM = [B.dims.x + 2 * B.dims.step + 0.4, 0, B.depth];         // the datum line's right end (section 3.1)

const page = { canvas: null, renderer: null, lost: false, engine: null, live: null };

const ABS = { position: "absolute", left: "0", top: "0" };
const BUTTON = { ...ABS, display: "flex", "align-items": "center", gap: "4px", "min-width": "44px", "min-height": "44px",
  padding: "0", margin: "0", border: "0", background: "transparent", color: "var(--ink)", cursor: "pointer",
  "pointer-events": "auto", "white-space": "nowrap", font: "inherit", "touch-action": "manipulation" };
const CHIP = { background: "var(--panel)", color: "var(--ink)", border: "1px solid var(--line)", "border-radius": "3px",
  padding: "1px 6px", "font-size": "13px", "line-height": "18px", "box-shadow": "var(--shadow)" };
const MONO = { "font-family": "var(--mono)", "font-variant-numeric": "tabular-nums" };

function css(el, props) {
  for (const [key, value] of Object.entries(props)) el.style.setProperty(key, value);
  return el;
}

const DISPLAY = new WeakMap();                                       // the display each element was made with, which show() restores

function make(tag, props = {}, text = null) {
  const el = css(document.createElement(tag), props);
  DISPLAY.set(el, props.display ?? "");
  if (text !== null) el.textContent = text;
  return el;
}

function show(el, on) {
  el.style.setProperty("display", on ? DISPLAY.get(el) ?? "" : "none");
}

const why = (err) => `${err && err.name}: ${err && err.message}`.slice(0, 200);
const cut = (text, n) => (text.length > n ? text.slice(0, n - 1) + "…" : text);
const mins = (s) => Math.max(1, Math.round(s / 60));
const band = (p50, p80) => (p50 == null || p80 == null ? "" : `~${mins(p50)}–${mins(p80)} min`);
const ease = (k) => (k < 0.5 ? 4 * k ** 3 : 1 - (2 - 2 * k) ** 3 / 2);           // --ease-io, cubic-bezier(.65,0,.35,1)

function glyph(name) {                                               // the kit's icon, rendered by UI.init into this span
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
    this.anchors = new Float32Array(ANCHOR.count * 3);                // the engine's anchors, in the unzoomed stage's px
    this.vis = new Float32Array(ANCHOR.count * 3);                    // the same through V, with the visible flag
    this.zm = { s: 1, x: 0, y: 0 };                                   // the zoom: V(p) = s * p + (x, y)
    this.inset = 0;                                                   // the right inset (the phone's floor rail), CSS px
    this.zcam = new Float32Array(32);
    this.sizes = new Map();                                           // each label's measured [width, height, chip height]
    this.cam = new Float32Array(32);                               // the camera gl.js drew last: view, then projection
    this.glide = null;                                                // a move between stops: {from, anchors, start}
    this.fit = [1, 0, -1, 0];                                         // the 2D elevation's fit
    this.levelCounts = new Float32Array(3 * LEVEL.length);
    this.off = [];
    this.tick = (stamp) => this.frame(stamp);

    this.root = make("div", { position: "relative", width: "100%", height: "100%", overflow: "hidden",
      background: "linear-gradient(var(--sky-top, var(--ground)), var(--sky-bottom, var(--panel)))",
      "touch-action": "pan-y pinch-zoom", "user-select": "none", "-webkit-user-select": "none" });
    this.root.dataset.studio = "";
    this.flat = createFlat();
    css(this.flat.el, { transition: `opacity ${reduced ? 0 : FADE_MS}ms, visibility 0s` });
    this.layer = make("div", { ...ABS, width: "100%", height: "100%", "pointer-events": "none", ...MONO, "font-size": "12px" });
    this.banner = make("p", { ...ABS, margin: "6px", ...CHIP, "border-color": "var(--status-serious)" });
    this.banner.dataset.degraded = "";
    this.banner.setAttribute("role", "status");
    show(this.banner, false);
    this.probe = make("span");
    this.probe.hidden = true;
    this.labels();
    this.root.append(this.flat.el, this.layer, this.banner, this.probe);
    stage.append(this.root);
    if (window.UI && typeof window.UI.init === "function") window.UI.init(this.layer);      // the kit's icons
    this.measure();
    this.relabel();
    this.place(this.jsAnchors());

    if (document.fonts && document.fonts.ready) {                    // a late font changes the labels' widths
      document.fonts.ready.then(() => {
        if (this.disposed) return;
        this.sizes.clear();
        this.place(this.anchors);
      });
    }
    this.resizer = new ResizeObserver(() => this.resize());
    this.resizer.observe(this.root);
    this.listen(document, "visibilitychange", () => this.wake(ALL));
    this.listen(this.root, "pointerdown", (e) => this.down(e));
    this.listen(this.root, "pointermove", (e) => this.move(e));
    this.listen(this.root, "pointerup", (e) => this.up(e));
    this.listen(this.root, "pointercancel", () => { this.drag = null; });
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
    this.gl = createGl(three, page.renderer, this.tier);
    this.gl.size(this.w, this.h);
    this.gl.stations(this.data.stations);
    const canvas = css(page.canvas, { ...ABS, width: "100%", height: "100%", display: "block", opacity: "0",
      filter: "none", transition: `opacity ${this.reduced ? 0 : FADE_MS}ms` });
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

  /** The 2D tier, with `code` named (null: the caller's choice). The engine, when it runs, draws its front elevation. */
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
    this.palette = PALETTE.map((token) => {
      const value = FALLBACK[token] ? `var(${token}, var(${FALLBACK[token]}))` : `var(${token})`;
      this.probe.style.setProperty("color", value);
      return new this.three.Color().setStyle(getComputedStyle(this.probe).color);
    });
    this.gl.theme(this.palette);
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

  changed() {
    this.hasData = true;
    this.flat.setLedger(this.data.stations.get("ledger"));
    if (this.gl) this.gl.stations(this.data.stations);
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
    const cap = this.tier === "low" || (this.looping && !this.glide) ? 1000 / 30 : 0;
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
      if (dirty & CAMERA) anchors = this.drawn(out, anchors, stamp);
      this.gl.frame(out, dirty, this.zoomCam());
      ({ calls: this.drawCalls, triangles: this.triangles } = this.gl.render(this.roster));
    }
    if (dirty & LIGHTS) {
      this.levelCounts.set(out.subarray(OUT.levels, OUT.levels + 3 * LEVEL.length));
      this.marks();                                                   // before the placing: a mark's "blocked" chip is its width
    }
    if (dirty & (ANCHORS | LIGHTS)) this.place(anchors);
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
    if (bits >>> 31 || this.glide) this.raf = requestAnimationFrame(this.tick);
    if (this.onEvent) for (const move of moves) this.onEvent(move);
  }

  /** The camera gl.js draws, kept in this.cam, and the anchors the labels take. The engine's own, except during a move
   *  between stops (section 4.4): eased from where the last frame drew it over 550 ms, the labels with it. The engine's frame
   *  stays a pure function of its inputs; only what is drawn is blended. */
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
    this.cam.set(m.from.map((v, i) => v + (cam[i] - v) * e));
    return anchors.map((v, i) => (i % 3 === 2 || !m.anchors[i - (i % 3) + 2] ? v : m.anchors[i] + (v - m.anchors[i]) * e));
  }

  /** setStop's change of view: a 550 ms move, or under reduced motion and at the low tier a cut that the canvas marks with a
   *  140 ms opacity dip (section 4.4; section 7). The 2D tier and a scene not yet drawn in 3D simply cut. */
  cut() {
    if (this.tier === "2d" || !this.gl || this.firstFrameMs === null) return;
    if (this.reduced || this.tier === "low") page.canvas.animate([{ opacity: 1 }, { opacity: 0.6 }, { opacity: 1 }], DIP_MS);
    else if (this.zm.s === 1) this.glide = { from: this.cam.slice(), anchors: this.anchors.slice(), start: null };
    else {                                                            // zoomed: from the view the owner sees (V is reset after)
      this.glide = { from: this.zoomCam().slice(), anchors: this.vis.slice(), start: null };
      this.anchors.set(this.vis);
    }
  }

  /** The first 3D frame cross-fades. Its work holds three's shader compiles, so it is never sampled; the first second of the
   *  later frames (at least MIN_SAMPLE of them) steps an auto tier down when their p90 is too high. */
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

  /** The zoom with o clamped so the view never shows past the unzoomed stage's edges; 1x is the identity. */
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
    this.place(this.anchors);
    // a stale scene's loop is frozen: the zoom redraws the camera once, from the engine's last frame
    if (this.stale && this.gl && this.engine && this.firstFrameMs !== null && !this.disposed) {
      this.gl.frame(this.engine.out(), CAMERA, this.zoomCam());
      this.gl.render(this.roster);
    }
    this.wake(ALL);
  }

  /** The drawn camera with V as an NDC transform on its projection (the camera is orthographic, so w = 1 and it is exact). */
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

  /** The datum's right end in stage px: through the drawn camera in 3D, the elevation's fit in 2D. */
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
    if (this.drag && e.pointerId !== this.drag.id) {                  // a second finger: a pinch, never an orbit nor a tap
      this.drag.multi = true;
      this.drag.moved = true;
      return;
    }
    this.drag = { id: e.pointerId, x: e.clientX, orbit: this.orbit, moved: false, multi: false };
  }

  move(e) {
    const d = this.drag;
    if (!d || e.pointerId !== d.id) return;
    const dx = e.clientX - d.x;
    if (!d.moved && Math.abs(dx) > DRAG_PX) {
      d.moved = true;
      if (this.root.setPointerCapture) this.root.setPointerCapture(e.pointerId);
    }
    if (d.moved && this.stop.kind !== "building" && this.engine && this.zm.s === 1 && !d.multi) {   // above 1x the drag is a pan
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
  }

  pick(kind, id) {
    if (this.onPick) this.onPick({ kind, id });
  }

  // --- labels and callouts (CONSOLE_DESIGN.md section 4.7) ----------------------------------------------------------------

  labels() {
    this.leaders = [];
    this.callouts = [];
    for (let i = 0; i < 6; i += 1) {
      const leader = make("div", { ...ABS, height: "1px", background: "var(--ink-dim)", "transform-origin": "0 0" });
      const callout = make("div", { ...ABS, ...CHIP, "font-family": "var(--sans)", "font-size": "12.5px", "max-width": "220px",
        "white-space": "normal", "border-color": "var(--ink-dim)", "border-radius": "0" });
      callout.dataset.callout = "";
      this.leaders.push(leader);
      this.callouts.push(callout);
    }
    this.runs = [0, 1, 2].map((k) => {
      const el = make("span", { ...ABS, ...CHIP, padding: "0 4px" });
      el.dataset.run = String(k);
      return el;
    });
    this.runsMore = make("span", { ...ABS, ...CHIP, padding: "0 4px" });      // the runs past the three slots ("+n")
    this.runsMore.dataset.run = "more";
    this.datumEl = make("span", { ...ABS, ...MONO, "font-size": "11px", color: "var(--ink-dim)", padding: "0 2px" }, "±0.00");
    this.datumEl.dataset.datum = "";
    this.marksEl = [...LEVEL].reverse().map((level) => {
      const b = make("button", { ...BUTTON, ...MONO, "font-size": "12px", "letter-spacing": "0.04em" });
      b.type = "button";
      b.dataset.level = level;
      b.append(make("span", CHIP), make("span", { ...CHIP, color: "var(--status-critical)" }, "blocked"));
      this.listen(b, "click", () => this.pick("level", level));
      return b;
    });
    this.stationsEl = STATION.map((id) => {
      const b = make("button", BUTTON);
      b.type = "button";
      b.dataset.station = id;
      const text = make("span", { "font-family": "var(--sans)" });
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
      const b = make("button", { ...BUTTON, "padding-left": "10px", "padding-right": "6px" });
      b.type = "button";
      b.dataset.agent = id;
      const dot = make("span", { display: "block", width: "24px", height: "24px", "border-radius": "50%", flex: "none",
        background: `var(--c${i + 1})`, "box-shadow": "0 0 0 1px var(--ink)" });
      dot.dataset.dot = "";
      const badge = make("span", { ...CHIP, display: "inline-flex", "align-items": "center", gap: "2px", padding: "1px 3px" });
      badge.dataset.badge = "";                                       // section 3.4's state icon, at every stop
      const name = make("span", { ...CHIP, "font-family": "var(--sans)" }, NAME[i]);
      name.dataset.name = "";
      const state = make("span", { ...CHIP, color: "var(--ink-dim)" });
      b.append(dot, badge, name, state);
      this.listen(b, "click", () => this.pick("agent", id));
      return b;
    });
    this.layer.append(...this.leaders, ...this.callouts, ...this.runs, this.runsMore, this.datumEl, ...this.marksEl,
      ...this.stationsEl, ...this.agentsEl);
  }

  /** The labels' words and which show: on a change of the data, the stop, the tier or the width class. */
  relabel() {
    this.sizes.clear();
    const wide = this.w >= WIDE;
    const named = this.tier === "2d" || this.stop.kind !== "building";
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
        badge.replaceChildren(...(icon ? [glyphEl, state === "thinking" ? "…" : ""] : []));   // thinking: a "…" (4.5)
        if (icon && window.UI && typeof window.UI.init === "function") window.UI.init(badge);
      }
      show(badge, Boolean(icon));
      show(name, named);
      chip.textContent = word;
      show(chip, named && state !== "idle");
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
      show(text, wide || this.stop.kind !== "building");
      b.lastChild.textContent = `+${more}`;
      show(b.lastChild, more > 0);
    });
    const rows = ((this.data.stations.get("dag_board") || {}).detail || {}).runs || [];
    this.runs.forEach((el, k) => {
      const row = rows[k];
      if (!row) return;
      const steps = row.steps || [];
      const chip = this.data.runs.find((r) => r.tag === row.tag);
      const over = steps.length > ARENA.board_steps ? `+${steps.length - ARENA.board_steps}` : "";   // cut from the board
      const parts = wide ? [row.tag, `${steps.filter((s) => s.state === "done").length}/${steps.length}`,
        chip ? band(chip.eta_p50_s, chip.eta_p80_s) : "", over] : [row.tag, over];
      el.textContent = parts.filter(Boolean).join(" · ");
    });
    this.runsMore.textContent = `+${rows.length - ARENA.run_slots}`;
    // callouts: waiting_owner, blocked, the focused agent, then working by since; at most 3 on a phone, 6 when wide
    const order = [];
    const states = AGENT.map((id) => this.data.agents.get(id));
    const add = (i) => { if (!order.includes(i) && states[i] && states[i].activities && states[i].activities.length) order.push(i); };
    for (const state of ["waiting_owner", "blocked"]) states.forEach((p, i) => { if (p && p.state === state) add(i); });
    if (this.stop.kind === "agent") add(this.stop.idx);
    states.map((p, i) => [p, i]).filter(([p]) => p && p.state === "working").sort(([a], [b]) => timeMs(a.since) - timeMs(b.since))
      .forEach(([, i]) => add(i));
    this.calloutFor = order.slice(0, wide ? 6 : 3);
    this.callouts.forEach((el, k) => {
      const a = this.calloutFor[k];
      if (a === undefined) return;
      const act = states[a].activities[0];
      el.textContent = act.note === null || act.note === undefined ? cut(act.title, wide ? 140 : 60) : cut(act.note, wide ? 140 : 60);
    });
    this.marks();
    this.place(this.anchors);
  }

  marks() {
    const counts = this.levels();
    this.marksEl.forEach((b, k) => {
      const row = counts[k];
      const l = LEVEL.indexOf(row.level);
      const text = `▽ ${MARK[l]} ${row.level.toUpperCase()}`;
      if (b.firstChild.textContent !== text || (b.lastChild.style.display === "none") === row.blocked > 0) this.sizes.delete(b);
      b.firstChild.textContent = text;
      show(b.lastChild, row.blocked > 0);
      b.setAttribute("aria-label", `${row.level.toUpperCase()}, level ${MARK[l]}: ${row.present} here, ${row.waiting} waiting for you,`
        + ` ${row.blocked} blocked`);
    });
  }

  /** The anchors ([x, y, visible] in the unzoomed stage's px, abi.js's ANCHOR order) through V, then every label placed in
   *  priority order (the header's): a later one moves along its own row, to the right and then the left, to the nearest free
   *  place, or is hidden when there is none. A label is never cut by the stage's edge, the bottom inset or the right inset. */
  place(anchors) {
    if (anchors !== this.anchors) this.anchors.set(anchors);
    show(this.layer, !this.tiles);
    if (this.tiles) return;
    const { s, x: ox, y: oy } = this.zm;
    const [maxX, maxY] = [this.w - this.inset, this.h - this.occl];
    const wide = this.w >= WIDE;
    const [a, v] = [this.anchors, this.vis];
    const inside = (x, y) => x >= 0 && x <= maxX && y >= 0 && y <= maxY;
    for (let i = 0; i < ANCHOR.count; i += 1) {
      const [x, y] = [s * a[3 * i] + ox, s * a[3 * i + 1] + oy];
      v.set([x, y, a[3 * i + 2] > 0 && inside(x, y) ? 1 : 0], 3 * i);
    }
    const at = (i) => [v[3 * i], v[3 * i + 1], v[3 * i + 2] > 0];
    const rows = ((this.data.stations.get("dag_board") || {}).detail || {}).runs || [];
    // each label: its element, whether its anchor shows, and its visible box ({l, t, w, h} in stage px, and the offset
    // {ex, ey} of that box from the element's own top-left) from the element's measured size [W, H, C: its chip's height]
    const label = (el, on, fit, extra = {}) => ({ el, on, fit, ...extra });
    const marks = this.marksEl.map((el, k) => {
      const [x, y, on] = at(ANCHOR.levels + LEVEL.length - 1 - k);
      return label(el, on, ([W, H, C]) => ({ l: wide ? x - W : x, t: y - C / 2, w: W, h: C, ex: 0, ey: (H - C) / 2 }));
    });
    const [dx, dy] = this.datum();                                            // "±0.00" above the datum's right end
    const [vdx, vdy] = [s * dx + ox, s * dy + oy];
    const datum = label(this.datumEl, inside(vdx, vdy), ([W, H]) => ({ l: vdx - W, t: vdy - H, w: W, h: H, ex: 0, ey: 0 }),
      { fixed: true });
    const agents = this.agentsEl.map((el, i) => {
      const [x, y, on] = at(ANCHOR.agents + i);
      return label(el, on, ([W, H]) => ({ l: x - 12, t: y - 12, w: W - 16, h: 24, ex: 10, ey: (H - 24) / 2 }), { keep: true });
    });
    const callouts = this.callouts.map((el, k) => {
      const i = this.calloutFor ? this.calloutFor[k] : undefined;
      const [x1, y1, on1] = i === undefined ? [0, 0, false] : at(ANCHOR.callouts + i);
      const on = i !== undefined && at(ANCHOR.agents + i)[2] && on1;
      return label(el, on, ([W, H]) => ({ l: x1, t: y1 - H, w: W, h: H, ex: 0, ey: 0 }), { rows: true });
    });
    const runs = this.runs.map((el, k) => {
      const [x, y, on] = at(ANCHOR.runs + k);
      const yy = y - (wide ? 20 * k : 0);
      return label(el, on && Boolean(rows[k]), ([W, H]) => ({ l: x - W / 2, t: yy - H, w: W, h: H, ex: 0, ey: 0 }));
    });
    const [cx, cy, con] = at(ANCHOR.runs + ARENA.run_slots - 1);                // "+n" beside the last run string
    runs.push(label(this.runsMore, con && rows.length > ARENA.run_slots, ([W, H]) => (wide
      ? { l: cx - W / 2, t: cy - 20 * ARENA.run_slots - H, w: W, h: H, ex: 0, ey: 0 }
      : { l: cx + 12, t: cy - H, w: W, h: H, ex: 0, ey: 0 })));
    const stations = this.stationsEl.map((el, i) => {
      const [x, y, on] = at(ANCHOR.stations + i);
      return label(el, on, ([W, H, C]) => ({ l: x - W / 2, t: y - C / 2, w: W, h: C, ex: 0, ey: (H - C) / 2 }),
        { chipOnly: true });
    });
    const all = [...marks, datum, ...agents, ...callouts, ...runs, ...stations];
    // sizes are measured once per text (relabel, marks and resize forget them): shown, then read together, so a steady frame
    // does no layout
    for (const it of all) if (it.on && !this.sizes.has(it.el)) show(it.el, true);
    for (const it of all) {
      if (!it.on) continue;
      if (!this.sizes.has(it.el)) {
        const { el } = it;
        this.sizes.set(el, [el.offsetWidth, el.offsetHeight, (el.firstElementChild || el).offsetHeight || el.offsetHeight]);
      }
      it.size = this.sizes.get(it.el);
    }
    const placed = [];
    const hits = (l, g) => placed.filter((b) => l < b[2] - OVERLAP_PX && l + g.w > b[0] + OVERLAP_PX
      && g.t < b[3] - OVERLAP_PX && g.t + g.h > b[1] + OVERLAP_PX);
    const slot = (g) => {                                                       // the nearest free left on g's row, or null
      const hi = maxX - g.w;
      if (g.t < 0 || g.t + g.h > maxY || hi < 0) return null;
      for (let l = Math.max(g.l, 0); l <= hi;) {
        const hit = hits(l, g);
        if (!hit.length) return l;
        l = Math.max(...hit.map((b) => b[2])) + GAP_PX;
      }
      for (let l = Math.min(g.l, hi); l >= 0;) {
        const hit = hits(l, g);
        if (!hit.length) return l;
        l = Math.min(...hit.map((b) => b[0])) - GAP_PX - g.w;
      }
      return null;
    };
    for (const it of all) {
      if (!it.on) {
        show(it.el, false);
        continue;
      }
      let g = it.fit(it.size);
      let l = it.fixed ? g.l : slot(g);
      // a callout whose row has no room tries the rows above and below it, nearest first, before it is hidden
      for (let k = 1; l === null && it.rows && k <= 6; k += 1) {
        const dy = Math.ceil(k / 2) * (g.h + GAP_PX) * (k % 2 ? -1 : 1);
        const moved = { ...g, t: g.t + dy };
        l = slot(moved);
        if (l !== null) g = moved;
      }
      if (l === null && it.keep) {                                        // an agent's tag is never hidden by a collision: clamped
        g = { ...g, t: Math.max(0, Math.min(g.t, maxY - g.h)) };
        l = slot(g) ?? Math.max(0, Math.min(g.l, maxX - g.w));
      }
      if (it.chipOnly) {                                                  // no room: the chip goes, the button stays (keys, names)
        it.el.style.setProperty("pointer-events", l === null ? "none" : "auto");
        for (const c of it.el.children) c.style.setProperty("visibility", l === null ? "hidden" : "");
        if (l === null) {
          show(it.el, true);
          it.el.style.transform = `translate(${g.l - g.ex}px, ${g.t - g.ey}px)`;
          continue;
        }
      }
      show(it.el, l !== null);
      if (l === null) {
        it.on = false;
        continue;
      }
      placed.push([l, g.t, l + g.w, g.t + g.h]);
      it.el.style.transform = `translate(${l - g.ex}px, ${g.t - g.ey}px)`;
      it.at = { l, t: g.t, w: g.w, h: g.h };
    }
    callouts.forEach((c, k) => {                                                // the leader: from the agent's dot to the callout
      const i = this.calloutFor ? this.calloutFor[k] : undefined;
      const [dot, box] = [i === undefined ? null : agents[i].at, c.at];
      const on = c.on && Boolean(dot);
      show(c.el, on);
      show(this.leaders[k], on);
      if (!on) return;
      const [x0, y0, x1, y1] = [dot.l + 12, dot.t + 12, box.l, box.t + box.h];
      this.leaders[k].style.width = `${Math.hypot(x1 - x0, y1 - y0)}px`;
      this.leaders[k].style.transform = `translate(${x0}px, ${y0}px) rotate(${Math.atan2(y1 - y0, x1 - x0)}rad)`;
    });
  }

  /** Anchors from layout.js alone: the front elevation of the building stop, every agent at its home desk. */
  jsAnchors() {
    const [fa, fb, fc, fe] = frontFit(this.w, this.h, this.occl);
    const out = new Float32Array(ANCHOR.count * 3);
    const put = (i, x, y, present = true) => {
      const [px, py] = [fa * x + fb, fc * y + fe];
      out.set([px, py, present && px >= 0 && px <= this.w && py >= 0 && py <= this.h - this.occl ? 1 : 0], 3 * i);
    };
    const rows = ((this.data.stations.get("dag_board") || {}).detail || {}).runs || [];
    DESKS.forEach(({ pos: [x, y] }, i) => {
      put(ANCHOR.agents + i, x, y + 1.95);
      put(ANCHOR.callouts + i, x + 0.7, y + 2.5);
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
        const same = self.stop.kind === kind && self.stop.idx === idx && self.orbit === 0;     // no move, so no cut
        self.stop = { kind, id: ids ? id : null, idx };
        self.orbit = 0;
        if (!same || self.zm.s !== 1) self.cut();                      // from the drawn view, so before the lens resets
        self.zm = { s: 1, x: 0, y: 0 };                                // a stop change is a camera move: the lens resets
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
      setOcclusion: live((px, rightPx = 0) => {
        self.inset = Math.max(0, Math.round(Number(rightPx) || 0));
        self.occl = Math.max(0, Math.round(Number(px) || 0));
        self.setFit(frontFit(self.w, self.h, self.occl));
        self.view();
      }),
      attach: live((stage) => {
        stage.append(self.root);
        self.measure();
        self.view();
      }),
      detach: live(() => self.root.remove()),
      levels: () => self.levels(),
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
