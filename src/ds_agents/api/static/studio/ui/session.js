// The studio session: one per page (docs/contracts/M7.md section 30.3's 6.2 and 6.5, section 30.4's scene API and live
// clock; CONSOLE_DESIGN.md sections 4.8 and 6; AGENT_STUDIO.md:411; S1). views/home.js owns it; views/run.js's studio tab
// uses the same one with scope {run_id}.
//
//   studioSession() -> Session: the same object until it is disposed, then a new one.
//   Session.open(scope, {signal}) -> Promise<StudioSnapshot>
//     scope {run_id, project}, nulls meaning every run. GET /api/studio, then the stream (live.js). The same scope again
//     keeps what is open; a new one closes the old stream, and its snapshot resets the scene (setSnapshot). The first
//     open also reads Home: GET /api/home, then /api/stream; a later open reads it again only after a refused read (a
//     view's "Try again"). `signal` (the view's) only ends that caller's wait: the
//     session's read goes on for the next view. A refused read rejects with api.js's ApiError (a 401 has called
//     expired() once) and the scope is not kept, so the next open reads again; likewise Home.
//   Session.scope, .snapshot, .home, .homeError, .state
//     the open scope; the current StudioSnapshot (delta.js's applyDelta over each delta); the last HomeView, or the
//     ApiError of a Home read that failed (null otherwise); the studio stream's {state, reason} (stream.js's onState;
//     both null before its first, and again at a new scope).
//   Session.activity: this session's transients, newest first, at most 50 (CONSOLE_DESIGN.md section 5.1's Activity tab).
//   Session.scene, .sceneError: the Scene of section 30.4, or null; and why it is null once it could not load: code
//     "unavailable" with "The studio scene is not available yet" when ../scene/scene.js cannot be imported (section
//     30.3's 6.5: the stage shows that named state, and everything else works); code "client" when createScene itself
//     failed (its error is also thrown from a timer, for the page's error handler).
//   Session.on(fn) -> off: fn(change) on every change; change.kind is "snapshot" or a StudioDelta.kind (with `data`),
//     "home", "state", "scene", or the scene's own "pick" (`pick`: its onPick argument) and "scene_event" (`event`: its
//     onEvent argument, a floor move). A listener that throws does not stop the others; its error is thrown from a timer.
//   Session.mountStage(el, {stop, live = true}) -> release: the one canvas goes to el (createScene there the first time,
//     attach after) at the camera stop {kind: "building" | "floor" | "agent", id}. The release of the latest mount detaches
//     it and starts 120 s (AGENT_STUDIO.md:411), after which both streams close, the scene is disposed and the session
//     ends; a mount within them cancels the timer. A release that is not the latest mount's, or a second one, does nothing.
//     live: false (Run's studio tab, whose replay drives the scene with setTimeline and setTime) hands the scene over: the
//     session gives it no snapshot, delta, time or stale flag until a live mount, which first resets it to the live state
//     (setSnapshot, setStale, setTime). The session's own state follows the stream meanwhile.
//   Session.now(): for Home's own DOM (not the scene): ms since 1970 on the database's clock, or null before the first snapshot.
// A 401 anywhere (auth.js's onExpired) ends the session at once: both streams close, the scene is disposed, and a read
// still on its way is aborted, so nothing is opened or sent after the expired panel (R7-3).
//
// The live clock (section 30.4) belongs to the scene: scene.setTime(null) is live, and the scene anchors its own clock
// at each setSnapshot and applyDelta. This session never passes setTime a number (a number is replay time, ms after a
// timeline's start, sent only after setTimeline); it has no per-frame loop. setSnapshot ends a replay, so every live
// mount and the take-back from a replay send setSnapshot(latest), setStale(flag), setTime(null), in that order. now() and
// anchor() remain only for Home's own DOM (the top bar's clock, ages): a_last + (performance.now() - p_last),
// re-anchored at each frame to the later of itself and the frame's `at`. Stale (CONSOLE_DESIGN.md section 4.8): the state
// "reconnecting" or "offline"; scene.setStale(flag) at each change.
// The scene's options: the appearance's studio_quality (app.js keeps it on <html data-studio-quality>) and
// prefers-reduced-motion.
import { api } from "../../api.js";
import { onExpired } from "../../auth.js";
import { openStream } from "../../stream.js";
import { applyDelta } from "./delta.js";
import { openStudio } from "./live.js";

const RELEASE_MS = 120000;
const ACTIVITY_MAX = 50;
const STALE = ["reconnecting", "offline"];
const SCENE_UNAVAILABLE = "The studio scene is not available yet";

let current = null;
let endCurrent = null;         // the latest session's end: one onExpired listener for the page's life, not one per session
onExpired(() => endCurrent?.());

export function studioSession() {
  if (current === null) current = createSession();
  return current;
}

function surface(error) {
  setTimeout(() => { throw error; }, 0);
}

// The caller's wait for `promise`, ended early when its own `signal` aborts.
function until(promise, signal) {
  if (!signal) return promise;
  return new Promise((resolve, reject) => {
    const stop = () => reject(signal.reason);
    signal.addEventListener("abort", stop, { once: true });
    if (signal.aborted) stop();
    promise.then(resolve, reject).finally(() => signal.removeEventListener("abort", stop));
  });
}

function createSession() {
  const listeners = new Set();
  const ended = new AbortController();  // the session's end: the scene's signal, and its reads'
  let opening = null;            // the open scope's first read
  let generation = 0;            // the open scope's number: a frame of an older one is dropped
  let closeStudio = null;
  let homeStream = null;
  let homeAsked = false;
  let mounted = null;            // the latest mount, {el, stop}, until its release
  let releaseTimer = null;
  let loading = false;
  let anchorAt = null;           // a_last and p_last of the clock Home's own DOM reads (now())
  let anchorPerf = 0;
  let disposed = false;
  let replaying = false;         // a mount with live: false holds the scene, until a live mount takes it back

  const session = {
    scope: null, snapshot: null, home: null, homeError: null, state: { state: null, reason: null }, activity: [],
    scene: null, sceneError: null, open, on, mountStage, now,
  };

  function notify(change) {
    for (const fn of [...listeners]) {
      try { fn(change); } catch (error) { surface(error); }
    }
  }

  function on(fn) {
    listeners.add(fn);
    return () => { listeners.delete(fn); };
  }

  function now() {
    return anchorAt === null ? null : anchorAt + (performance.now() - anchorPerf);
  }

  const stale = () => STALE.includes(session.state.state);

  function anchor(at) {
    const ms = Date.parse(at);
    if (!Number.isFinite(ms)) throw new TypeError(`the studio sent an instant that is not ISO 8601: ${String(at)}`);
    const t = now();
    anchorAt = t === null ? ms : Math.max(t, ms);
    anchorPerf = performance.now();
  }

  function setState(state, reason) {
    const was = stale();
    session.state = { state, reason };
    if (stale() !== was && !replaying) session.scene?.setStale(stale());
    notify({ kind: "state" });
  }

  function remember(transients) {
    const fresh = transients.filter((t) => !session.activity.some((seen) => seen.id === t.id)).reverse();
    if (fresh.length) session.activity = [...fresh, ...session.activity].slice(0, ACTIVITY_MAX);
  }

  function take(mine, kind, data) {
    if (mine !== generation) return;
    if (kind === "snapshot") {
      session.snapshot = data;
      remember(data.transients);
      if (!replaying) session.scene?.setSnapshot(data);
    } else {
      if (session.snapshot === null) throw new Error(`a studio ${kind} delta came before any snapshot`);
      session.snapshot = applyDelta(session.snapshot, data);
      if (data.transient != null) remember([data.transient]);
      if (!replaying) session.scene?.applyDelta(data);
    }
    anchor(data.at);
    notify({ kind, data });
  }

  function setHome(home) {
    session.home = home;
    session.homeError = null;
    notify({ kind: "home" });
  }

  function openHome() {
    if (homeAsked) return;
    homeAsked = true;
    api("GET", "/api/home", { signal: ended.signal }).then((home) => {
      if (disposed) return;
      setHome(home);
      homeStream = openStream({ url: "/api/stream", pollUrl: null, lastId: null, onState() {},
        onEvent: (kind, data) => { if (kind === "home") setHome(data); } });
    }, (error) => {
      if (disposed) return;
      homeAsked = false;
      session.homeError = error;
      notify({ kind: "home" });
    });
  }

  function open(scope, { signal } = {}) {
    if (disposed) return Promise.reject(new Error("this studio session has ended: call studioSession() again"));
    const next = { run_id: scope?.run_id ?? null, project: scope?.project ?? null };
    const kept = session.scope;
    if (opening === null || kept === null || kept.run_id !== next.run_id || kept.project !== next.project) {
      if (closeStudio) closeStudio();
      closeStudio = null;
      const mine = ++generation;
      session.scope = next;
      session.activity = [];
      if (session.state.state !== null) setState(null, null);
      opening = openStudio(next, { signal: ended.signal,
        onEvent: (kind, data) => take(mine, kind, data),
        onState: (state, reason) => { if (mine === generation) setState(state, reason); },
      }).then(({ snapshot, close }) => {
        if (mine !== generation) { close(); return snapshot; }      // a newer scope, or the end of the session
        closeStudio = close;
        take(mine, "snapshot", snapshot);
        return snapshot;
      }, (error) => {
        if (mine === generation) { opening = null; session.scope = null; }
        throw error;
      });
    }
    openHome();                                                   // read once; again only after a refused read
    return until(opening, signal);
  }

  function setStop(stop) {
    session.scene.setStop(stop.kind, stop.id ?? null);
  }

  function fail(error) {
    loading = false;
    session.sceneError = error;
    notify({ kind: "scene" });
  }

  async function load(el) {
    loading = true;
    let mod;
    try {
      mod = await import("../scene/scene.js");
    } catch {
      fail({ code: "unavailable", message: SCENE_UNAVAILABLE });                 // section 30.3's 6.5: a named state
      return;
    }
    if (disposed) return;
    let scene;
    try {
      scene = await mod.createScene(el, {
        quality: document.documentElement.dataset.studioQuality || "auto",
        reducedMotion: matchMedia("(prefers-reduced-motion: reduce)").matches,
        signal: ended.signal,
        onPick: (pick) => notify({ kind: "pick", pick }),
        onEvent: (event) => notify({ kind: "scene_event", event }),
      });
    } catch (error) {
      fail({ code: "client", message: `The studio scene failed to start: ${error.message}` });
      surface(error);
      return;
    }
    loading = false;
    if (disposed) { scene.dispose(); return; }
    session.scene = scene;
    if (mounted === null) scene.detach();
    else {
      if (mounted.el !== el) scene.attach(mounted.el);
      setStop(mounted.stop);
    }
    if (!replaying) live(scene);
    notify({ kind: "scene" });
  }

  // The scene at the live state, in this order: the snapshot (which also ends a replay's timeline), the stale flag, and
  // the scene's own live clock (setTime(null)). A number is never sent: it is replay time only.
  function live(scene) {
    if (session.snapshot !== null) scene.setSnapshot(session.snapshot);
    scene.setStale(stale());
    scene.setTime(null);
  }

  function mountStage(el, { stop, live: driven = true } = {}) {
    if (disposed) throw new Error("this studio session has ended: call studioSession() again");
    clearTimeout(releaseTimer);
    releaseTimer = null;
    const mount = { el, stop: stop ?? { kind: "building" } };
    mounted = mount;
    const taken = replaying && driven;                            // a live mount after a replay's: reset the scene
    replaying = !driven;
    if (session.scene !== null) {
      session.scene.attach(el);
      setStop(mount.stop);
      if (taken) live(session.scene);
    } else if (!loading && session.sceneError === null) {
      load(el);
    }
    return () => release(mount);
  }

  function release(mount) {
    if (mounted !== mount || disposed) return;
    mounted = null;
    session.scene?.detach();
    releaseTimer = setTimeout(dispose, RELEASE_MS);
  }

  function dispose() {
    disposed = true;
    clearTimeout(releaseTimer);
    generation += 1;
    if (closeStudio) closeStudio();
    homeStream?.close();
    ended.abort();
    session.scene?.dispose();
    session.scene = null;
    listeners.clear();
    session.snapshot = null;                                      // a disposed session keeps nothing alive
    session.home = null;
    session.activity = [];
    if (current === session) current = null;
  }

  endCurrent = () => { if (!disposed) dispose(); };
  return session;
}
