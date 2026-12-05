"""The studio engine and scene in a real browser under the real CSP (docs/contracts/M7.md sections 30.2, 30.4 and 30.5's
S3 acceptance; docs/CONSOLE_DESIGN.md sections 4, 7 and 8; ADR-0017's security notes; section 14.1's rules).

The app over fakes serves the real static files with `server.CSP` (tests/ui/conftest.py's `console` and `shell`). S1's
`views/home.js` is not on this package's base, so `#/` is answered by a stand-in from conftest's `views` fixture:

- `ENGINE_HOME` loads `studio/engine/engine.js` alone, feeds the module the first record batch of M7-8's first scenario
  golden (as contracts/golden/studio_engine_frames.v1.json holds it) and paints `wasm` and the frame's FNV-1a 64, or the
  degradation's code, on `#view [data-engine]`.
- `SCENE_HOME` mounts the real `studio/scene/scene.js` on a stage sized as CONSOLE_DESIGN.md section 5.1's (the viewport
  minus the 88 px of the top bar and the KPI strip) and drives it with M7-8's checkpoints, embedded as a JS literal; the
  Scene is `window.__studio`, its picks and events `window.__picks` and `window.__events`. The busiest checkpoint (the
  most non-idle agents and transients over every scenario) is `t2_ab_test`'s fifth.

Init scripts count `WebAssembly.instantiate` calls and the WebGL contexts the page makes (a wrapper of
`HTMLCanvasElement.prototype.getContext`: each canvas that got one), and can refuse WebGL. Nothing reaches the network:
`shell.offline()` holds each test to it, and every test asserts zero CSP violations and console errors.
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import struct
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import pytest

pytest.importorskip("playwright")

from playwright.sync_api import Route  # noqa: E402

from ds_agents.api import server  # noqa: E402
from ds_agents.studio.models import StudioSnapshot  # noqa: E402
from tests.ui.conftest import Console, Shell  # noqa: E402

pytestmark = pytest.mark.ui

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = json.loads((ROOT / "contracts" / "golden" / "studio_engine_frames.v1.json").read_text(encoding="utf-8"))
MODULE = "**/static/studio/vendor/dsa-engine@*/engine.wasm"
THREE = "**/static/studio/vendor/three@*/three.min.js"
KEYWORD = " 'wasm-unsafe-eval'"
AGENTS = ("intake", "planner", "researcher", "data_engineer", "analyst", "reporter", "critic")
NAMES = ("Intake", "Planner", "Researcher", "Data engineer", "Analyst", "Reporter", "Critic")
LEVELS = ("lobby", "drafting", "stacks", "bench", "press", "review")
MARKUP = '<img src=x onerror="window.__xss=1">'


def _checkpoints() -> list[tuple[str, int, dict]]:
    out = []
    for path in sorted((ROOT / "contracts" / "golden").glob("studio_scenario_*.v1.json")):
        golden = json.loads(path.read_text(encoding="utf-8"))
        out += [(golden["name"], i, cp["snapshot"]) for i, cp in enumerate(golden["checkpoints"])]
    return out


CHECKPOINTS = _checkpoints()
BUSIEST = max(CHECKPOINTS, key=lambda c: sum(a["state"] != "idle" for a in c[2]["agents"]) + len(c[2]["transients"]))
QUIET = next(c for c in CHECKPOINTS if c[:2] == ("l3_gate_outbox", 1))          # the analyst idle on BENCH
LOOPING = next(c for c in CHECKPOINTS if c[:2] == ("t2_ab_test", 1))             # a thinking analyst: looping motion only


COUNT = """\
window.__instantiate = 0;
const real = WebAssembly.instantiate;
WebAssembly.instantiate = function (...args) {
  window.__instantiate += 1;
  return real.apply(this, args).then((r) => { window.__wasm = r.instance; return r; });     // read-only: the frame drawn
};
window.__gl = { contexts: 0, refused: 0 };
const getContext = HTMLCanvasElement.prototype.getContext;
const seen = new WeakSet();
HTMLCanvasElement.prototype.getContext = function (type, ...rest) {
  const gl = /webgl/i.test(String(type));
  if (gl && window.__refuseWebgl) { window.__gl.refused += 1; return null; }
  const ctx = getContext.call(this, type, ...rest);
  if (gl && ctx && !seen.has(this)) { seen.add(this); window.__gl.contexts += 1; }
  return ctx;
};
"""

# views/home.js: the engine alone, on the golden's first batch at its first case
ENGINE_HOME = """\
import { h } from "./common.js";
import { loadEngine } from "../studio/engine/engine.js";
const RECORDS = __RECORDS__;
const CASE = __CASE__;
function fnv1a64(data) {
  let hi = 0xcbf29ce4;
  let lo = 0x84222325;
  for (const b of data) {
    lo = (lo ^ b) >>> 0;
    const a = lo * 0x1b3;
    hi = (hi * 0x1b3 + Math.floor(a / 4294967296) + ((lo << 8) >>> 0)) >>> 0;
    lo = a >>> 0;
  }
  return hi.toString(16).padStart(8, "0") + lo.toString(16).padStart(8, "0");
}
export async function mount(el) {
  const box = h("section", "sec", "studio engine");
  box.dataset.view = "home";
  el.append(box);
  const { engine, degraded } = await loadEngine();
  if (engine) {
    engine.init();
    engine.ingest(Int32Array.from(RECORDS));
    engine.view(...CASE.view);
    engine.stop(...CASE.stop);
    engine.orbit(CASE.orbit);
    engine.motion(...CASE.motion);
    engine.step(CASE.t_ms);
    const f = engine.out();
    box.dataset.hash = fnv1a64(new Uint8Array(f.buffer, f.byteOffset, f.byteLength));
  }
  box.dataset.engine = engine && !engine.degraded ? "wasm" : (degraded || engine.degraded).code;
}
"""

# views/home.js: the real scene on a stage of section 5.1's size, driven by M7-8's checkpoints
SCENE_HOME = """\
import { createScene } from "../studio/scene/scene.js";
import * as abi from "../studio/engine/abi.js";
const SNAPS = __SNAPS__;
const o = window.__studioOptions || {};
window.__picks = [];
window.__events = [];
window.__snaps = SNAPS;
window.__make = async (stage, more = {}) => {
  const opts = { ...o, ...more };
  const reducedMotion = opts.reducedMotion ?? matchMedia("(prefers-reduced-motion: reduce)").matches;
  const scene = await createScene(stage, { quality: opts.quality || "auto", reducedMotion,
    onPick: (p) => window.__picks.push(p), onEvent: (e) => window.__events.push(e) });
  scene.setOcclusion(opts.occlusion || 0);
  if (opts.snap !== null) scene.setSnapshot(SNAPS[opts.snap || 0]);
  window.__studio = scene;
  return scene;
};
// the frame the scene drew last, read from the module's memory: each family's instances as [x, y, z, palette slot]
window.__read = (names = null) => {
  const x = window.__wasm.exports;
  const f = new Float32Array(x.memory.buffer, x.eng_out_ptr(), x.eng_out_len());
  const fam = {};
  abi.FAMILY.forEach((d, i) => {
    const n = f[abi.OUT.counts + i];
    if (!n || (names && !names.includes(d.name))) return;
    fam[d.name] = Array.from({ length: n }, (_, k) => [...f.subarray(d.matrices + 16 * k + 12, d.matrices + 16 * k + 15),
      f[d.palette + k]]);
  });
  return { fam, lights: Array.from(f.subarray(abi.OUT.lights, abi.OUT.lights + abi.LEVEL.length)),
           frames: window.__studio.info().frames };
};
// a fixture pair's deltas, each at its delay in ms, while every animation frame for `ms` is sampled
window.__play = (deltas, ms, names) => new Promise((resolve) => {
  const t0 = performance.now();
  const samples = [];
  for (const [after, delta] of deltas) setTimeout(() => window.__studio.applyDelta(delta), after);
  const tick = () => {
    samples.push({ t: performance.now() - t0, ...window.__read(names) });
    if (performance.now() - t0 < ms) requestAnimationFrame(tick); else resolve(samples);
  };
  requestAnimationFrame(tick);
});
window.__three = () => import("../studio/scene/three.js");
// the engine alone, a second instance: a 24 KB snapshot's encode and ingest, then eng_step over its transients
window.__bench = async (heavy, reps, steps) => {
  const { loadEngine } = await import("../studio/engine/engine.js");
  const { Encoder, timeMs } = await import("../studio/engine/encode.js");
  const { engine } = await loadEngine();
  engine.init();
  engine.view(390, 576, 0, 3000);
  engine.motion(0, 0);
  const encoder = new Encoder();
  const [ingest, encodeOnly, step] = [[], [], []];
  for (let i = 0; i < reps; i += 1) {
    const t0 = performance.now();
    const records = encoder.snapshot(heavy);
    const t1 = performance.now();
    if (!engine.ingest(records)) throw new Error("the engine refused the snapshot");
    ingest.push(performance.now() - t0);
    encodeOnly.push(t1 - t0);
  }
  const at = timeMs(heavy.at) - encoder.epoch;
  for (let i = 0; i < steps; i += 1) {
    const t0 = performance.now();
    engine.step(at + 4 * (i % 400));                             // inside the handoffs' 1600 ms: every capsule moves
    step.push(performance.now() - t0);
  }
  const out = engine.out();
  return { ingest, encodeOnly, step, records: encoder.snapshot(heavy).length / abi.RECORD, degraded: engine.degraded,
           capsules: abi.FAMILY.reduce((n, d, k) => n + (d.name.startsWith("capsule_") ? out[abi.OUT.counts + k] : 0), 0) };
};
export async function mount(el) {
  const stage = document.createElement("div");
  stage.dataset.view = "home";
  stage.dataset.stage = "";
  stage.style.setProperty("height", Math.max(240, innerHeight - (o.chrome ?? 88)) + "px");
  el.append(stage);
  window.__stage = stage;
  await window.__make(stage);
}
"""

READY_3D = "() => window.__studio !== undefined && window.__studio.info().firstFrameMs !== null"
READY_2D = "() => window.__studio !== undefined && window.__studio.tier === '2d'"
# each agent's target: its name, accessible name and box, and whether its dot's centre is inside the stage above the sheet
TARGETS = """() => {
  const stage = window.__stage.getBoundingClientRect();
  const occl = window.__occlusion || 0;
  return [...window.__stage.querySelectorAll("button[data-agent]")].map((b) => {
    const r = b.getBoundingClientRect();
    const dot = b.querySelector("[data-dot]").getBoundingClientRect();
    const [x, y] = [dot.left + dot.width / 2, dot.top + dot.height / 2];
    return { agent: b.dataset.agent, label: b.getAttribute("aria-label"), name: b.querySelector("[data-name]").textContent,
             shown: r.width > 0 && getComputedStyle(b).display !== "none", w: r.width, h: r.height,
             inside: x >= stage.left && x <= stage.right && y >= stage.top && y <= stage.bottom - occl };
  });
}"""
BOX = "() => { const r = window.__stage.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }"
# an engine anchor ([family, index] in abi.js's ANCHOR) in the unzoomed stage's px: a zoom about it keeps it in view
ANCHOR_AT = """async ([family, k]) => {
  const abi = await import("/static/studio/engine/abi.js");
  const x = window.__wasm.exports;
  const f = new Float32Array(x.memory.buffer, x.eng_out_ptr(), x.eng_out_len());
  const o = abi.OUT.anchors + 3 * (abi.ANCHOR[family] + k);
  return [f[o], f[o + 1]];
}"""
MARKS = """() => {
  const stage = window.__stage.getBoundingClientRect();
  return [...window.__stage.querySelectorAll("button[data-level]")].map((b) => {
    const r = b.getBoundingClientRect();
    return { level: b.dataset.level, text: b.textContent, shown: getComputedStyle(b).display !== "none",
             inside: r.width > 0 && r.left >= stage.left - 0.5 && r.right <= stage.right + 0.5 && r.top >= stage.top - 0.5
               && r.bottom <= stage.bottom + 0.5 };
  });
}"""


LAYOUT_JS = (server.STATIC_DIR / "studio" / "engine" / "layout.js").read_text(encoding="utf-8")


def _layout(name: str):
    """A constant of the generated layout.js (the crate's own numbers)."""
    return json.loads(re.search(rf"export const {name} = Object\.freeze\((.*)\);", LAYOUT_JS).group(1))


NODES, NODE, BUILDING = _layout("NODES"), _layout("NODE"), _layout("BUILDING")
LEVEL_H = float(re.search(r"export const LEVEL_H = ([0-9.]+);", LAYOUT_JS).group(1))
DESK = {d["agent"]: d["pos"] for d in _layout("DESKS")}
SPOT = {s["id"]: s["pos"] for s in _layout("STATIONS")}
SIDE = _layout("SIDE_SLOT")
CARRY = 0.9                                                        # a capsule rides at hand height (layout.rs CARRY_Y)
ACCENT, LINE = 10, 18                                              # abi.js PALETTE slots: --accent, --line
CAPSULES = ["capsule_" + f for f in ("tray", "vial", "plate", "core", "booklet", "folio", "crate")]
T2 = [cp["snapshot"] for cp in json.loads((ROOT / "contracts" / "golden" / "studio_scenario_t2_ab_test.v1.json")
                                          .read_text(encoding="utf-8"))["checkpoints"]]
L3 = [cp["snapshot"] for cp in json.loads((ROOT / "contracts" / "golden" / "studio_scenario_l3_gate_outbox.v1.json")
                                          .read_text(encoding="utf-8"))["checkpoints"]]

# CONSOLE_DESIGN.md section 3.2's lab-night and lab-day themes with the art brief's scene tokens (section 6.5): the
# screenshots serve the console's own lab.css at /static/lab.css (page.route, so a page that does not link it gets it)
LAB_CSS = (server.STATIC_DIR / "lab.css").read_text(encoding="utf-8")

# frame time: each animation-frame callback of the scene that drew a frame, as [vsync stamp, its own work in ms]
WORK = """\
window.__work = null;
const raf = window.requestAnimationFrame.bind(window);
window.requestAnimationFrame = (cb) => raf((stamp) => {
  const s = window.__work && window.__studio;
  const n = s ? s.info().frames : 0;
  const t0 = performance.now();
  cb(stamp);
  if (s && window.__work && s.info().frames > n) window.__work.push([stamp, performance.now() - t0]);
});
"""
HIDE = ("() => { for (const [k, v] of [['hidden', true], ['visibilityState', 'hidden']]) Object.defineProperty(document, k,"
        " { configurable: true, get: () => v }); document.dispatchEvent(new Event('visibilitychange')); }")
SHOW = ("() => { delete document.hidden; delete document.visibilityState;"
        " document.dispatchEvent(new Event('visibilitychange')); }")


def _later(at: str, seconds: float) -> str:
    return (datetime.fromisoformat(at) + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def _ms(at: str) -> float:
    return datetime.fromisoformat(at).timestamp() * 1000


def _deltas(a: dict, b: dict) -> list[list]:
    """The StudioDeltas taking snapshot `a` to `b`, as [delay in ms after the first, delta]: a new transient at its own
    instant (as the stream sends it), every presence, station and run that changed at b's."""
    out: list[tuple[str, dict]] = []
    old = {t["id"] for t in a["transients"]}
    out += [(max(t["at"], a["at"], key=_ms), {"kind": "transient", "transient": t})
            for t in b["transients"] if t["id"] not in old]
    agents = {p["agent"]: p for p in a["agents"]}
    out += [(b["at"], {"kind": "presence", "presence": p}) for p in b["agents"] if agents.get(p["agent"]) != p]
    stations = {s["station"]: s for s in a["stations"]}
    out += [(b["at"], {"kind": "station", "station": s}) for s in b["stations"] if stations.get(s["station"]) != s]
    runs = {r["run_id"]: r for r in a["runs"]}
    out += [(b["at"], {"kind": "run", "run": r}) for r in b["runs"] if runs.get(r["run_id"]) != r]
    out += [(b["at"], {"kind": "run_removed", "run_id": r}) for r in runs if r not in {x["run_id"] for x in b["runs"]}]
    out.sort(key=lambda d: _ms(d[0]))
    first = _ms(out[0][0])
    return [[round(_ms(at) - first), {"cursor": "", "at": at, **d}] for at, d in out]


def _activity(snap: dict, state: str, since: str, **more) -> dict:
    return {"run_id": snap["runs"][0]["run_id"], "run_tag": "A", "step_id": "s9", "title": "Step", "state": state,
            "since": since, "desk": None, "tool": None, "model": None, "note": None, "attempt": 1, "reason": None,
            "gate_id": None, "targets": [], "eta_p50_s": None, "eta_p80_s": None} | more


def _presence(snap: dict, agent: str, at: str, state: str, since: str, **activity) -> dict:
    """A presence delta at `at`: `agent` in `state` since `since`, with one activity."""
    base = next(p for p in snap["agents"] if p["agent"] == agent)
    return {"cursor": "", "at": at, "kind": "presence",
            "presence": {**base, "state": state, "since": since, "activities": [_activity(snap, state, since, **activity)]}}


def _near(p: list[float], q: list[float], tol: float = 0.45) -> bool:
    """`p` (an instance's point) over `q` on the same level: within `tol` in plan, x and z."""
    return math.hypot(p[0] - q[0], p[2] - q[2]) <= tol and _level(p[1]) == _level(q[1])


def _level(y: float) -> int:
    """The level a body, capsule or node at height `y` is on (a body's centre and a carried capsule are under 1 u up)."""
    return math.floor(y / LEVEL_H + 1e-4)


def _reach(shell: Shell, want: dict[int, list[float]], timeout: int = 9000) -> list[list[float]]:
    """Waits until each agent's body (by catalogue index) stands at its point; the bodies then."""
    shell.page.wait_for_function("""([want, lh]) => { const b = window.__read(["bodies"]).fam.bodies;
      return Object.entries(want).every(([a, p]) => Math.hypot(b[a][0] - p[0], b[a][2] - p[2]) <= 0.45
        && Math.floor(b[a][1] / lh + 1e-4) === Math.floor(p[1] / lh + 1e-4)); }""",
                                 arg=[{str(k): v for k, v in want.items()}, LEVEL_H], timeout=timeout)
    return shell.page.evaluate("() => window.__read(['bodies']).fam.bodies")


def _play(shell: Shell, deltas: list[list], ms: int, names: list[str]) -> list[dict]:
    return shell.page.evaluate("([d, ms, names]) => window.__play(d, ms, names)", [deltas, ms, names])


STEPPED = """async ([deltas, base, ms, step, names]) => {
  const s = window.__studio;
  const out = [];
  let k = 0;
  for (let t = 0; t <= ms; t += step) {
    while (k < deltas.length && deltas[k][0] <= t) s.applyDelta(deltas[k++][1]);
    const n = s.info().frames;
    s.setTime(base + t);
    await new Promise((r) => {
      const w = () => (s.info().frames > n ? r() : requestAnimationFrame(w));
      requestAnimationFrame(w);
    });
    out.push({ t, ...window.__read(names) });
  }
  s.setTime(null);
  return out;
}"""


def _stepped(shell: Shell, epoch: str, deltas: list[list], ms: int, names: list[str], step: int = 20) -> list[dict]:
    """`_play` on a pinned clock: the scene's time set (setTime, ms after the epoch: the first snapshot's `at`) to every
    `step` ms from the first delta's instant for `ms`, each delta applied when its delay is reached, and the frame drawn at
    each step read; then the live clock again. The samples are the same whatever the frame rate of a loaded machine."""
    base = _ms(deltas[0][1]["at"]) - _ms(epoch)
    return shell.page.evaluate(STEPPED, [deltas, base, ms, step, names])


def _still(shell: Shell, ms: int = 500, timeout: int = 9000) -> None:
    """Waits until the scene draws no frame for `ms`. The predicate is synchronous: wait_for_function stops polling at the
    first truthy value, and a Promise is one, whatever it resolves to (checked: it returned after 0.34 s with false)."""
    shell.page.evaluate("() => { window.__still = null; }")
    shell.page.wait_for_function("""(ms) => {
      const [n, now, was] = [window.__studio.info().frames, performance.now(), window.__still];
      if (!was || was.n !== n) { window.__still = { n, at: now }; return false; }
      return now - was.at >= ms;
    }""", arg=ms, timeout=timeout)


# the stage where section 5.1 puts it: the full width under the 88 px of the top bar and the KPI strip (S1's), above the
# base shell's own page, whose column is narrower than 980 px
PIN = ("() => { for (const [k, v] of [['position', 'fixed'], ['left', '0'], ['top', '88px'], ['width', '100vw'],"
       " ['height', 'calc(100vh - 88px)'], ['z-index', '1000']]) window.__stage.style.setProperty(k, v); }")


def _wide(shell: Shell) -> None:
    """Pins the stage at the viewport's full width (980 px or more: the wide labels) and waits for the frame that follows."""
    before = shell.page.evaluate("() => window.__studio.info().frames")
    shell.page.evaluate(PIN)
    shell.page.wait_for_function(f"() => window.__stage.clientWidth >= 980 && window.__studio.info().frames > {before}")
    _settle(shell)


def _stop(shell: Shell, kind: str, level_or_agent: str | None = None) -> None:
    """setStop, then waits out the 550 ms move between stops (CONSOLE_DESIGN.md section 4.4) and two more frames."""
    shell.page.evaluate("([k, i]) => window.__studio.setStop(k, i)", [kind, level_or_agent])
    shell.page.wait_for_timeout(700)
    _settle(shell)


def _p(values: list[float], q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))]


def _heavy() -> dict:
    """A 24 KB snapshot for three runs (section 6.6's stream budget): BUSIEST with three runs of 64 board steps, 20 kernels
    (the engine gets 16), 32 handoffs of three capsules each and seven working agents with two noted activities."""
    snap = copy.deepcopy(BUSIEST[2])
    at = snap["at"]
    snap["runs"] = [{**snap["runs"][0], "run_id": f"run_01JAAAAAAAAAAAAAAAAAAAAAA{t}", "tag": t} for t in "ABC"]
    tools = ["sandbox.exec", "noetrix.search", "argus.judge", "web.fetch", None, "sandbox.exec", None]
    note = ("Fitting the gradient-boosted model on the cleaned table; cross-validation folds 3 of 5 are done, the "
            "holdout is untouched and the seed is fixed.")[:140]
    for agent, tool in zip(snap["agents"], tools, strict=True):
        act = _activity(snap, "working", at, title="Fit the model", tool=tool, note=note, desk=f"{agent['agent']}.desk")
        agent.update(state="working", since=at, activities=[act, {**act, "state": "queued", "step_id": "s10"}])
    steps = ["done", "running", "pending", "failed", "skipped"]
    for station in snap["stations"]:
        if station["station"] == "dag_board":
            station["detail"] = {"runs": [{"tag": t, "locked": True, "steps": [{"id": f"step.{k:02d}", "state": steps[k % 5]}
                                                                              for k in range(64)]} for t in "ABC"]}
        elif station["station"] == "kernels":
            station["detail"] = {"kernels": [{"id": f"k{k:02d}", "state": ["idle", "queued", "oom", "timeout"][k % 4]}
                                             | ({"egress_host": "pypi.org"} if k == 3 else {}) for k in range(20)]}
    kinds = ["table.parquet", "result.json", "figure.png", "model.sklearn", "notebook.ipynb", "report.md", "file.blob"]
    snap["transients"] = [{"id": f"9{k:02d}:0", "kind": "handoff", "run_id": snap["runs"][k % 3]["run_id"],
                           "source": AGENTS[k % 7], "target": AGENTS[(k * 3 + 1) % 7], "label": "three artifacts",
                           "artifact_kinds": [kinds[(k + j) % 7] for j in range(3)], "at": at, "duration_ms": 1600}
                          for k in range(32)]
    return snap


def _batch() -> tuple[list[int], dict, str]:
    batch = GOLDEN["scenarios"][0]["batches"][0]
    frame = batch["frames"][0]
    case = {**GOLDEN["cases"][frame["case"]], "t_ms": frame["t_ms"]}
    return [v for row in batch["records"] for v in row], case, frame["fnv1a64"]


def _goto(shell: Shell, console: Console, init_data: str) -> None:
    # the local page's launch fragment at #/, as `dsa console open` writes it
    shell.page.goto(f"{console.local}/#tgWebAppData={quote(init_data, safe='')}&tgWebAppVersion=7.0&tgWebAppPlatform=tdesktop")


def _open(shell: Shell, console: Console, views: dict[str, str], init_data: str) -> dict[str, str | None]:
    records, case, _ = _batch()
    views["home"] = ENGINE_HOME.replace("__RECORDS__", json.dumps(records)).replace("__CASE__", json.dumps(case))
    shell.page.add_init_script(COUNT)
    _goto(shell, console, init_data)
    box = shell.page.wait_for_selector("#view [data-engine]")
    return {"engine": box.get_attribute("data-engine"), "hash": box.get_attribute("data-hash"),
            "instantiated": shell.page.evaluate("() => window.__instantiate")}


def _scene(shell: Shell, console: Console, views: dict[str, str], init_data: str, snaps: list[dict], *,
           size: tuple[int, int] = (1280, 800), refuse_webgl: bool = False, wait: str | None = READY_3D,
           **options) -> None:
    views["home"] = SCENE_HOME.replace("__SNAPS__", json.dumps(snaps))
    shell.page.set_viewport_size({"width": size[0], "height": size[1]})
    shell.page.add_init_script(COUNT)
    shell.page.add_init_script(f"window.__studioOptions = {json.dumps(options)}; window.__occlusion = "
                               f"{int(options.get('occlusion', 0))}; window.__refuseWebgl = {json.dumps(refuse_webgl)};")
    _goto(shell, console, init_data)
    if wait:
        shell.page.wait_for_function(wait)


def _clean(shell: Shell) -> None:
    assert shell.csp == []
    assert shell.errors == []
    assert shell.outside == []
    shell.offline()


def _frames(shell: Shell) -> int:
    return shell.page.evaluate("() => window.__studio.info().frames")


def _rate(shell: Shell, ms: int = 1000) -> float:
    """Frames a second over `ms`: with full motion the bots breathe at 30 fps or less (AGENT_STUDIO.md section 17)."""
    return shell.page.evaluate('''async (ms) => {
      const [a, t] = [window.__studio.info().frames, performance.now()];
      await new Promise((r) => setTimeout(r, ms));
      return (window.__studio.info().frames - a) * 1000 / (performance.now() - t);
    }''', ms)


def _settle(shell: Shell) -> None:
    """Two animation frames: whatever the scene scheduled has been drawn."""
    shell.page.evaluate("() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))")


def _pixel(shell: Shell, x: float, y: float) -> tuple[int, int, int]:
    """The page's pixel at (x, y): a 1x1 screenshot. In a one-pixel PNG every row filter leaves the pixel as it is."""
    png = shell.page.screenshot(clip={"x": x, "y": y, "width": 1, "height": 1})
    pos, data, kind = 8, b"", None
    while pos < len(png):
        size, tag = struct.unpack(">I4s", png[pos:pos + 8])
        body = png[pos + 8:pos + 8 + size]
        kind = body[9] if tag == b"IHDR" else kind
        data += body if tag == b"IDAT" else b""
        pos += 12 + size
    assert kind in (2, 6)                                                          # RGB or RGBA, 8 bits
    raw = zlib.decompress(data)
    return raw[1], raw[2], raw[3]


# --- the engine alone (stage 2) -------------------------------------------------------------------------------------------

def test_the_committed_module_instantiates_under_the_real_csp(shell, console, views, local_init_data):
    seen = _open(shell, console, views, local_init_data)
    assert seen == {"engine": "wasm", "hash": _batch()[2], "instantiated": 1}      # the browser's frame is the golden's
    assert KEYWORD.strip() in server.CSP
    _clean(shell)


@pytest.mark.parametrize("change", ["a byte altered", "a byte more"])
def test_an_altered_module_names_studio_engine_error_and_is_never_instantiated(shell, console, views, local_init_data,
                                                                               change):
    folder = next((server.STATIC_DIR / "studio" / "vendor").glob("dsa-engine@*"))
    data = bytearray((folder / "engine.wasm").read_bytes())
    if change == "a byte altered":
        data[len(data) // 2] ^= 0x01
    else:
        data.append(0)
    served: list[str] = []

    def altered(route: Route) -> None:
        served.append(route.request.url)
        route.fulfill(status=200, content_type="application/wasm", body=bytes(data))

    shell.page.route(MODULE, altered)
    seen = _open(shell, console, views, local_init_data)
    assert len(served) == 1
    assert seen == {"engine": "studio_engine_error", "hash": None, "instantiated": 0}
    assert shell.csp == []
    assert shell.errors == []
    shell.offline()


# --- the scene ------------------------------------------------------------------------------------------------------------

def test_without_the_keyword_the_scene_is_the_2d_tier_naming_studio_engine_unavailable(shell, console, views,
                                                                                      local_init_data, monkeypatch):
    assert KEYWORD in server.CSP
    monkeypatch.setattr(server, "CSP", server.CSP.replace(KEYWORD, ""))         # the app's own header, one keyword shorter
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], wait=READY_2D)
    header = shell.page.evaluate("() => fetch('/static/app.js').then((r) => r.headers.get('content-security-policy'))")
    assert header == server.CSP and "wasm-unsafe-eval" not in header
    scene = shell.page.evaluate("() => ({tier: window.__studio.tier, degraded: window.__studio.degraded,"
                                " info: window.__studio.info(), n: window.__instantiate,"
                                " banner: window.__stage.querySelector('[data-degraded]').textContent})")
    assert (scene["tier"], scene["degraded"], scene["n"]) == ("2d", "studio_engine_unavailable", 1)
    assert "studio_engine_unavailable" in scene["banner"]
    # the notice sits at the stage's foot above what the page occludes, clear of the page's top controls (Home's zoom row)
    box = ("() => { const s = window.__stage.getBoundingClientRect(),"
           " b = window.__stage.querySelector('[data-degraded]').getBoundingClientRect();"
           " return [s.bottom - b.bottom, s.right - b.right, b.top - s.top]; }")
    foot, right, top = shell.page.evaluate(box)
    assert 0 <= foot <= 8 and top > 52, (foot, right, top)
    shell.page.evaluate("() => window.__studio.setOcclusion(120, 40)")
    foot, right, top = shell.page.evaluate(box)
    assert 120 <= foot <= 128 and right >= 40, (foot, right, top)
    assert scene["info"]["firstFrameMs"] is None
    targets = shell.page.evaluate(TARGETS)
    assert [t["name"] for t in targets] == list(NAMES) and all(t["shown"] and t["inside"] for t in targets)
    assert shell.page.evaluate("() => window.__stage.querySelectorAll('canvas').length") == 0
    assert shell.csp == ["script-src wasm-eval"]                                  # the browser's refusal, seen
    assert shell.errors == []
    shell.offline()


def test_one_webgl_context_through_the_stops_the_roster_a_theme_change_and_ten_cycles(shell, console, views,
                                                                                    local_init_data):
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    first = shell.page.evaluate("() => window.__studio.info()")
    assert first["tier"] in ("high", "medium") and first["contexts"] == 1 and first["drawCalls"] > 0
    seen = shell.page.evaluate("""async () => {
      const s = window.__studio;
      const frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      const out = [];
      for (const [kind, id] of [["floor", "bench"], ["agent", "analyst"], ["building", null]]) {
        s.setStop(kind, id);
        await frame();
        out.push(s.info().frames);
      }
      const box = window.__stage.getBoundingClientRect();
      s.setRoster(window.__snaps[0].agents.map((a, i) => ({ agent: a.agent,
        rect: { x: (i % 4) * box.width / 4, y: Math.floor(i / 4) * box.height / 2, width: box.width / 4,
                height: box.height / 2 } })));
      await frame();
      const roster = [s.info().frames, window.__stage.querySelector("button[data-agent]").checkVisibility()];
      s.setRoster(null);
      const theme = document.documentElement.getAttribute("data-theme");
      document.documentElement.setAttribute("data-theme", theme === "dark" ? "ledger" : "dark");
      await frame();
      const themed = s.info().frames;
      if (theme === null) document.documentElement.removeAttribute("data-theme");  // back (the outdoor pools draw only
      else document.documentElement.setAttribute("data-theme", theme);           // at night)
      const other = document.createElement("div");
      window.__stage.after(other);
      s.detach();
      const detached = window.__stage.children.length;
      s.attach(other);
      await frame();
      const moved = [other.querySelectorAll("canvas").length, window.__stage.children.length];
      s.attach(window.__stage);
      other.remove();
      // the page's one renderer, read only: three calls each drawn mesh's onBeforeRender(renderer, ...)
      const three = await window.__three();
      let renderer = null;
      three.Mesh.prototype.onBeforeRender = function (r) { renderer = r; };
      s.setStop("floor", "lobby");
      await frame();
      delete three.Mesh.prototype.onBeforeRender;
      const memory = [];
      for (let i = 0; i < 10; i += 1) {
        window.__studio.dispose();
        await window.__make(window.__stage);
        await new Promise((r) => {
          const w = () => (window.__studio.info().firstFrameMs !== null ? r() : requestAnimationFrame(w));
          w();
        });
        memory.push({ ...renderer.info.memory, programs: renderer.info.programs.length });
      }
      return { out, roster, themed, detached, moved, gl: window.__gl, info: window.__studio.info(), memory,
               canvases: document.querySelectorAll("canvas").length, roots: window.__stage.children.length };
    }""")
    print(f"renderer.info.memory after each of ten mount and dispose cycles: {seen['memory']}")
    assert seen["memory"][0]["geometries"] > 0 and all(m == seen["memory"][0] for m in seen["memory"]), seen["memory"]
    assert seen["out"] == sorted(seen["out"]) and seen["out"][0] > first["frames"]       # every stop drew a frame
    assert seen["themed"] > seen["roster"][0]                                               # the theme change redrew
    assert seen["detached"] == 0 and seen["moved"] == [1, 0]                                # attach moves the one canvas
    assert seen["roster"][1] is False                                                       # labels hidden under the roster
    assert seen["gl"] == {"contexts": 1, "refused": 0}                                      # one context for all of it
    assert seen["info"]["contexts"] == 1 and seen["info"]["drawCalls"] == first["drawCalls"]  # stable after ten cycles
    assert seen["canvases"] == 1 and seen["roots"] == 1                                     # nothing left behind
    _clean(shell)


def test_webgl2_refused_shows_the_2d_section_with_every_agents_label(shell, console, views, local_init_data):
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], refuse_webgl=True, wait=READY_2D)
    shell.page.wait_for_function("() => window.__studio.info().frames > 0")             # the engine's tier-3 anchors drawn
    scene = shell.page.evaluate("() => ({tier: window.__studio.tier, degraded: window.__studio.degraded,"
                                " info: window.__studio.info(), gl: window.__gl, n: window.__instantiate,"
                                " svg: window.__stage.querySelectorAll('svg [data-band]').length,"
                                " canvases: window.__stage.querySelectorAll('canvas').length,"
                                " banner: window.__stage.querySelector('[data-degraded]').textContent})")
    assert (scene["tier"], scene["degraded"]) == ("2d", "studio_webgl_unavailable")
    assert "studio_webgl_unavailable" in scene["banner"]
    assert scene["gl"]["contexts"] == 0 and scene["gl"]["refused"] >= 1 and scene["n"] == 1   # the engine still runs
    assert scene["svg"] == 6 and scene["canvases"] == 0                                       # six level bands, no canvas
    assert scene["info"]["firstFrameMs"] is None and scene["info"]["contexts"] == 0
    targets = shell.page.evaluate(TARGETS)
    assert [t["name"] for t in targets] == list(NAMES) and all(t["shown"] and t["inside"] for t in targets)
    marks = shell.page.evaluate(MARKS)
    assert [m["level"] for m in marks] == list(reversed(LEVELS)) and all(m["shown"] and m["inside"] for m in marks)
    _clean(shell)


def test_a_theme_change_keeps_the_context_and_changes_the_palette(shell, console, views, local_init_data):
    # reduced motion at the high tier: the bots hold still (section 17), so a pixel's change is the palette's alone
    _scene(shell, console, views, local_init_data, [QUIET[2]], quality="high", reducedMotion=True)
    _stop(shell, "agent", "analyst")
    box = shell.page.evaluate(BOX)
    # the floor right of the agent: a bot keeps its role colour in every dark theme (section 17), a floor takes the theme's
    body = (box[0] + box[2] * 2 / 3, box[1] + box[3] / 3)
    theme = shell.page.evaluate("() => document.documentElement.getAttribute('data-theme')")
    before = _pixel(shell, *body), _frames(shell)
    shell.page.evaluate(f"() => document.documentElement.setAttribute('data-theme', '{'ledger' if theme == 'dark' else 'dark'}')")
    shell.page.wait_for_function(f"() => window.__studio.info().frames > {before[1]}")
    _settle(shell)
    after = _pixel(shell, *body)
    assert sum(abs(a - b) for a, b in zip(before[0], after, strict=True)) > 30, (before[0], after)
    assert shell.page.evaluate("() => [window.__gl.contexts, window.__studio.info().contexts]") == [1, 1]
    _clean(shell)


def test_a_theme_set_while_the_scene_is_detached_keeps_the_palette_when_it_comes_back(shell, console, views, local_init_data):
    # the owner's phone (2026-11-25): Settings re-applies the appearance while Home's stage is gone; a detached probe
    # reads no colour, and every material went white. Reduced motion at the high tier: the bots hold still (section 17)
    _scene(shell, console, views, local_init_data, [QUIET[2]], quality="high", reducedMotion=True)
    _stop(shell, "agent", "analyst")
    box = shell.page.evaluate(BOX)
    body = (box[0] + box[2] / 2, box[1] + box[3] / 3)
    before = _pixel(shell, *body), _frames(shell)
    shell.page.evaluate("""async () => { window.__studio.detach();
      const r = document.documentElement; r.setAttribute('data-theme', r.getAttribute('data-theme') || 'dark');
      await new Promise((go) => setTimeout(go, 50));                       // the observer runs while detached
      window.__studio.attach(window.__stage); }""")
    shell.page.wait_for_function(f"() => window.__studio.info().frames > {before[1]}")
    _settle(shell)
    after = _pixel(shell, *body)
    assert sum(abs(a - b) for a, b in zip(before[0], after, strict=True)) <= 30, (before[0], after)
    _clean(shell)


def test_a_title_or_note_holding_markup_creates_no_element(shell, console, views, local_init_data):
    snap = copy.deepcopy(BUSIEST[2])
    at = snap["at"]
    activity = {"run_id": snap["runs"][0]["run_id"], "run_tag": "A", "step_id": "s1", "title": "Plan", "state": "waiting_owner",
                "since": at, "desk": None, "tool": None, "model": None, "note": MARKUP, "attempt": 1, "reason": "gate:plan",
                "gate_id": "g1", "targets": [], "eta_p50_s": None, "eta_p80_s": None}
    snap["agents"][1].update(state="waiting_owner", since=at, activities=[activity])
    snap["agents"][6].update(state="blocked", since=at, activities=[{**activity, "state": "blocked", "note": None,
                                                                    "title": MARKUP + " title", "gate_id": None}])
    _scene(shell, console, views, local_init_data, [snap])
    seen = shell.page.evaluate("""() => ({
      elements: [...document.querySelectorAll("img, script:not([src]), iframe")].filter((e) => !e.closest(".brand")).length,
      xss: window.__xss === undefined,
      callouts: [...window.__stage.querySelectorAll("[data-callout]")].filter((c) => c.checkVisibility())
        .map((c) => c.textContent),
      labels: [...window.__stage.querySelectorAll("button[data-agent]")].map((b) => b.getAttribute("aria-label")) })""")
    assert seen["elements"] == 0 and seen["xss"] is True
    # L1's tiers: the building's callouts show titles (the waiting planner's "Plan", the blocked critic's markup title);
    # the agent stop shows the note
    assert sorted(seen["callouts"]) == sorted(["Plan", MARKUP + " title"]), seen["callouts"]
    assert any(MARKUP + " title" in label for label in seen["labels"])
    _stop(shell, "agent", "planner")
    noted = shell.page.evaluate("""() => [[...document.querySelectorAll("img, script:not([src]), iframe")]
      .filter((e) => !e.closest(".brand")).length, [...window.__stage.querySelectorAll("[data-callout]")]
      .filter((c) => c.checkVisibility()).map((c) => c.textContent)]""")
    assert noted == [0, [MARKUP]] and shell.page.evaluate("() => window.__xss === undefined"), noted
    _clean(shell)


def test_the_canvas_is_aria_hidden_and_every_agent_has_a_named_target_of_44_px(shell, console, views, local_init_data):
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    assert shell.page.evaluate("() => window.__stage.querySelector('canvas').getAttribute('aria-hidden')") == "true"
    targets = shell.page.evaluate(TARGETS)
    assert [t["agent"] for t in targets] == list(AGENTS)
    for target, name in zip(targets, NAMES, strict=True):
        assert target["label"].startswith(name + ", ") and target["shown"], target
        assert target["w"] >= 44 and target["h"] >= 44, target
    # a target picks; a tap within 28 px of an anchor (outside every target) picks its nearest anchor. L1: at the building's
    # overview a done agent's button has no visible part (pointer-events none: a tap there falls to the anchors' hit test),
    # so it is activated from the keyboard
    shell.page.focus("button[data-agent='analyst']")
    shell.page.keyboard.press("Enter")
    veiled = shell.page.evaluate(DOT, "analyst")                          # a tap on the bot itself: the anchors' hit test
    box = shell.page.evaluate(BOX)
    shell.page.mouse.click(box[0] + veiled[0], box[1] + veiled[1])
    assert shell.page.evaluate("() => window.__picks") == [{"kind": "agent", "id": "analyst"}] * 2
    shell.page.evaluate("() => { window.__picks.length = 1; }")
    shell.page.click("button[data-level='bench']")
    _stop(shell, "agent", "analyst")
    dot = shell.page.evaluate("() => { const r = window.__stage.querySelector(\"button[data-agent='analyst'] [data-dot]\")"
                              ".getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }")
    shell.page.mouse.click(dot[0] - 25, dot[1])
    shell.page.mouse.click(dot[0] - 60, dot[1] + 60)                                   # nothing within 28 px: no pick
    assert shell.page.evaluate("() => window.__picks") == [{"kind": "agent", "id": "analyst"}, {"kind": "level", "id": "bench"},
                                                           {"kind": "agent", "id": "analyst"}]
    _clean(shell)


def test_a_drag_orbits_at_the_floor_stop_and_a_stale_stream_freezes_the_scene(shell, console, views, local_init_data):
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    _stop(shell, "floor", "bench")
    where = "() => window.__stage.querySelector(\"button[data-agent='analyst'] [data-dot]\").getBoundingClientRect().left"
    x0 = shell.page.evaluate(where)
    box = shell.page.evaluate(BOX)
    start = (box[0] + box[2] - 10, box[1] + box[3] / 2)                       # the riser's side: no label there
    shell.page.mouse.move(*start)
    shell.page.mouse.down()
    shell.page.mouse.move(start[0] - 120, start[1], steps=6)
    shell.page.mouse.up()
    _settle(shell)
    assert abs(shell.page.evaluate(where) - x0) > 4                                      # the camera turned
    assert shell.page.evaluate("() => window.__picks") == []                             # a drag is never a tap
    shell.page.evaluate("() => window.__studio.setStale(true)")
    _settle(shell)
    frozen = _frames(shell)
    assert shell.page.evaluate("() => getComputedStyle(window.__stage.querySelector('canvas')).filter") == "saturate(0.4)"
    shell.page.wait_for_timeout(400)
    assert _frames(shell) == frozen
    shell.page.evaluate("() => window.__studio.setStale(false)")
    assert shell.page.evaluate("() => getComputedStyle(window.__stage.querySelector('canvas')).filter") == "none"
    _clean(shell)


def test_a_level_change_is_a_floor_move_event_and_moves_the_level_counts(shell, console, views, local_init_data):
    _scene(shell, console, views, local_init_data, [QUIET[2]])
    before = shell.page.evaluate("() => window.__studio.levels()")
    assert [row["level"] for row in before] == list(reversed(LEVELS))                     # review first
    analyst = next(a for a in QUIET[2]["agents"] if a["agent"] == "analyst")
    assert analyst["state"] == "idle"
    later = _later(QUIET[2]["at"], 30)        # ahead of the live clock, which jumps to it: the walk starts at this frame
    activity = {"run_id": QUIET[2]["runs"][0]["run_id"], "run_tag": "A", "step_id": "s9", "title": "Search", "state": "working",
                "since": later, "desk": None, "tool": "noetrix.search", "model": None, "note": None, "attempt": 1, "reason": None,
                "gate_id": None, "targets": [], "eta_p50_s": None, "eta_p80_s": None}
    delta = {"cursor": "", "at": later, "kind": "presence",
             "presence": {**analyst, "state": "working", "since": later, "activities": [activity]}}
    shell.page.evaluate(f"() => window.__studio.applyDelta({json.dumps(delta)})")
    shell.page.wait_for_function("() => window.__events.length > 0")
    assert shell.page.evaluate("() => window.__events") == [{"kind": "floor_move", "agent": "analyst", "from": "bench",
                                                             "to": "stacks"}]
    after = {row["level"]: row["present"] for row in shell.page.evaluate("() => window.__studio.levels()")}
    was = {row["level"]: row["present"] for row in before}
    assert (after["bench"], after["stacks"]) == (was["bench"] - 1, was["stacks"] + 1)
    # section 4.5: an analyst with an open noetrix tool walks and rides down to the vault on STACKS (it starts on BENCH)
    assert _level(shell.page.evaluate("() => window.__read(['bodies']).fam.bodies[4][1]")) == 3
    assert _near(_reach(shell, {4: SPOT["vault"]})[4], SPOT["vault"])
    _clean(shell)


@pytest.mark.parametrize("size", [(390, 664), (360, 640)])
def test_the_building_and_all_seven_agents_are_inside_the_stage_with_no_horizontal_scroll(shell, console, views,
                                                                                         local_init_data, size):
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], size=size, occlusion=112)
    targets = shell.page.evaluate(TARGETS)
    assert [t["agent"] for t in targets] == list(AGENTS) and all(t["shown"] and t["inside"] for t in targets), targets
    marks = shell.page.evaluate(MARKS)
    assert len(marks) == 6 and all(m["shown"] and m["inside"] for m in marks), marks
    widths = shell.page.evaluate("() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]")
    assert widths[0] <= widths[1], widths
    _clean(shell)


def test_the_2d_section_paints_while_three_and_the_module_are_held_and_the_cross_fade_follows(shell, console, views,
                                                                                             local_init_data):
    held: list[Route] = []
    shell.page.route(THREE, lambda route: held.append(route))
    shell.page.route(MODULE, lambda route: held.append(route))
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], wait=None)
    shell.page.wait_for_function("() => window.__stage !== undefined && window.__stage.querySelectorAll('button[data-agent]')"
                                 ".length === 7")
    shell.page.wait_for_timeout(300)
    assert sorted(r.request.url.rsplit("/", 1)[1] for r in held) == ["engine.wasm", "three.min.js"]
    targets = shell.page.evaluate(TARGETS)
    assert [t["name"] for t in targets] == list(NAMES) and all(t["shown"] and t["inside"] for t in targets)
    painted = shell.page.evaluate("() => ({studio: window.__studio === undefined, bands: window.__stage.querySelectorAll("
                                  "'svg [data-band]').length, canvases: window.__stage.querySelectorAll('canvas').length})")
    assert painted == {"studio": True, "bands": 6, "canvases": 0}                # the 2D section first, nothing of 3D yet
    for route in held:
        route.continue_()
    shell.page.wait_for_function(READY_3D)
    shell.page.wait_for_function("() => getComputedStyle(window.__stage.querySelector('canvas')).opacity === '1'"
                                 " && getComputedStyle(window.__stage.querySelector('svg')).visibility === 'hidden'")
    info = shell.page.evaluate("() => window.__studio.info()")
    assert info["tier"] in ("high", "medium") and info["firstFrameMs"] > 0
    _clean(shell)


def test_the_start_tier_follows_the_device_and_reduced_motion_and_quality_is_the_callers(shell, console, views,
                                                                                       local_init_data):
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    tiers = shell.page.evaluate("""async () => {
      const out = [];
      const device = (cores, memory) => {
        Object.defineProperty(navigator, "hardwareConcurrency", { configurable: true, get: () => cores });
        Object.defineProperty(navigator, "deviceMemory", { configurable: true, get: () => memory });
      };
      for (const [cores, memory, opts] of [[8, 8, {}], [4, 8, {}], [8, 4, {}], [8, 8, { reducedMotion: true }],
                                           [8, 8, { quality: "low" }], [2, 2, { quality: "high" }], [8, 8, { quality: "2d" }]]) {
        device(cores, memory);
        window.__studio.dispose();
        const s = await window.__make(window.__stage, opts);
        out.push([s.tier, s.degraded]);
      }
      return out;
    }""")
    assert tiers == [["high", None], ["medium", None], ["medium", None], ["low", None], ["low", None], ["high", None],
                     ["2d", None]]
    assert shell.page.evaluate("() => window.__gl.contexts") == 1
    _clean(shell)


def test_a_lost_context_moves_the_scene_to_the_2d_tier_named_studio_context_lost(shell, console, views, local_init_data):
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    shell.page.evaluate("() => window.__stage.querySelector('canvas').getContext('webgl2')"
                        ".getExtension('WEBGL_lose_context').loseContext()")
    shell.page.wait_for_function("() => window.__studio.tier === '2d'")
    seen = shell.page.evaluate("() => ({degraded: window.__studio.degraded, contexts: window.__studio.info().contexts,"
                               " svg: getComputedStyle(window.__stage.querySelector('svg')).visibility,"
                               " banner: window.__stage.querySelector('[data-degraded]').textContent})")
    assert seen == {"degraded": "studio_context_lost", "contexts": 0, "svg": "visible",
                    "banner": "studio_context_lost: the browser lost the WebGL context"}
    targets = shell.page.evaluate(TARGETS)
    assert [t["name"] for t in targets] == list(NAMES) and all(t["shown"] and t["inside"] for t in targets)
    _clean(shell)


def test_a_slow_first_second_steps_an_auto_tier_down_once_and_a_chosen_quality_never(shell, console, views,
                                                                                    local_init_data):
    # a slow device, deterministically: each clear of the renderer's buffers takes 30 ms of the scene's own frame work
    shell.page.add_init_script("""
      window.__slowMs = 0;
      const clear = WebGL2RenderingContext.prototype.clear;
      WebGL2RenderingContext.prototype.clear = function (...args) {
        const until = performance.now() + window.__slowMs;
        while (performance.now() < until) { /* busy */ }
        return clear.apply(this, args);
      };""")
    _scene(shell, console, views, local_init_data, [LOOPING[2]])
    tiers = shell.page.evaluate("""async () => {
      const wait = (ms) => new Promise((r) => setTimeout(r, ms));
      const out = [];
      window.__slowMs = 30;
      for (const opts of [{}, { quality: "high" }]) {
        window.__studio.dispose();
        const s = await window.__make(window.__stage, opts);
        const start = s.tier;
        await wait(3000);
        out.push([start, s.tier]);
      }
      window.__slowMs = 0;
      return out;
    }""")
    assert tiers == [["high", "medium"], ["high", "high"]], tiers                  # one step down, never two; never forced
    _clean(shell)


def _quiet_lab() -> dict:
    """The quiet lab as the projector serves it with no run in scope: every agent idle since NEVER (projector.py:1029)."""
    snap = copy.deepcopy(QUIET[2])
    for agent in snap["agents"]:
        agent.update(state="idle", since="1970-01-01T00:00:00Z", activities=[], flags=[])
    snap["runs"], snap["transients"] = [], []
    for station in snap["stations"]:
        if station["station"] == "dag_board":
            station["detail"] = {"runs": []}
    return snap


def test_a_still_auto_scene_is_not_stepped_down_by_its_first_frames(shell, console, views, local_init_data):
    """A still scene draws a frame or two in its first second, and the first holds three's shader compiles: that frame is
    left out and the p90 waits for 20 frames. Here the first two frames are made slow (each clear of the buffers 40 ms),
    the second inside the first second, as a still scene's next frame (a refit) would be."""
    shell.page.add_init_script("""
      for (const [k, v] of [["hardwareConcurrency", 8], ["deviceMemory", 8]]) {
        Object.defineProperty(navigator, k, { configurable: true, get: () => v });
      }
      window.__slowFrames = { 0: 40, 1: 40 };
      const clear = WebGL2RenderingContext.prototype.clear;
      WebGL2RenderingContext.prototype.clear = function (...args) {
        const until = performance.now() + (window.__slowFrames[window.__studio ? window.__studio.info().frames : -1] || 0);
        while (performance.now() < until) { /* busy */ }
        return clear.apply(this, args);
      };""")
    _scene(shell, console, views, local_init_data, [_quiet_lab()])
    assert shell.page.evaluate("() => window.__studio.tier") == "high"
    shell.page.evaluate("() => window.__studio.setOcclusion(0)")                      # the second frame, inside the second
    shell.page.wait_for_function("() => window.__studio.info().frames >= 2")
    shell.page.wait_for_timeout(1200)
    for kind, level in (("floor", "bench"), ("building", None), ("floor", "press")):
        _stop(shell, kind, level)
    seen = shell.page.evaluate("() => [window.__studio.tier, window.__studio.info().frames]")
    assert seen[0] == "high" and seen[1] > 21, seen                    # the 20 frames were sampled and high was kept
    _clean(shell)


# The drawn camera on each frame: three calls each drawn mesh's onBeforeRender(renderer, scene, camera), read only
CAMERA_SAMPLES = """async ([kind, id]) => {
  const three = await window.__three();
  const s = window.__studio;
  const seen = [];
  three.Mesh.prototype.onBeforeRender = function (r, scene, camera) {
    const n = s.info().frames;
    if (!seen.length || seen[seen.length - 1][0] !== n) seen.push([n, performance.now(), camera.projectionMatrix.elements[0]]);
  };
  const frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  s.setOcclusion(0);
  await frame();
  const before = seen.length;
  s.setStop(kind, id);
  const dips = window.__stage.querySelector("canvas").getAnimations().filter((a) => !(a instanceof CSSTransition))
    .map((a) => a.effect.getTiming().duration);
  await new Promise((r) => setTimeout(r, 900));
  delete three.Mesh.prototype.onBeforeRender;
  return { was: seen[before - 1][2], after: seen.slice(before).map(([, t, x]) => [t, x]), dips };
}"""


@pytest.mark.parametrize("motion", ["full", "reduced"])
def test_a_move_between_stops_eases_over_550_ms_and_under_reduced_motion_cuts_with_a_140_ms_dip(
        shell, console, views, local_init_data, motion):
    """CONSOLE_DESIGN.md sections 4.4 and 7: moves between stops take 550 ms (--t-slow, --ease-io); under reduced motion the
    camera cuts and the canvas dips in opacity for 140 ms."""
    if motion == "reduced":
        shell.page.emulate_media(reduced_motion="reduce")
    _scene(shell, console, views, local_init_data, [_quiet_lab()])
    seen = shell.page.evaluate(CAMERA_SAMPLES, ["floor", "bench"])
    scale = [x for _, x in seen["after"]]
    target = scale[-1]
    assert target != pytest.approx(seen["was"], rel=1e-3)                          # the floor stop is closer
    if motion == "full":
        assert seen["dips"] == []
        assert scale[0] == pytest.approx(seen["was"], rel=1e-6)                      # it starts where the last frame drew
        moving = [x for x in scale if min(seen["was"], target) < x < max(seen["was"], target)]
        assert len(moving) >= 5 and moving == sorted(moving, reverse=seen["was"] > target), scale   # eased, one way
        arrived = next(t for t, x in seen["after"] if x == target)
        assert 450 <= arrived - seen["after"][0][0] <= 750, seen["after"]
        start = seen["after"][0][0]
        early = min(seen["after"], key=lambda s: abs(s[0] - start - 0.2 * (arrived - start)))
        assert abs(early[1] - seen["was"]) <= 0.10 * abs(target - seen["was"]), early   # --ease-io: 3% there, linear 20%
    else:
        assert seen["dips"] == [140]                                                  # the dip that marks the cut
        assert all(x == target for x in scale), scale                                 # a cut: no frame in between
    _clean(shell)


@pytest.mark.parametrize(("quality", "reduced"), [("high", True), ("low", False)])
def test_reduced_motion_at_a_chosen_high_tier_and_the_low_tier_each_cut_with_the_dip(shell, console, views, local_init_data,
                                                                                    quality, reduced):
    """Section 7's "reduced motion or the low tier": each half alone cuts (a chosen quality is the caller's)."""
    _scene(shell, console, views, local_init_data, [_quiet_lab()], quality=quality, reducedMotion=reduced)
    assert shell.page.evaluate("() => window.__studio.tier") == quality
    seen = shell.page.evaluate(CAMERA_SAMPLES, ["floor", "bench"])
    scale = [x for _, x in seen["after"]]
    assert seen["dips"] == [140], seen["dips"]
    assert scale and all(x == scale[-1] for x in scale), scale                   # a cut: no frame in between
    _clean(shell)


@pytest.mark.parametrize("reduced", [False, True])
def test_a_set_stop_to_the_stop_the_scene_is_at_draws_at_most_one_frame_and_has_no_dip(shell, console, views,
                                                                                      local_init_data, reduced):
    """Section 7: a dip marks a cut: setStop to the current stop is no cut and does not move the camera. Under reduced
    motion no frame is drawn while nothing animates; with full motion the bots keep breathing (AGENT_STUDIO.md section 17)."""
    _scene(shell, console, views, local_init_data, [_quiet_lab()], reducedMotion=reduced)
    if reduced:
        _still(shell)
    else:
        shell.page.wait_for_timeout(1500)
    seen = shell.page.evaluate(CAMERA_SAMPLES, ["building", None])
    assert seen["dips"] == [] and all(x == seen["was"] for _, x in seen["after"]), seen
    assert len(seen["after"]) <= 1 or not reduced, seen
    _clean(shell)


def test_runs_past_three_steps_past_64_and_kernels_past_16_are_labelled_plus_n(shell, console, views, local_init_data):
    """Section 30.4: later runs get no slot and the DOM shows "+n"; a run's board rows beyond 64 steps are cut and labelled
    "+n"; the rack draws 16 kernels and the DOM shows "+n" from the kernels station's count."""
    snap = copy.deepcopy(BUSIEST[2])
    snap["runs"] = [{**snap["runs"][0], "run_id": f"run_01JAAAAAAAAAAAAAAAAAAAAAA{t}", "tag": t, "eta_p50_s": None,
                     "eta_p80_s": None} for t in "ABCD"]
    for station in snap["stations"]:
        if station["station"] == "dag_board":
            station["detail"] = {"runs": [{"tag": t, "locked": True, "steps": [{"id": f"s{k}", "state": "done"}
                                                                             for k in range(70 if t == "A" else 4)]}
                                          for t in "ABCD"]}
        elif station["station"] == "kernels":
            station.update(label="Kernels 20", detail={"kernels": [{"id": f"k{k}", "state": "idle"} for k in range(20)]})
    _scene(shell, console, views, local_init_data, [snap], size=(390, 844))
    phone = shell.page.evaluate("() => [...window.__stage.querySelectorAll('[data-run]')].map((r) => r.textContent)")
    assert phone == ["A · +6", "B", "C", "+1"], phone                     # a phone's stage: the phone's run strings
    shell.page.set_viewport_size({"width": 1280, "height": 800})
    _wide(shell)
    # L1's tiers: the run strings show from 1.5x at the building (zoomed about the first's anchor), the kernels' chip at
    # BENCH's floor stop
    shell.page.evaluate("(a) => window.__studio.setZoom(1.5, a[0], a[1])", shell.page.evaluate(ANCHOR_AT, ["runs", 0]))
    _settle(shell)
    probe = """() => {
      const b = window.__stage.querySelector("button[data-station='kernels']");
      const m = b.querySelector("[data-more]");
      return { runs: [...window.__stage.querySelectorAll("[data-run]")].map((r) => [r.dataset.run,
                 r.checkVisibility() ? r.textContent : null]),
               kernels: [m.checkVisibility() ? m.textContent : null, b.getAttribute("aria-label")] };
    }"""
    seen = shell.page.evaluate(probe)
    assert seen["runs"] == [["0", "A · 70/70 · +6"], ["1", "B · 4/4"], ["2", "C · 4/4"], ["more", "+1"]], seen["runs"]
    assert seen["kernels"][1].endswith(", +4 more"), seen["kernels"]
    _stop(shell, "floor", "bench")
    assert shell.page.evaluate(probe)["kernels"][0] == "+4"
    _clean(shell)


@pytest.mark.parametrize(("size", "shown"), [((390, 664), 3), ((1280, 800), 6)])
def test_callouts_keep_section_4_7s_order_count_and_cut(shell, console, views, local_init_data, size, shown):
    """At most three callouts on a phone and six at 980 px or wider, in the order waiting_owner, blocked, the focused agent,
    then working by since; the note cut to 60 characters on a phone (140 is the served maximum), the title for a None note.
    L1's tiers (an intended change: the building showed every working agent's callout and the planner's note): the
    building's overview shows the waiting and blocked agents' alone, by title; BENCH's floor stop its level's, blocked
    before working, by title (notes from 2x); the planner's agent stop (at the lobby's counter, where the waiting critic and
    the working intake are too) starts with the planner's note, cut on a phone, the rest in section 4.7's order."""
    snap = copy.deepcopy(BUSIEST[2])
    at = snap["at"]
    note = ("Fitting the gradient-boosted model on the cleaned table; fold 3 of 5 is done and the holdout is untouched, "
            "seed fixed.")
    assert 60 < len(note) <= 140
    plan = {"intake": ("working", -1), "planner": ("waiting_owner", -9), "researcher": ("working", -3),
            "data_engineer": ("blocked", -9), "analyst": ("working", -2), "reporter": ("idle", -9),
            "critic": ("waiting_owner", -8)}
    for agent in snap["agents"]:
        state, ago = plan[agent["agent"]]
        since = _later(at, ago)
        acts = [] if state == "idle" else [_activity(snap, state, since, title="T-" + agent["agent"],
                                                     note=note if agent["agent"] == "planner" else None)]
        agent.update(state=state, since=since, activities=acts, flags=[])
    _scene(shell, console, views, local_init_data, [snap], size=size)
    if shown == 6:
        _wide(shell)
    def texts() -> list[str]:
        assert _overlaps(shell.page.evaluate(LABELS)["boxes"]) == []              # the callouts cover no other label
        return shell.page.evaluate("() => [...window.__stage.querySelectorAll('[data-callout]')]"
                                   ".filter((c) => c.checkVisibility()).map((c) => c.textContent)")
    assert texts() == ["T-planner", "T-critic", "T-data_engineer"]
    _stop(shell, "floor", "bench")
    bench = texts()                                                    # the phone's BENCH may lack room for the second
    assert bench == ["T-data_engineer", "T-analyst"][:len(bench)] and len(bench) >= (2 if shown == 6 else 1), bench
    _stop(shell, "agent", "planner")
    seen = texts()
    order = [note if shown == 6 else note[:59] + "…", "T-critic", "T-intake"]
    assert seen and seen[0] == order[0] and seen == [t for t in order if t in seen] and len(seen) <= shown, seen
    _clean(shell)


@pytest.mark.parametrize(("size", "shown"), [((390, 664), 3), ((1280, 800), 6)])
def test_the_overview_caps_its_alert_callouts_at_three_on_a_phone_and_six_wide(shell, console, views, local_init_data, size,
                                                                                shown):
    """Section 4.7's cap with more candidates than it: all seven agents waiting for the owner or blocked, the building's
    overview shows exactly the first three (phone) or six (980 px or wider), waiting_owner before blocked."""
    snap = copy.deepcopy(BUSIEST[2])
    at = snap["at"]
    blocked = {"researcher", "analyst"}
    for agent in snap["agents"]:
        state = "blocked" if agent["agent"] in blocked else "waiting_owner"
        since = _later(at, -5)
        agent.update(state=state, since=since, activities=[_activity(snap, state, since, title="T-" + agent["agent"])],
                     flags=[])
    _scene(shell, console, views, local_init_data, [snap], size=size)
    if shown == 6:
        _wide(shell)
    texts = shell.page.evaluate("() => [...window.__stage.querySelectorAll('[data-callout]')]"
                                ".filter((c) => c.checkVisibility()).map((c) => c.textContent)")
    order = ["T-intake", "T-planner", "T-data_engineer", "T-reporter", "T-critic", "T-researcher", "T-analyst"]
    assert texts == order[:shown], texts
    _clean(shell)


def test_station_tags_carry_the_clocks_band_the_vaults_evidence_a_degraded_badge_and_the_datum(shell, console, views,
                                                                                                local_init_data):
    """CONSOLE_DESIGN.md section 4.2: the clock shows detail.p50_s-p80_s as "~6-9 min" and "+ your approval" while the owner
    is waited on; the vault its evidence count, greyed with the triangle-alert badge when degraded; section 3.1's datum."""
    snap = copy.deepcopy(BUSIEST[2])
    for station in snap["stations"]:
        if station["station"] == "clock":
            station.update(label="A ~6 min", detail={"p50_s": 340.0, "p80_s": 530.0, "owner_wait": True})
        elif station["station"] == "vault":
            station.update(state="degraded", label="Noetrix · degraded", detail={"evidence": 7})
    _scene(shell, console, views, local_init_data, [snap])
    probe = """() => {
      const tag = (id) => { const b = window.__stage.querySelector(`button[data-station='${id}']`);
        return [b.querySelector("[data-label]").textContent, [...b.querySelectorAll("[data-glyph]")]
          .filter((g) => g.checkVisibility() && g.querySelector("svg")).map((g) => g.dataset.glyph)]; };
      const d = window.__stage.querySelector("[data-datum]");
      const r = d.getBoundingClientRect();
      const s = window.__stage.getBoundingClientRect();
      return { clock: tag("clock"), vault: tag("vault"), door: tag("door"),
               datum: [d.textContent, d.checkVisibility(), r.left >= s.left && r.right <= s.right && r.top >= s.top
                 && r.bottom <= s.bottom] };
    }"""
    # L1's tiers: a station's chip shows at its floor stop (its icon from 2.5x at the building), the datum from 1.5x
    seen = {}
    for station, level in (("clock", "review"), ("vault", "stacks"), ("door", "lobby")):
        _stop(shell, "floor", level)
        seen[station] = shell.page.evaluate(probe)[station]
    _stop(shell, "building", None)
    box = shell.page.evaluate(BOX)
    shell.page.evaluate("([w, h]) => window.__studio.setZoom(1.5, w, h)", [box[2], box[3]])   # about the datum's corner
    _settle(shell)
    seen["datum"] = shell.page.evaluate(probe)["datum"]
    assert seen["clock"] == ["~6–9 min + your approval", ["timer"]]
    assert seen["vault"] == ["Noetrix · degraded · 7", ["triangle-alert"]]
    assert seen["door"] == ["Door", ["mail"]]
    assert seen["datum"] == ["±0.00", True, True]
    _clean(shell)


def test_the_edge_lines_hold_every_shell_boxs_12_edges_and_the_datum_line(shell, console, views, local_init_data):
    """CONSOLE_DESIGN.md section 3.1: the datum line at ground level across the front is drawn with the edges (gl.js merges it
    into the shell's LineSegments as one more flat box)."""
    _scene(shell, console, views, local_init_data, [_quiet_lab()])
    counts = shell.page.evaluate("""async () => {
      const three = await window.__three();
      const seen = new Set();
      three.LineSegments.prototype.onBeforeRender = function () { seen.add(this.geometry.attributes.position.count); };
      window.__studio.setOcclusion(0);
      await new Promise((r) => setTimeout(r, 300));
      delete three.LineSegments.prototype.onBeforeRender;
      return [...seen];
    }""")
    # gl.js SHELL (the art brief's section 4.6): 6 slabs (no roof), the back wall, the left wall's 3 boxes round the lobby
    # door, the plinth, the chute and the lift's shaft = 13 boxes; 12 edges a box, two ends each; the datum line a 14th
    assert counts == [14 * 12 * 2], counts
    _clean(shell)


# --- the art pass (the art brief of 2026-11-19, section 10.2's renderer) ---------------------------------------------------

# every mesh the next stage frame draws, in draw order (three calls each drawn mesh's onBeforeRender), read only
DRAWN = """async () => {
  const three = await window.__three();
  const drawn = [];
  let renderer = null;
  three.Mesh.prototype.onBeforeRender = function (r) { renderer = r; drawn.push(this); };
  window.__studio.setOcclusion(0);
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  delete three.Mesh.prototype.onBeforeRender;
  return { drawn, renderer };
}"""


def test_the_x_ray_pass_shares_the_bots_bodies_buffers_and_draws_after_the_poche_and_floors(shell, console, views,
                                                                                           local_init_data):
    """Section 3.5 over the bots (AGENT_STUDIO.md section 17): one InstancedMesh over the bots' bodies' own geometry,
    instanceMatrix and instanceColor, blended at 35 % with GreaterDepth (6) and no depth write, drawn after the poche and
    the floors (the slabs that hide an agent) and before the bots: an agent a slab hides shows as a tinted silhouette;
    nothing else is tinted."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    seen = shell.page.evaluate(f"""async () => {{
      const {{ drawn }} = await ({DRAWN})();
      const by = (n) => drawn.find((m) => m.name === n);
      const at = (n) => drawn.findIndex((m) => m.name === n);
      const [a, b] = [by("xray-bots"), by("bot-body")];
      return {{ xrays: [...new Set(drawn.filter((m) => m.material.depthFunc === 6).map((m) => m.name))].sort(),
        pair: [a.geometry === b.geometry, a.instanceMatrix === b.instanceMatrix, a.instanceColor === b.instanceColor,
          a.count, b.count, a.material.opacity, a.material.depthWrite, a.material.blending, a.renderOrder,
          at("xray-bots") > Math.max(at("poche"), at("floors"), at("prop_monitors")), at("xray-bots") < at("bot-body")] }};
    }}""")
    assert seen["xrays"] == ["xray-bots"], seen
    # the analyst's bank is drawn before the x-ray too (the judge's C7: a head the bank hides shows as a silhouette)
    assert seen["pair"] == [True, True, True, 7, 7, 0.35, False, 5, -2, True, True], seen
    _clean(shell)


def test_nothing_the_floor_and_agent_stops_cut_lies_on_their_clipping_plane(shell, console, views, local_init_data):
    """The judge's round 1 (C20): a dotted line crossed the BENCH room at the cut, where the slab above's underside edges lay
    on the plane y = (l + 1) LEVEL_H - 0.3 and were half clipped. No vertex of the static lab (meshes and edge lines) lies
    within 4 mm of any level's cut."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    cuts = [(level + 1) * LEVEL_H - 0.3 for level in range(len(LEVELS) - 1)]
    near = shell.page.evaluate(f"""async (cuts) => {{
      const {{ drawn }} = await ({DRAWN})();
      const out = [];
      drawn[0].parent.traverse((o) => {{
        if (!(o.isMesh || o.isLineSegments) || o.isInstancedMesh || o.isSkinnedMesh) return;  // the bots are the agents
        const p = o.geometry.attributes.position;
        for (let i = 0; i < p.count; i += 1) {{
          if (cuts.some((c) => Math.abs(p.getY(i) - c) < 0.004)) out.push([o.name, +p.getY(i).toFixed(3)]);
        }}
      }});
      return out;
    }}""", cuts)
    assert near == [], near[:20]
    _clean(shell)


# each agent's figure under its anchor (the foot + 2.05 u: layout.rs), from the engine's frame in stage px: 0.6 u wide, from
# 0.7 u to 1.9 u under the anchor (inside scene.js's own 0.76 u by 0.55 u to 2.05 u, so a label beside it is not counted)
FIGURES = """async () => {
  const abi = await import("/static/studio/engine/abi.js");
  const x = window.__wasm.exports;
  const f = new Float32Array(x.memory.buffer, x.eng_out_ptr(), x.eng_out_len());
  const c = f.subarray(abi.OUT.camera, abi.OUT.camera + 32);
  const s = window.__stage.getBoundingClientRect();
  const [sx, sy] = [c[16] * s.width / 2, c[21] * c[5] * s.height / 2];
  return abi.AGENT.map((agent, i) => {
    const o = abi.OUT.anchors + 3 * (abi.ANCHOR.agents + i);
    const shown = window.__stage.querySelector(`button[data-agent='${agent}']`).checkVisibility();
    return { agent, on: f[o + 2] > 0 && shown, l: f[o] - 0.3 * sx, r: f[o] + 0.3 * sx, t: f[o + 1] + 0.7 * sy,
             b: f[o + 1] + 1.9 * sy };
  });
}"""


@pytest.mark.parametrize("size", [(390, 844), (1280, 800), (648, 840)])
def test_no_level_mark_station_chip_or_run_string_covers_an_agents_figure(shell, console, views, local_init_data, size):
    """The judge's round 1 (C2, C19): the 'Noetrix' chip covered the data engineer at 1280 x 800, and the BENCH and LOBBY marks
    the data engineer and the intake at 390 x 844. Each shown agent's figure is an obstacle the level marks, station chips and
    run strings are placed around (a stage under 980 px wide shows its marks without the level's name)."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], size=size)
    if size[0] >= 980:
        _wide(shell)
    else:
        shell.page.evaluate(PIN)
    shell.page.wait_for_timeout(1800)                                    # the checkpoint's delivery is over
    _settle(shell)
    figures = [f for f in shell.page.evaluate(FIGURES) if f["on"]]
    assert len(figures) == 7, figures
    boxes = [b for b in shell.page.evaluate(LABELS)["boxes"] if b["kind"] in ("level", "station", "run")]
    covered = [(b["kind"], b["id"], f["agent"]) for b in boxes for f in figures
               if min(b["r"], f["r"]) - max(b["l"], f["l"]) > 1 and min(b["b"], f["b"]) - max(b["t"], f["t"]) > 1]
    assert covered == [], covered
    _clean(shell)


@pytest.mark.parametrize("size", [(390, 844), (1280, 800)])
def test_the_floor_and_agent_stops_name_only_their_own_levels_agents_and_show_its_station_chips(shell, console, views,
                                                                                               local_init_data, size):
    """The judge's round 1 (C19, C20): the phone's BENCH floor stop showed 11 labels from four levels. At a floor stop only the
    focused level's agents carry their name and word (round 3, fix 4: the others no tag), and only its stations' chips
    and its agents' callouts show; at an agent stop only that agent is named."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], size=size)
    if size[0] >= 980:
        _wide(shell)
    else:
        shell.page.evaluate(PIN)
    shell.page.wait_for_timeout(1800)
    seen = """() => ({
      names: [...window.__stage.querySelectorAll("button[data-agent]")].filter((b) => b.querySelector("[data-name]")
        .checkVisibility()).map((b) => b.dataset.agent),
      chips: [...window.__stage.querySelectorAll("button[data-station]")].filter((b) => b.firstChild
        .checkVisibility({ visibilityProperty: true })).map((b) => b.dataset.station),
      callouts: [...window.__stage.querySelectorAll("[data-callout]")].filter((c) => c.checkVisibility()).length })"""
    bodies = shell.page.evaluate("() => window.__read(['bodies']).fam.bodies")
    on_bench = {agent for agent, body in zip(AGENTS, bodies, strict=True) if round(body[1] / LEVEL_H) == 3}
    assert on_bench, bodies
    _stop(shell, "floor", "bench")
    floor = shell.page.evaluate(seen)
    assert floor["names"] and set(floor["names"]) <= on_bench, (floor, on_bench)
    assert set(floor["chips"]) <= {"kernels"}, floor                       # BENCH's one station
    _stop(shell, "agent", "analyst")
    assert shell.page.evaluate(seen)["names"] == ["analyst"]
    _stop(shell, "building", None)
    assert shell.page.evaluate(seen)["names"] == []                       # the building stop names no one (section 7)
    _clean(shell)


def test_an_eta_whose_ends_round_alike_reads_as_one_number(shell, console, views, local_init_data):
    """The judge's round 1 (C23): the run string read 'A · 4/4 · ~1–1 min'. When p50 and p80 round to the same minute the
    band is '~1 min', on the run string and on the clock's dial."""
    snap = copy.deepcopy(BUSIEST[2])
    snap["runs"] = [{**snap["runs"][0], "eta_p50_s": 40.0, "eta_p80_s": 70.0}]
    for station in snap["stations"]:
        if station["station"] == "clock":
            station.update(detail={"p50_s": 50.0, "p80_s": 80.0, "owner_wait": False})
    _scene(shell, console, views, local_init_data, [snap])
    _wide(shell)
    seen = shell.page.evaluate("""() => [window.__stage.querySelector("[data-run='0']").textContent,
      window.__stage.querySelector("button[data-station='clock'] [data-label]").textContent]""")
    assert seen[0].endswith(" · ~1 min") and seen[1] == "~1 min", seen
    _clean(shell)


# each shown callout: its box and its leader's two ends (from the leader's translate, rotate and width), in stage px; the
# shown agents' pips
CALLOUTS = r"""() => {
  const s = window.__stage.getBoundingClientRect();
  const box = (e) => { const r = e.getBoundingClientRect(); return [r.left - s.left, r.top - s.top, r.right - s.left,
    r.bottom - s.top]; };
  const pips = [...window.__stage.querySelectorAll("button[data-agent] [data-dot]")].filter((d) => d.checkVisibility())
    .map((d) => { const [l, t, r, b] = box(d); return [(l + r) / 2, (t + b) / 2]; });
  const out = [...window.__stage.querySelectorAll("[data-callout]")].map((c, k) => [c,
    window.__stage.querySelector(`[data-leader='${k}']`)]).filter(([c]) => c.checkVisibility()).map(([c, leader]) => {
    const m = /translate\(([-\d.e]+)px, ([-\d.e]+)px\) rotate\(([-\d.e]+)rad\)/.exec(leader.style.transform);
    const [x0, y0, a, w] = [+m[1], +m[2], +m[3], parseFloat(leader.style.width)];
    return { box: box(c), from: [x0, y0], to: [x0 + w * Math.cos(a), y0 + w * Math.sin(a)], shown: leader.checkVisibility() };
  });
  return { pips, out };
}"""


def test_a_callout_sits_over_its_agents_pip_and_its_leader_is_the_tail(shell, console, views, local_init_data):
    """The judge's round 2 (fix 6): the 'Fit' bubbles floated 20 to 40 px beside the agents with no tail. A callout goes
    over its agent's pip, its leader (the tail) from the pip's centre to the callout's nearer edge; one moved for room keeps
    the leader back to the pip. The whole cast working at 1280 x 800, each level's floor stop in turn (L1: the building's
    overview shows no working agent's callout): six callouts or more of the seven, at least four right over their pip."""
    _scene(shell, console, views, local_init_data, [_working()])
    _wide(shell)
    shell.page.wait_for_timeout(1500)
    _settle(shell)
    seen = {"out": []}
    for level in LEVELS:
        _stop(shell, "floor", level)
        one = shell.page.evaluate(CALLOUTS)
        seen["out"] += [{**c, "pips": one["pips"]} for c in one["out"]]
    assert len(seen["out"]) >= 6, seen
    over = 0
    for c in seen["out"]:
        (left, t, r, b), (x0, y0), (x1, y1) = c["box"], c["from"], c["to"]
        assert c["shown"] and min(math.hypot(x0 - px, y0 - py) for px, py in c["pips"]) <= 1.5, c   # from a pip
        assert left - 0.5 <= x1 <= r + 0.5 and min(abs(y1 - t), abs(y1 - b)) <= 1.5, c                    # to its edge
        over += left <= x0 <= r and b < y0 and abs(x1 - x0) < 0.5
    assert over >= 4, seen
    _clean(shell)


def test_a_waiting_owner_agents_tag_shows_a_bang_beside_its_bell(shell, console, views, local_init_data):
    """The judge's round 2 (C6): a waiting agent showed the bell alone. Its tag's state badge is the bell and its bubble,
    "Needs you" (AGENT_STUDIO.md section 17)."""
    waiting = [a["agent"] for a in T2[0]["agents"] if a["state"] == "waiting_owner"]
    assert waiting
    _scene(shell, console, views, local_init_data, [T2[0]], size=(390, 844))
    shell.page.evaluate(PIN)
    _settle(shell)
    seen = shell.page.evaluate("""(ids) => ids.map((id) => {
      const b = window.__stage.querySelector(`button[data-agent='${id}'] [data-badge]`);
      return [b.dataset.badge, b.textContent, b.checkVisibility()]; })""", waiting)
    assert seen == [["bell", "Needs you", True]] * len(waiting), seen
    # section 7: the callout's "!" pulses three times at 1 Hz from the agent's since (a new since restarts it), and not at
    # all under reduced motion
    pulse = """async (reduced) => {
      if (reduced) {
        window.__studio.dispose();
        const s = await window.__make(window.__stage, { reducedMotion: true });
        await new Promise((r) => { const w = () => (s.info().firstFrameMs !== null ? r() : requestAnimationFrame(w)); w(); });
      }
      const snap = structuredClone(window.__snaps[0]);
      snap.at = new Date(Date.parse(snap.at) + 1000).toISOString().replace(".000Z", "Z");
      for (const p of snap.agents) if (p.state === "waiting_owner") p.since = snap.at;
      window.__studio.setSnapshot(snap);
      return [...window.__stage.querySelectorAll("[data-callout]")].map((c) => c.firstChild)
        .filter((bang) => bang.dataset.ring && bang.style.display !== "none")
        .map((bang) => [...new Set(bang.getAnimations().map((a) => `${a.effect.getTiming().iterations}`
          + ` x ${a.effect.getTiming().duration} ms`))]);
    }"""
    assert shell.page.evaluate(pulse, False) == [["3 x 1000 ms"]] * len(waiting)
    assert shell.page.evaluate(pulse, True) == [[]] * len(waiting)
    _clean(shell)


# each station chip's top, its row's top (centred on its anchor) and its level's ceiling over the anchor, in stage px (the
# engine's camera and anchors through the zoom V)
CEILINGS = """async () => {
  const abi = await import("/static/studio/engine/abi.js");
  const { STATIONS, LEVEL_H } = await import("/static/studio/engine/layout.js");
  const x = window.__wasm.exports;
  const f = new Float32Array(x.memory.buffer, x.eng_out_ptr(), x.eng_out_len());
  const c = f.subarray(abi.OUT.camera, abi.OUT.camera + 32);
  const s = window.__stage.getBoundingClientRect();
  const z = window.__studio.zoom();
  const sy = z.scale * c[21] * c[5] * s.height / 2;
  return STATIONS.map((st, i) => {
    const y = z.scale * f[abi.OUT.anchors + 3 * (abi.ANCHOR.stations + i) + 1] + z.y;
    const chip = window.__stage.querySelector(`button[data-station='${st.id}']`).firstChild;
    const r = chip.getBoundingClientRect();
    return { id: st.id, shown: chip.checkVisibility({ visibilityProperty: true }), top: r.top - s.top, y,
      row: y - r.height / 2, ceiling: y - ((st.level + 1) * LEVEL_H - st.anchor[1]) * sy };
  });
}"""
# the zoom (2.5x: L1's station icons) and pan that put the counter's ('You') anchor 4 px over the stage's bottom: its own
# row is cut
EDGE = """async () => {
  const abi = await import("/static/studio/engine/abi.js");
  const x = window.__wasm.exports;
  const f = new Float32Array(x.memory.buffer, x.eng_out_ptr(), x.eng_out_len());
  const o = abi.OUT.anchors + 3 * (abi.ANCHOR.stations + abi.STATION.indexOf("owner"));
  const [w, h] = [window.__stage.clientWidth, window.__stage.clientHeight];
  window.__studio.setZoom(2.5, 0, 0);
  window.__studio.panBy(w / 2 - 2.5 * f[o], h - 4 - 2.5 * f[o + 1]);
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  return h;
}"""


@pytest.mark.parametrize("size", [(390, 844), (1280, 800)])
def test_a_station_chip_never_climbs_over_its_levels_ceiling(shell, console, views, local_init_data, size):
    """The judge's round 2 (C6): at 390 x 844 the 'You' chip climbed one level, onto DRAFTING's rug over the counter. A
    station chip moved up for room stays under its level's ceiling over its anchor: its top is on its own row or below the
    ceiling (the ledger's anchor is above the building: no ceiling), or it hides (keeping its button). Checked as placed,
    and with the zoom putting the counter's anchor 4 px over the stage's bottom, where its own row has no room. L1: the
    worded chips are a floor stop's, each level's in turn; the building's icons from 2.5x."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], size=size)
    if size[0] >= 980:
        _wide(shell)
    else:
        shell.page.evaluate(PIN)
    shell.page.wait_for_timeout(1800)
    _settle(shell)
    chips = []
    for level in LEVELS:
        _stop(shell, "floor", level)
        chips += [c for c in shell.page.evaluate(CEILINGS) if c["shown"] and c["id"] != "ledger"]
    assert chips, chips
    assert [c for c in chips if c["top"] < min(c["row"], c["ceiling"]) - 1] == [], chips
    _stop(shell, "building", None)
    height = shell.page.evaluate(EDGE)
    (owner,) = [c for c in shell.page.evaluate(CEILINGS) if c["id"] == "owner"]
    assert height - 8 < owner["y"] < height - 1, (height, owner)                  # the anchor in view, its row cut
    assert not owner["shown"] or owner["top"] >= min(owner["row"], owner["ceiling"]) - 1, owner
    _clean(shell)


def test_a_phone_names_the_focused_levels_mark_at_the_floor_and_agent_stops(shell, console, views, local_init_data):
    """The judge's round 2 (C18): on a phone no level's name showed anywhere. Under 980 px the marks drop the name but the
    focused level's at the floor and agent stops (the agent stop's camera leaves the marks off the stage: none shows there);
    the building stop names none."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], size=(390, 844))
    shell.page.evaluate(PIN)
    _settle(shell)
    named = ("() => [...window.__stage.querySelectorAll('button[data-level]')].filter((b) => b.checkVisibility()"
             " && b.firstChild.children[2].checkVisibility()).map((b) => b.dataset.level)")
    assert shell.page.evaluate(named) == []
    body = shell.page.evaluate("() => window.__read(['bodies']).fam.bodies")[AGENTS.index("analyst")]
    _stop(shell, "floor", "bench")
    assert shell.page.evaluate(named) == ["bench"]
    _stop(shell, "agent", "analyst")
    assert set(shell.page.evaluate(named)) <= {LEVELS[round(body[1] / LEVEL_H)]}
    _stop(shell, "building", None)
    assert shell.page.evaluate(named) == []
    _clean(shell)


def test_the_bots_x_ray_shares_their_bodies_a_rooms_pools_keep_its_hues_and_a_floor_stop_drops_its_levels_glass(
        shell, console, views, local_init_data):
    """The judge's round 2: (fix 1, now section 17) the outline meshes are gone: the bots' x-ray draws over the bot bodies' own
    geometry and matrices, first (renderOrder -2); (fix 3, C12) an interior pool brightens what it falls on, dst (1 + src)
    with src premultiplied, so a rug keeps its hue instead of washing out; (fix 4) the floor and agent stops draw no front
    glass or mullion at or above the focused level's floor: the room is not caged. The building stop draws them all."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    probe = f"""async () => {{
      const {{ drawn }} = await ({DRAWN})();
      const by = (n) => drawn.find((m) => m.name === n);
      const front = (n) => {{  // the highest drawn vertex on the front face (z at or past the glass)
        const g = by(n).geometry;
        const p = g.attributes.position;
        let hi = -Infinity;
        for (let i = 0; i < Math.min(g.index.count, g.drawRange.count); i += 1) {{
          const v = g.index.getX(i);
          if (p.getZ(v) >= {BUILDING["depth"]} - 1e-3) hi = Math.max(hi, p.getY(v));
        }}
        return hi;
      }};
      const get = (n) => drawn[0].parent.getObjectByName(n);
      const [x, b] = [get("xray-bots"), get("bot-body")];
      return {{ hulls: ["hull-bodies", "hull-heads"].map((n) => Boolean(get(n))),
        xray: [x.geometry === b.geometry, x.instanceMatrix === b.instanceMatrix, x.renderOrder, b.count],
        pools: ["blendSrc", "blendDst", "premultipliedAlpha"].map((k) => by("pools").material[k]),
        front: [front("cage"), front("glass")] }};
    }}"""
    building = shell.page.evaluate(probe)
    assert building["hulls"] == [False, False] and building["xray"] == [True, True, -2, 7], building
    assert building["pools"] == [208, 201, True], building                    # DstColorFactor, OneFactor
    assert min(building["front"]) > BUILDING["parapet_y"] - 0.01, building     # the deck's balustrade drawn
    _stop(shell, "floor", "bench")
    floor = shell.page.evaluate(probe)
    assert max(floor["front"]) < 3 * LEVEL_H - 0.2, floor                      # nothing from BENCH's floor up
    _clean(shell)


def test_station_chips_are_icons_at_the_building_stop_and_a_floor_stop_tags_only_its_levels_agents(shell, console, views,
                                                                                                    local_init_data):
    """The judge's round 3: (fix 5) eight worded station chips crowded the wide building stop: there a station chip is its
    icon at every width, its words show at the floor stop. (fix 4) A lower level's pip floated on the focused floor plate:
    at the floor and agent stops only the focused level's agents carry a tag, as only its callouts show. L1's tiers: the
    building's chips are none at its overview and icons from 2.5x, its tags from 1.5x (here about the stage's centre)."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    _wide(shell)
    shell.page.wait_for_timeout(1800)
    centre = [c / 2 for c in shell.page.evaluate(BOX)[2:]]
    seen = """() => ({
      chips: [...window.__stage.querySelectorAll("button[data-station]")].filter((b) => b.firstChild
        .checkVisibility({ visibilityProperty: true })).map((b) => b.dataset.station),
      words: [...window.__stage.querySelectorAll("button[data-station]")].filter((b) => b.querySelector("[data-label]")
        .checkVisibility({ visibilityProperty: true })).map((b) => b.dataset.station),
      tags: [...window.__stage.querySelectorAll("button[data-agent]")].filter((b) => b.querySelector("[data-dot]")
        .checkVisibility({ visibilityProperty: true })).map((b) => b.dataset.agent) })"""
    bodies = shell.page.evaluate("() => window.__read(['bodies']).fam.bodies")
    on_bench = {agent for agent, body in zip(AGENTS, bodies, strict=True) if round(body[1] / LEVEL_H) == 3}
    overview = shell.page.evaluate(seen)
    assert overview["chips"] == overview["words"] == overview["tags"] == [], overview      # BUSIEST: none waits or is blocked
    shell.page.evaluate("(c) => window.__studio.setZoom(1.5, ...c)", centre)
    _settle(shell)
    building = shell.page.evaluate(seen)
    assert building["chips"] == building["words"] == [] and set(building["tags"]) - on_bench, building
    shell.page.evaluate("(c) => window.__studio.setZoom(2.5, ...c)", centre)
    _settle(shell)
    icons = shell.page.evaluate(seen)
    assert icons["chips"] and icons["words"] == [], icons
    _stop(shell, "floor", "bench")
    floor = shell.page.evaluate(seen)
    assert floor["tags"] and set(floor["tags"]) <= on_bench, (floor, on_bench)
    assert floor["words"] == ["kernels"], floor                              # BENCH's one station, in words
    _stop(shell, "agent", "analyst")
    agent = shell.page.evaluate(seen)
    assert "analyst" in agent["tags"] and set(agent["tags"]) <= on_bench, (agent, on_bench)
    _clean(shell)


# at a stop: each agent's and station's world height, engine anchor (unzoomed stage px, on) and whether it is in the stage;
# an agent's button: accessible name, displayed, box and whether its pip shows
CUT_TARGETS = """async () => {
  const abi = await import("/static/studio/engine/abi.js");
  const { STATIONS } = await import("/static/studio/engine/layout.js");
  const x = window.__wasm.exports;
  const f = new Float32Array(x.memory.buffer, x.eng_out_ptr(), x.eng_out_len());
  const s = window.__stage.getBoundingClientRect();
  const at = (i) => {
    const o = abi.OUT.anchors + 3 * i;
    return [f[o], f[o + 1], f[o + 2] > 0 && f[o] >= 0 && f[o] <= s.width && f[o + 1] >= 0 && f[o + 1] <= s.height];
  };
  const bodies = window.__read(["bodies"]).fam.bodies;
  return { stage: [s.left, s.top],
    agents: abi.AGENT.map((id, i) => {
      const b = window.__stage.querySelector(`button[data-agent='${id}']`);
      const r = b.getBoundingClientRect();
      return { id, y: bodies[i][1], at: at(abi.ANCHOR.agents + i), label: b.getAttribute("aria-label"),
               shown: b.checkVisibility(), w: r.width, h: r.height,
               pip: b.querySelector("[data-dot]").checkVisibility({ visibilityProperty: true }) };
    }),
    stations: abi.STATION.map((id, i) => ({ id, y: STATIONS[i].anchor[1], at: at(abi.ANCHOR.stations + i) })) };
}"""


def test_a_floor_stop_keeps_other_levels_agents_as_untagged_targets_and_a_tap_never_picks_what_it_cut(
        shell, console, views, local_init_data):
    """The review of round 3: (F3) at BENCH's floor stop the lower levels' agents, drawn under the cut, lost their whole
    button with their pip: each keeps its button (its accessible name, the tab order, a 44 px box) with no visible part.
    (F2) A tap at the anchor of an agent or a station the cut removed picked it: an anchor above the cut is off for the
    hit test as for the labels."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    _wide(shell)
    shell.page.wait_for_timeout(1800)                                    # the checkpoint's delivery is over
    _stop(shell, "floor", "bench")
    seen = shell.page.evaluate(CUT_TARGETS)
    cut = 4 * LEVEL_H - 0.3                                              # BENCH is level 3
    level = {a["id"]: round(a["y"] / LEVEL_H) for a in seen["agents"]}
    lower = [a for a in seen["agents"] if level[a["id"]] < 3 and a["at"][2]]
    bench = [a for a in seen["agents"] if level[a["id"]] == 3 and a["at"][2]]
    assert lower and bench, seen
    names = dict(zip(AGENTS, NAMES, strict=True))
    untargeted = [a for a in lower if not (a["shown"] and a["label"].startswith(names[a["id"]] + ", ") and a["w"] >= 44
                                           and a["h"] >= 44 and not a["pip"])]
    untagged = [a for a in bench if not a["pip"]]
    gone = [("agent", a) for a in seen["agents"] if level[a["id"]] > 3 and a["at"][2]]
    gone += [("station", s) for s in seen["stations"] if s["y"] > cut and s["at"][2]]
    assert {a["id"] for kind, a in gone if kind == "agent"} >= {"reporter", "critic"}, gone
    picked = []
    for kind, item in gone:
        shell.page.evaluate("() => { window.__picks.length = 0; }")
        shell.page.mouse.click(seen["stage"][0] + item["at"][0], seen["stage"][1] + item["at"][1])
        picked += [p for p in shell.page.evaluate("() => window.__picks") if p == {"kind": kind, "id": item["id"]}]
    assert (untargeted, untagged, picked) == ([], [], []), (untargeted, untagged, picked)
    # back at the building's overview (L1) every agent in view keeps its displayed 44 px button, and none shows a pip:
    # BUSIEST has no agent waiting for the owner or blocked; from 1.5x every one in view shows its pip again
    _stop(shell, "building", None)
    back = [a for a in shell.page.evaluate(CUT_TARGETS)["agents"] if a["at"][2]]
    assert back and [a["id"] for a in back if a["pip"] or not (a["shown"] and a["w"] >= 44 and a["h"] >= 44)] == [], back
    box = shell.page.evaluate(BOX)
    shell.page.evaluate("([w, h]) => window.__studio.setZoom(1.5, w / 2, h / 2)", box[2:])
    _settle(shell)
    w, h = box[2:]
    inside = [a for a in shell.page.evaluate(CUT_TARGETS)["agents"] if a["at"][2]
              and 2 <= 1.5 * a["at"][0] - 0.25 * w <= w - 2 and 2 <= 1.5 * a["at"][1] - 0.25 * h <= h - 2]
    assert inside and [a["id"] for a in inside if not a["pip"]] == [], inside
    _clean(shell)


def test_head_worn_props_are_dark_on_the_light_head_and_the_night_facade_spills_light_onto_the_plaza(shell, console, views,
                                                                                                     local_init_data):
    """The judge's round 3: (fix 3) the intake's headset and the researcher's glasses were cream on a cream head; section 17's
    bots wear no prop (their families are hidden) and their visor is the dark --eye (x0.6 at night) in both lab themes. (fix
    7) No light left the glass at night: lab-night lays one long --lamp spill on the plaza in front of the facade, besides the
    bollards' and the door's; lab-day none."""
    shell.page.route("**/static/lab.css", lambda route: route.fulfill(status=200, content_type="text/css; charset=utf-8",
                                                                     body=LAB_CSS))
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    shell.page.evaluate("() => new Promise((r) => { const l = document.createElement('link'); l.rel = 'stylesheet';"
                        " l.href = '/static/lab.css'; l.addEventListener('load', r); document.head.append(l); })")
    probe = f"""async () => {{
      const {{ drawn }} = await ({DRAWN})();
      const by = (n) => drawn.find((m) => m.name === n);
      const v = by("bot-visor");
      const probe = document.createElement("i");  // --eye as the scene reads it (a probe's computed colour)
      probe.style.color = "var(--eye)";
      window.__stage.append(probe);
      const eye = new v.material.color.constructor().setStyle(getComputedStyle(probe).color);
      probe.remove();
      const k = Number(getComputedStyle(document.documentElement).getPropertyValue("--scene-night").trim() || 0) > 0 ? 0.6 : 1;
      const s = by("spills");
      return {{ worn: ["prop_headset", "prop_glasses"].filter((n) => by(n)),
        visor: Array.from({{ length: v.count }}, (_, i) => Math.max(Math.abs(v.instanceColor.getX(i) - k * eye.r),
          Math.abs(v.instanceColor.getY(i) - k * eye.g), Math.abs(v.instanceColor.getZ(i) - k * eye.b))),
        spills: s ? Array.from({{ length: s.count }}, (_, i) => {{
          const e = s.instanceMatrix.array.subarray(16 * i, 16 * i + 16);
          return [e[14], Math.hypot(e[0], e[1], e[2])];
        }}) : [] }};
    }}"""
    seen = {}
    for theme in ("lab-day", "lab-night"):
        before = _frames(shell)
        shell.page.evaluate(f"() => document.documentElement.setAttribute('data-theme', '{theme}')")
        shell.page.wait_for_function(f"() => window.__studio.info().frames > {before}")
        seen[theme] = shell.page.evaluate(probe)
        assert seen[theme]["worn"] == [] and seen[theme]["visor"] and max(seen[theme]["visor"]) < 1e-3, (theme, seen[theme])
    assert seen["lab-day"]["spills"] == [], seen
    facade = [s for s in seen["lab-night"]["spills"] if s[0] > BUILDING["depth"] + 0.6 and s[1] >= BUILDING["floor_x"] / 2]
    assert len(facade) == 1, seen
    _clean(shell)


def test_a_floor_stop_cuts_above_its_level_the_agent_stop_above_the_agent_and_the_building_stop_nothing(
        shell, console, views, local_init_data):
    """Sections 2.2 and 2.3: one global clipping plane y < (l + 1) LEVEL_H - 0.3 at the floor stop of level l, at the
    agent's foot + LEVEL_H - 0.3 at its stop, none at the building stop; the level chips above the cut are hidden."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], size=(390, 844))
    shell.page.evaluate(PIN)
    _settle(shell)
    planes = f"""async () => {{ const {{ renderer }} = await ({DRAWN})();
      return {{ planes: renderer.clippingPlanes.map((p) => [p.normal.x, p.normal.y, p.normal.z, p.constant]),
        marks: [...window.__stage.querySelectorAll("button[data-level]")].filter((b) => b.checkVisibility())
          .map((b) => b.dataset.level) }}; }}"""
    seen = {"building": shell.page.evaluate(planes)}
    for kind, ident in (("floor", "bench"), ("agent", "analyst"), ("building", None)):
        _stop(shell, kind, ident)
        seen[kind if kind != "building" else "back"] = shell.page.evaluate(planes)
    cut = 4 * LEVEL_H - 0.3                                            # BENCH is level 3; the analyst works on BENCH
    assert seen["building"]["planes"] == [] and seen["back"]["planes"] == [], seen
    for stop in ("floor", "agent"):
        (plane,) = seen[stop]["planes"]
        assert plane[:3] == [0, -1, 0] and plane[3] == pytest.approx(cut, abs=1e-3), (stop, plane)
    assert "bench" in seen["floor"]["marks"] and not {"press", "review"} & set(seen["floor"]["marks"]), seen["floor"]
    assert sorted(seen["back"]["marks"]) == sorted(LEVELS)
    _clean(shell)


def test_each_tier_draws_what_section_8_gives_it_within_60_calls_40k_triangles_and_no_texture_below_high(
        shell, console, views, local_init_data):
    """Section 8 at the busiest checkpoint: low no additive pools, no glass panes, the site cut to its ground and paths (fewer
    calls than medium); every tier the x-ray pass, no tone mapping and sRGB output, at most 60 calls and 40k triangles. No
    tier has a shadow map nor any texture (the review of round 3, F1: high's 1024 map cast nothing, and one that casts the
    furniture casts the levels the floor and agent stops cut through the floors under them): the blobs and the contact
    shadow are every tier's shadows."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    seen = shell.page.evaluate(f"""async () => {{
      const out = {{}};
      for (const quality of ["high", "medium", "low"]) {{
        window.__studio.dispose();
        const s = await window.__make(window.__stage, {{ quality }});
        s.setTime(0);  // L-144: the same instant in each tier (the bots' asset makes the first frame's moment vary)
        await new Promise((r) => {{ const w = () => (s.info().firstFrameMs !== null ? r() : requestAnimationFrame(w)); w(); }});
        const {{ drawn, renderer }} = await ({DRAWN})();
        const site = drawn.find((m) => m.name === "site").geometry;
        out[quality] = {{ info: s.info(), names: [...new Set(drawn.map((m) => m.name))],
          site: [Math.min(site.drawRange.count, site.index.count), site.index.count], shadow: renderer.shadowMap.enabled,
          textures: renderer.info.memory.textures,
          tone: renderer.toneMapping, space: renderer.outputColorSpace }};
      }}
      return out;
    }}""")
    for quality, row in seen.items():
        print(f"{quality}: {row['info']['drawCalls']} draw calls, {row['info']['triangles']} triangles, textures"
              f" {row['textures']}, site {row['site'][0]}/{row['site'][1]} indices")
        assert 0 < row["info"]["drawCalls"] <= 60 and 0 < row["info"]["triangles"] <= 40_000, (quality, row["info"])
        assert {"xray-bots", "bot-body", "poche", "floors", "furniture", "site", "strips"} <= set(row["names"]), quality
        assert (row["tone"], row["space"]) == (0, "srgb")
    high, medium, low = seen["high"], seen["medium"], seen["low"]
    # no shadow map and no texture: the procedural bots (section 17) need none
    assert [(row["shadow"], row["textures"]) for row in seen.values()] == [(False, 0)] * 3, seen
    assert {"pools", "glass"} <= set(high["names"]) and {"pools", "glass"} <= set(medium["names"])
    assert not {"pools", "glass"} & set(low["names"]) and low["site"][0] < low["site"][1] == medium["site"][0]
    # high draws what medium draws (its pixel ratio and MSAA aside)
    assert (high["info"]["drawCalls"], high["info"]["triangles"]) == (medium["info"]["drawCalls"], medium["info"]["triangles"])
    assert low["info"]["drawCalls"] < medium["info"]["drawCalls"]
    _clean(shell)


@pytest.mark.parametrize("size", [(390, 328), (1280, 368)])
def test_a_stage_under_400_px_tall_shows_only_the_level_marks_and_the_agents_pips(shell, console, views, local_init_data,
                                                                                    size):
    """E2E-6: the Run page's mini studio (200 px tall on a phone, 280 px wide) drew agent dots over the level and station
    labels. Under 400 px of stage height only the level marks (▽ and the badge) and the agents' 10 px pips show; the station
    chips, run strings, callouts and the datum go; a station keeps its button and accessible name. L1: at the building's
    overview no pip shows (BUSIEST has no agent waiting or blocked); from 1.5x the agents in view show theirs, alone."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], size=size)
    seen = shell.page.evaluate(LABELS)
    assert seen["stage"][1] < 400, seen["stage"]
    assert {b["kind"] for b in seen["boxes"]} == {"level"}, seen["boxes"]
    shell.page.evaluate("([w, h]) => window.__studio.setZoom(1.5, w / 2, h / 2)", seen["stage"])
    _settle(shell)
    seen = shell.page.evaluate(LABELS)
    assert {b["kind"] for b in seen["boxes"]} == {"level", "agent"}, seen["boxes"]
    assert _overlaps(seen["boxes"]) == []
    agents = [b for b in seen["boxes"] if b["kind"] == "agent"]
    assert agents and all(b["r"] - b["l"] <= 10.5 for b in agents), agents       # the pip alone
    assert all(b["r"] - b["l"] <= 48 for b in seen["boxes"] if b["kind"] == "level"), seen["boxes"]
    chips = shell.page.evaluate("() => [...window.__stage.querySelectorAll('button[data-station]')]"
                                ".map((b) => b.getAttribute('aria-label'))")
    assert len(chips) == 9 and all(chips)
    assert shell.page.evaluate("() => window.__stage.querySelector('[data-datum]').checkVisibility()") is False
    _clean(shell)


@pytest.mark.parametrize("size", [(390, 664), (1280, 800)])
def test_in_the_2d_tier_every_label_is_inside_the_stage_and_none_covers_another(shell, console, views, local_init_data, size):
    """E2E-7: in the 2D tier an agent's name label ran past the stage's right edge. L1: the 2D tier follows the tiers, so
    the names show from 1.5x at the building (here about the stage's centre: the agents in view) and at the floor stop
    (every level's agents in 2D: the elevation has no cut)."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], size=size, refuse_webgl=True, wait=READY_2D)
    shell.page.wait_for_function("() => window.__studio.info().frames > 0")
    if size[0] >= 980:
        _wide(shell)
    else:
        shell.page.evaluate(PIN)
        _settle(shell)
    shell.page.evaluate("() => document.fonts.ready")
    _settle(shell)
    box = shell.page.evaluate(BOX)
    shell.page.evaluate("([w, h]) => window.__studio.setZoom(1.5, w / 2, h / 2)", box[2:])
    _settle(shell)
    for stop in (None, ("floor", "bench")):
        if stop:
            _stop(shell, *stop)
        seen = shell.page.evaluate(LABELS)
        width, height = seen["stage"]
        assert _overlaps(seen["boxes"]) == []
        for b in seen["boxes"]:
            assert b["l"] >= -0.5 and b["t"] >= -0.5 and b["r"] <= width + 0.5 and b["b"] <= height + 0.5, b
        # every agent whose anchor is in view (its button displayed) is named, at 1.5x and at the floor stop alike
        in_view = set(shell.page.evaluate("() => [...window.__stage.querySelectorAll('button[data-agent]')]"
                                          ".filter((b) => b.checkVisibility()).map((b) => b.dataset.agent)"))
        named = {b["id"] for b in seen["boxes"] if b["kind"] == "agent" and b["r"] - b["l"] > 20}
        assert named and named == in_view, (stop, named, in_view)
    _clean(shell)


def test_each_state_with_an_icon_shows_its_badge_at_the_building_stop(shell, console, views, local_init_data):
    """CONSOLE_DESIGN.md sections 3.4 and 4.5: the state shows as pose, badge icon and label, so a status colour is never
    alone; a flag's icon stands in when the state has none, a thinking agent shows a "…", and the bubbles of section 17
    ("Needs you", "Stuck", "Done") sit beside the bell, the circle-x and the check."""
    snap = copy.deepcopy(BUSIEST[2])
    at = snap["at"]
    retry = [{"kind": "retrying", "label": "retry 2", "run_id": None, "step_id": None, "since": at}]
    for agent, state in zip(snap["agents"], ["waiting_owner", "blocked", "paused", "thinking", "queued", "done", "working"],
                            strict=True):
        agent.update(state=state, since=at, activities=[_activity(snap, state, at)], flags=retry if state == "working" else [])
    alert = [copy.deepcopy(snap) for _ in ("degraded", "provider_degraded")]
    for one, kind in zip(alert, ("degraded", "provider_degraded"), strict=True):         # a working agent has no icon of its own
        one["agents"][6]["flags"] = [{**retry[0], "kind": kind, "label": kind}]
    _scene(shell, console, views, local_init_data, [snap, _quiet_lab(), *alert])
    badges = """() => [...window.__stage.querySelectorAll("button[data-agent] [data-badge]")].map((b) =>
      b.checkVisibility() ? [b.dataset.badge, Boolean(b.querySelector("svg")), b.textContent] : null)"""
    assert shell.page.evaluate(badges) == [["bell", True, "Needs you"], ["circle-x", True, "Stuck"], ["pause", True, ""],
                                           ["brain", True, "…"], ["hourglass", True, ""], ["circle-check", True, "Done"],
                                           ["rotate-ccw", True, ""]]
    # the judge's round 1 (C7): a blocked agent's icon is edged in --status-critical, a waiting one's in --status-warning
    edges = shell.page.evaluate("""() => {
      const probe = document.createElement("i");
      document.body.append(probe);
      const token = (t) => { probe.style.color = `var(${t})`; return getComputedStyle(probe).color; };
      const edge = (a) => getComputedStyle(window.__stage.querySelector(`button[data-agent='${a}'] [data-badge]`)).borderTopColor;
      const out = [edge("intake"), edge("planner"), edge("researcher"), token("--status-warning"), token("--status-critical"),
                   token("--line")];
      probe.remove();
      return out; }""")
    assert edges[:3] == [edges[3], edges[4], edges[5]] and len(set(edges[3:])) == 3, edges
    shell.page.evaluate("() => window.__studio.setSnapshot(window.__snaps[1])")
    assert shell.page.evaluate(badges) == [None] * 7                                # idle: no badge
    for n in (2, 3):
        shell.page.evaluate("(n) => window.__studio.setSnapshot(window.__snaps[n])", n)
        assert shell.page.evaluate(badges)[6] == ["triangle-alert", True, ""]
    shell.page.evaluate("() => window.__studio.setSnapshot(window.__snaps[0])")
    row = shell.page.evaluate("""() => [...window.__stage.querySelectorAll("button[data-agent]")].map((b) => {
      const [dot, badge] = [b.querySelector("[data-dot]"), b.querySelector("[data-badge]")];
      const [d, g] = [dot.getBoundingClientRect(), badge.getBoundingClientRect()];
      return [Boolean(dot), g.top < d.bottom && g.left >= d.right - 0.5]; })""")
    assert row == [[True, True]] * 7, row                                           # one row: the badge sits beside its dot
    _clean(shell)


def test_the_loop_draws_at_most_30_fps_of_looping_motion_none_while_deactivated_and_none_once_quiet(
        shell, console, views, local_init_data, telegram_stub):
    shell.page.add_init_script(telegram_stub())
    still = copy.deepcopy(QUIET[2])                                     # the quiet lab: no run, every agent idle
    for agent in still["agents"]:
        agent.update(state="idle", activities=[], flags=[])
    still["runs"] = []
    still["transients"] = []
    for station in still["stations"]:
        if station["station"] == "dag_board":
            station["detail"] = {"runs": []}
    _scene(shell, console, views, local_init_data, [LOOPING[2], still])
    shell.page.wait_for_timeout(1800)                                    # the checkpoint's 1600 ms handoff is over
    rate = shell.page.evaluate("""async () => {
      const [a, t] = [window.__studio.info().frames, performance.now()];
      await new Promise((r) => setTimeout(r, 1000));
      return (window.__studio.info().frames - a) * 1000 / (performance.now() - t);
    }""")
    assert 5 <= rate <= 32, rate          # looping motion only: 30 fps (the cap allows 2 ms of a vsync interval)
    shell.page.evaluate("() => window.__sdk.fire('deactivated')")
    _settle(shell)
    paused = _frames(shell)
    shell.page.wait_for_timeout(400)
    assert _frames(shell) == paused
    shell.page.evaluate("() => window.__sdk.fire('activated')")
    shell.page.wait_for_function(f"() => window.__studio.info().frames > {paused}")
    shell.page.evaluate(HIDE)                                            # the page hidden: no frame until it shows again
    _settle(shell)
    hidden = _frames(shell)
    shell.page.wait_for_timeout(400)
    assert _frames(shell) == hidden
    shell.page.evaluate(SHOW)
    shell.page.wait_for_function(f"() => window.__studio.info().frames > {hidden}")
    shell.page.evaluate("() => window.__studio.setSnapshot(window.__snaps[1])")
    shell.page.wait_for_timeout(2500)                                    # the quiet lab: the bots breathe (section 17)
    assert _rate(shell) <= 32                                            # at 30 fps or less
    assert sum(row["present"] for row in shell.page.evaluate("() => window.__studio.levels()")) == 7
    _clean(shell)


def test_replay_follows_set_time_forward_and_back(shell, console, views, local_init_data):
    golden = json.loads((ROOT / "contracts" / "golden" / "studio_scenario_t2_ab_test.v1.json").read_text(encoding="utf-8"))
    points = [cp["snapshot"] for cp in golden["checkpoints"]]
    start = _later(points[0]["at"], -1)
    timeline = {"run_id": points[0]["runs"][0]["run_id"], "start": start, "end": _later(points[-1]["at"], 1),
                "keyframes": [{"at": p["at"], "seq": i, "agents": p["agents"], "stations": p["stations"],
                               "transients": p["transients"]} for i, p in enumerate(points)]}
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    ms = [int((datetime.fromisoformat(p["at"]) - datetime.fromisoformat(start)).total_seconds() * 1000) for p in points]
    words = {"waiting_owner": "needs you", "handing_off": "handing off"}
    shell.page.evaluate(f"() => window.__studio.setTimeline({json.dumps(timeline)})")
    for k in (2, 4, 0, 3):                                                # forward, then back, then forward again
        shell.page.evaluate(f"() => window.__studio.setTime({ms[k]})")
        _settle(shell)
        labels = [t["label"] for t in shell.page.evaluate(TARGETS)]
        expected = [f"{name}, {words.get(a['state'], a['state'])}" for name, a in zip(NAMES, points[k]["agents"], strict=True)]
        assert [label.split(":")[0].split(", for")[0] for label in labels] == expected, (k, labels)
    assert shell.page.evaluate("() => window.__studio.degraded") is None
    _clean(shell)


# --- motion: CONSOLE_DESIGN.md sections 4.3, 4.5, 4.6 and 7, each end state from a pair of fixture snapshots -------------

def test_waiting_agents_take_the_lit_counter_slots_by_since_then_index_and_a_fourth_queues_as_plus_n(
        shell, console, views, local_init_data):
    a = T2[0]                                                            # the planner waits for the owner since a's instant
    planner = next(p for p in a["agents"] if p["agent"] == "planner")
    assert planner["state"] == "waiting_owner" and planner["since"] == a["at"]
    gate = planner["activities"][0]
    _scene(shell, console, views, local_init_data, [a])
    at = _later(a["at"], 3)
    # the critic since +1 s, the researcher and the data engineer both since +2 s: the researcher (index 2) goes first
    deltas = [_presence(a, agent, at, "waiting_owner", _later(a["at"], s), title=gate["title"], reason=gate["reason"],
                        gate_id=gate["gate_id"], targets=list(gate["targets"]))
              for agent, s in (("critic", 1), ("researcher", 2), ("data_engineer", 2))]
    shell.page.evaluate("(d) => d.forEach((x) => window.__studio.applyDelta(x))", deltas)
    slot = [NODES[NODE["counter"] + k] for k in range(3)]
    _reach(shell, {1: slot[0], 6: slot[1], 2: slot[2], 3: NODES[NODE["queue"]]})
    lamps = shell.page.evaluate("() => window.__read(['slot_lamps']).fam.slot_lamps")
    assert [lamp[3] for lamp in lamps] == [1, 6, 2]                     # each slot lamp in its agent's colour: --c2, --c7, --c3
    lobby = next(row for row in shell.page.evaluate("() => window.__studio.levels()") if row["level"] == "lobby")
    assert lobby["waiting"] == 4
    more = shell.page.evaluate("""() => { const b = window.__stage.querySelector("button[data-station='owner']");
      const m = b.querySelector("[data-more]");
      return [m && m.checkVisibility() ? m.textContent : null, b.getAttribute("aria-label")]; }""")
    assert more[0] == "+1" and "+1" in more[1], more                    # the fourth queues behind: "+n" at the counter
    _clean(shell)


def test_a_cross_level_handoff_rides_the_shaft_and_the_critic_reviews_on_its_targets_level(shell, console, views,
                                                                                         local_init_data):
    a, b = T2[1], T2[2]                                                  # the analyst hands result.json to the critic
    deltas = _deltas(a, b)
    handoff = deltas[0][1]["transient"]
    assert (handoff["kind"], handoff["source"], handoff["target"], handoff["artifact_kinds"]) == (
        "handoff", "analyst", "critic", ["result.json"])
    critic = next(p for p in b["agents"] if p["agent"] == "critic")
    assert critic["state"] == "reviewing" and critic["activities"][0]["targets"][0] == "analyst"
    _scene(shell, console, views, local_init_data, [a])
    samples = _stepped(shell, a["at"], deltas, handoff["duration_ms"] + 400, ["capsule_vial", "spine_segments"])
    lift = BUILDING["lift"]["x"]
    vials = [p for s in samples for p in s["fam"].get("capsule_vial", [])]
    riding = [p[1] for p in vials if abs(p[0] - lift) < 0.01]
    assert len(riding) >= 3 and riding == sorted(riding) and riding[0] < 4 * LEVEL_H < riding[-1], riding   # up the shaft
    assert any(abs(x - lift) < 0.01 and slot == ACCENT for s in samples for x, _, _, slot in s["fam"]["spine_segments"])
    dst = DESK["critic"]
    assert _near(vials[-1], [dst[0], dst[1] + CARRY, dst[2]], 0.3), vials[-1]     # it lands on the critic's desk
    assert "capsule_vial" not in samples[-1]["fam"]                              # and is gone after its 1600 ms
    side = [DESK["analyst"][0] + SIDE[0], DESK["analyst"][1], DESK["analyst"][2] + SIDE[1]]
    assert _near(_reach(shell, {6: side})[6], side)                     # the critic leans over the analyst's side slot
    move = {"kind": "floor_move", "agent": "critic", "from": "review", "to": "bench"}
    assert move in shell.page.evaluate("() => window.__events")
    _clean(shell)


def test_a_delivery_drops_down_the_chute_to_the_counter(shell, console, views, local_init_data):
    a, b = L3[1], L3[2]                                                  # the reporter delivers report.md
    deltas = _deltas(a, b)
    delivery = deltas[0][1]["transient"]
    assert (delivery["kind"], delivery["target"], delivery["artifact_kinds"]) == ("delivery", "owner", ["report.md"])
    _scene(shell, console, views, local_init_data, [a])
    samples = _stepped(shell, a["at"], deltas, delivery["duration_ms"] + 400, ["capsule_folio", "spine_segments"])
    chute = BUILDING["chute"]["x"]
    folios = [p for s in samples for p in s["fam"].get("capsule_folio", [])]
    falling = [p[1] for p in folios if abs(p[0] - chute) < 0.01]
    assert len(falling) >= 3 and falling == sorted(falling, reverse=True) and falling[0] - falling[-1] > 6, falling
    assert any(abs(x - chute) < 0.01 and slot == ACCENT for s in samples for x, _, _, slot in s["fam"]["spine_segments"])
    dst = SPOT["owner"]
    assert _near(folios[-1], [dst[0], dst[1] + CARRY, dst[2]], 0.3), folios[-1]   # it reaches the You counter
    assert "capsule_folio" not in samples[-1]["fam"]
    _clean(shell)


def test_the_quiet_lab_goes_dark_from_the_roof_down_but_the_lobby_and_draws_no_frame_after_the_fade(
        shell, console, views, local_init_data):
    a = QUIET[2]                                                         # the reporter works, one run in scope
    b = copy.deepcopy(a)
    b["at"] = _later(a["at"], 1)
    for agent in b["agents"]:
        if agent["state"] != "idle":
            agent.update(state="idle", since=b["at"], activities=[], flags=[])
    b["runs"], b["transients"] = [], []
    for station in b["stations"]:
        if station["station"] == "dag_board":
            station["detail"] = {"runs": []}
    _scene(shell, console, views, local_init_data, [a])
    samples = _play(shell, _deltas(a, b), 2400, [])
    dark = [next(s["t"] for s in samples if s["lights"][level] <= 1e-6) for level in range(1, 6)]
    assert dark == sorted(dark, reverse=True) and dark[0] - dark[-1] > 900, dark   # REVIEW first, DRAFTING last, ~300 ms apart
    assert all(abs(s["lights"][0] - 0.3) < 1e-6 for s in samples)       # the lobby stays lit
    shell.page.wait_for_timeout(2500)                                    # the fade and the reporter's walk to the window end
    assert _rate(shell) <= 32                                            # then the bots' breathing alone (section 17)
    assert shell.page.evaluate("() => window.__read([]).lights") == pytest.approx([0.3, 0, 0, 0, 0, 0], abs=1e-6)
    _clean(shell)


def test_reduced_motion_starts_low_cuts_positions_draws_no_arcs_and_a_quiet_second_draws_no_frame(
        shell, console, views, local_init_data):
    shell.page.emulate_media(reduced_motion="reduce")                    # prefers-reduced-motion, which the session passes on
    a, b = T2[0], T2[1]                                                  # a handoff on BENCH (an arc), then a thinking analyst
    _scene(shell, console, views, local_init_data, [a])
    assert shell.page.evaluate("() => [window.__studio.tier, window.__studio.degraded]") == ["low", None]
    deltas = _deltas(a, b)
    handoff = deltas[0][1]["transient"]
    assert (handoff["source"], handoff["target"]) == ("data_engineer", "analyst")
    samples = _play(shell, deltas, handoff["duration_ms"] + 400, ["capsule_tray"])
    trays = [p for s in samples for p in s["fam"].get("capsule_tray", [])]
    dst = [DESK["analyst"][0], DESK["analyst"][1] + CARRY, DESK["analyst"][2]]
    assert trays and all(max(abs(p[i] - dst[i]) for i in range(3)) < 0.01 for p in trays)   # at its target: no arc
    assert "capsule_tray" not in samples[-1]["fam"]
    _settle(shell)
    frames = _frames(shell)
    shell.page.wait_for_timeout(1000)                                    # a thinking agent loops only with full motion
    assert _frames(shell) == frames
    later = _later(b["at"], 30)               # ahead of the live clock: with full motion the walk would start here
    shell.page.evaluate("(d) => window.__studio.applyDelta(d)", _presence(b, "analyst", later, "working", later,
                                                                       tool="noetrix.search"))
    _settle(shell)
    assert _near(shell.page.evaluate("() => window.__read(['bodies']).fam.bodies[4]"), SPOT["vault"])   # cut, no walk
    _clean(shell)


# --- the measured budgets: CONSOLE_DESIGN.md section 12 -------------------------------------------------------------------

def test_the_busiest_checkpoint_draws_at_most_60_calls_and_40k_triangles_at_the_building_stop_and_with_the_roster(
        shell, console, views, local_init_data):
    assert BUSIEST[:2] == ("t2_ab_test", 4)                              # six agents not idle and a delivery in flight
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    seen = shell.page.evaluate("""async () => {
      const frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      const out = {};
      for (const quality of ["high", "medium", "low"]) {
        window.__studio.dispose();
        const s = await window.__make(window.__stage, { quality });
        await new Promise((r) => { const w = () => (s.info().firstFrameMs !== null ? r() : requestAnimationFrame(w)); w(); });
        const building = s.info();
        const box = window.__stage.getBoundingClientRect();
        s.setRoster(window.__snaps[0].agents.map((a, i) => ({ agent: a.agent, rect: { x: (i % 4) * box.width / 4,
          y: Math.floor(i / 4) * box.height / 2, width: box.width / 4, height: box.height / 2 } })));
        await frame();
        out[quality] = { building, roster: s.info() };
        s.setRoster(null);
      }
      return out;
    }""")
    for quality, row in seen.items():
        print(f"{quality}: building stop {row['building']['drawCalls']} draw calls, {row['building']['triangles']} triangles;"
              f" roster {row['roster']['drawCalls']} draw calls, {row['roster']['triangles']} triangles")
        assert row["roster"]["frames"] > row["building"]["frames"] and row["roster"]["tier"] == quality
        for where in ("building", "roster"):
            if where == "roster" and quality == "low":
                continue                                                 # the low tier draws no figure in a tile
            assert 0 < row[where]["drawCalls"] <= 60 and 0 < row[where]["triangles"] <= 40_000, (quality, where, row)
    _clean(shell)


MEASURE = """async ({ quality, warm, frames }) => {
  window.__studio.dispose();
  const s = await window.__make(window.__stage, { quality });
  const start = s.tier;
  await new Promise((r) => { const w = () => (s.info().firstFrameMs !== null ? r() : setTimeout(w, 20)); w(); });
  // every animation frame fully dirty: setTime(null) forces the camera, anchors, lights and every family's matrices
  let run = true;
  const pump = () => { if (run) { s.setTime(null); requestAnimationFrame(pump); } };
  requestAnimationFrame(pump);
  await new Promise((r) => setTimeout(r, warm));
  window.__work = [];
  const t0 = performance.now();
  await new Promise((r) => { const w = () => (window.__work.length >= frames || performance.now() - t0 > 30000 ? r()
    : setTimeout(w, 50)); w(); });
  run = false;
  const work = window.__work;
  window.__work = null;
  return { start, tier: s.tier, work, info: s.info() };
}"""


@pytest.mark.parametrize("quality", ["auto", "high", "medium", "low"])
def test_frame_time_p95_at_4x_cpu_throttle_is_within_the_tiers_budget(shell, console, views, local_init_data, quality):
    """`high` is measured as high (a chosen quality never steps down; `auto` may step down from a slow high tier and then
    budgets the tier it ended at). The same measurement unthrottled shows the throttle in effect: its p50 at least halves."""
    shell.page.add_init_script(WORK)
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    plain = shell.page.evaluate(MEASURE, {"quality": quality, "warm": 1500, "frames": 120})
    cdp = shell.page.context.new_cdp_session(shell.page)
    cdp.send("Emulation.setCPUThrottlingRate", {"rate": 4})
    try:
        seen = shell.page.evaluate(MEASURE, {"quality": quality, "warm": 1500, "frames": 240})
    finally:
        cdp.send("Emulation.setCPUThrottlingRate", {"rate": 1})
        cdp.detach()
    work = [w for _, w in seen["work"]]
    base = [w for _, w in plain["work"]]
    stamps = [stamp for stamp, _ in seen["work"]]
    gaps = [y - x for x, y in zip(stamps, stamps[1:], strict=False)]
    budget = 33 if seen["tier"] == "low" else 16
    print(f"quality {quality}: tier {seen['start']} -> {seen['tier']}, {len(work)} frames after a 1.5 s warm-up at 4x CPU"
          f" throttle; the scene's own work per frame p50 {_p(work, .5):.1f} ms, p95 {_p(work, .95):.1f} ms, max"
          f" {max(work):.1f} ms (budget {budget}); frame intervals p50 {_p(gaps, .5):.1f} ms, p95 {_p(gaps, .95):.1f} ms;"
          f" {seen['info']['drawCalls']} draw calls; unthrottled p50 {_p(base, .5):.1f} ms ({plain['tier']})")
    assert len(work) >= 200 and len(base) >= 100                         # enough frames for a p95
    assert _p(work, .5) >= 2 * _p(base, .5)                              # the 4x throttle is in effect
    assert seen["tier"] == quality if quality != "auto" else seen["tier"] in ("high", "medium", "low")
    assert seen["start"] == seen["tier"] or quality == "auto"            # a chosen quality is measured as itself
    assert _p(work, .95) <= budget
    _clean(shell)


def test_eng_step_and_a_24_kb_snapshots_ingest_are_within_their_budgets_in_the_page(shell, console, views, local_init_data):
    heavy = _heavy()
    StudioSnapshot.model_validate(heavy)
    size = len(json.dumps(heavy).encode())
    assert 24 * 1024 <= size <= 28 * 1024, size
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    seen = shell.page.evaluate("(h) => window.__bench(h, 200, 2000)", heavy)
    assert seen["degraded"] is None and seen["capsules"] == 96         # 32 handoffs of three capsules, all in flight
    print(f"a {size} B snapshot ({seen['records']} records): encode and eng_ingest p50 {_p(seen['ingest'], .5):.2f} ms,"
          f" p95 {_p(seen['ingest'], .95):.2f} ms (the encode alone p95 {_p(seen['encodeOnly'], .95):.2f} ms), 200 runs;"
          f" eng_step p50 {_p(seen['step'], .5):.2f} ms, p95 {_p(seen['step'], .95):.2f} ms, 2000 steps (timer 0.1 ms)")
    assert _p(seen["ingest"], .95) <= 1.0
    assert _p(seen["step"], .95) <= 0.5
    _clean(shell)


# --- zoom (the lead's studio-zoom contract, M7.md section 30.4 extended: a view transform V(p) = s * p + o) ---------------

# every label's visible box in stage px: a button's visible children (its 44 px target is not a label), else the element
LABELS = """() => {
  const s = window.__stage.getBoundingClientRect();
  const out = [];
  const add = (kind, id, el, parts) => {
    const rs = parts.filter((c) => c.checkVisibility({ visibilityProperty: true })).map((c) => c.getBoundingClientRect())
      .filter((r) => r.width > 0);
    if (!el.checkVisibility() || !rs.length) return;
    out.push({ kind, id, l: Math.min(...rs.map((r) => r.left)) - s.left, t: Math.min(...rs.map((r) => r.top)) - s.top,
              r: Math.max(...rs.map((r) => r.right)) - s.left, b: Math.max(...rs.map((r) => r.bottom)) - s.top });
  };
  for (const b of window.__stage.querySelectorAll("button[data-level]")) add("level", b.dataset.level, b, [...b.children]);
  for (const b of window.__stage.querySelectorAll("button[data-agent]")) add("agent", b.dataset.agent, b, [...b.children]);
  for (const c of window.__stage.querySelectorAll("[data-callout]")) add("callout", c.textContent.slice(0, 12), c, [c]);
  for (const c of window.__stage.querySelectorAll("[data-run]")) add("run", c.textContent, c, [c]);
  for (const b of window.__stage.querySelectorAll("button[data-station]")) add("station", b.dataset.station, b, [...b.children]);
  return { stage: [s.width, s.height], boxes: out };
}"""
DOT = ("(a) => { const r = window.__stage.querySelector(`button[data-agent='${a}'] [data-dot]`).getBoundingClientRect();"
       " const s = window.__stage.getBoundingClientRect();"
       " return [r.left + r.width / 2 - s.left, r.top + r.height / 2 - s.top]; }")
ZOOM = "() => window.__studio.zoom()"


def _overlaps(boxes: list[dict]) -> list[tuple]:
    return [(a["kind"], a["id"], b["kind"], b["id"]) for i, a in enumerate(boxes) for b in boxes[i + 1:]
            if min(a["r"], b["r"]) - max(a["l"], b["l"]) > 1 and min(a["b"], b["b"]) - max(a["t"], b["t"]) > 1]


def test_zoom_clamps_pans_and_reports_through_zoom_and_info(shell, console, views, local_init_data):
    """setZoom clamps the scale to [1, 4], keeps o inside [w (1 - s), 0] x [h (1 - s), 0], panBy moves it only above 1x;
    a non-finite argument is a TypeError; zoom() and info().zoom agree."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    seen = shell.page.evaluate("""() => {
      const z = window.__studio; const w = window.__stage.clientWidth; const h = window.__stage.clientHeight;
      const out = { start: z.zoom() };
      z.panBy(30, 30); out.pan1 = z.zoom();
      z.setZoom(9, w / 2, h / 2); out.max = z.zoom();
      z.setZoom(1, 0, 0); z.setZoom(2, 0, 0); out.corner = z.zoom();
      z.panBy(-5000, -5000); out.far = z.zoom();
      z.panBy(5000, 5000); out.back = z.zoom();
      z.setZoom(0.2, 10, 10); out.min = z.zoom();
      out.errors = [[NaN, 1, 1], [Infinity, 1, 1], [2, undefined, 1], ["2", 1, 1], [2, 1, null]].map((args) => {
        try { z.setZoom(...args); return "none"; } catch (e) { return e.name; } });
      try { z.panBy(NaN, 0); out.panError = "none"; } catch (e) { out.panError = e.name; }
      z.setZoom(3, 40, 50); out.info = [z.info().zoom, z.zoom()]; out.size = [w, h];
      return out;
    }""")
    w, h = seen["size"]
    assert seen["start"] == {"scale": 1, "x": 0, "y": 0} and seen["pan1"] == seen["start"]
    assert seen["max"]["scale"] == 4
    assert (seen["max"]["x"], seen["max"]["y"]) == (pytest.approx(-1.5 * w), pytest.approx(-1.5 * h))
    assert seen["corner"] == {"scale": 2, "x": 0, "y": 0}
    assert (seen["far"]["x"], seen["far"]["y"]) == (pytest.approx(-w), pytest.approx(-h))
    assert (seen["back"]["x"], seen["back"]["y"]) == (0, 0)
    assert seen["min"] == {"scale": 1, "x": 0, "y": 0}
    assert seen["errors"] == ["TypeError"] * 5 and seen["panError"] == "TypeError"
    assert seen["info"][0] == seen["info"][1] and seen["info"][1]["scale"] == 3
    _clean(shell)


@pytest.mark.parametrize("refuse", [False, True])
def test_the_point_under_the_focus_stays_under_it_for_every_agent(shell, console, views, local_init_data, refuse):
    """Zoom about an agent's anchor leaves that anchor where it was (within 1 px), in 3D and in the 2D fallback. At 1.4x:
    under L1's 1.5x the tags are pips at their anchors (a named tag may slide along its row for room, section 30.12)."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], refuse_webgl=refuse, wait=READY_2D if refuse else READY_3D)
    shell.page.wait_for_function("() => window.__studio.info().frames > 0")
    _settle(shell)
    for agent in AGENTS:
        before = shell.page.evaluate(DOT, agent)
        shell.page.evaluate("([x, y]) => window.__studio.setZoom(1.4, x, y)", before)
        _settle(shell)
        after = shell.page.evaluate(DOT, agent)
        assert math.dist(before, after) <= 1, (agent, before, after)
        shell.page.evaluate("() => window.__studio.setZoom(1, 0, 0)")
        _settle(shell)
    _clean(shell)


BODY_TOLERANCE = 60  # L-144: the bot's rivets and bands are small features, so a pixel can differ a little more than on the coat


def test_a_body_pixel_moves_as_v_says_and_set_stop_resets_the_zoom(shell, console, views, local_init_data):
    """V(p) = s p + o on the 3D canvas too: the colour that sat at p unzoomed sits at V(p) zoomed (the orthographic
    projection takes the NDC transform exactly); a stop change is a camera move and resets the lens. Reduced motion at the
    high tier: the bots hold still (section 17), so the two samples see the same pose."""
    _scene(shell, console, views, local_init_data, [QUIET[2]], quality="high", reducedMotion=True)
    _wide(shell)
    box = shell.page.evaluate(BOX)
    dot = shell.page.evaluate(DOT, "intake")
    body = [dot[0], dot[1] + 27]                                           # the standing body under the agent's dot
    centre = dot                                                           # zoom about the dot: V(body) is 54 px below it
    want = _pixel(shell, box[0] + body[0], box[1] + body[1])
    moved = [dot[0], dot[1] + 54]
    old = _pixel(shell, box[0] + moved[0], box[1] + moved[1])
    shell.page.evaluate("([x, y]) => window.__studio.setZoom(2, x, y)", centre)
    shell.page.wait_for_timeout(300)
    got = _pixel(shell, box[0] + moved[0], box[1] + moved[1])
    assert sum(abs(a - b) for a, b in zip(want, got, strict=True)) <= BODY_TOLERANCE, (want, got, old)
    assert sum(abs(a - b) for a, b in zip(want, old, strict=True)) > 24, (want, old)      # it did move
    shell.page.evaluate("() => window.__studio.setStop('floor', 'bench')")
    assert shell.page.evaluate(ZOOM) == {"scale": 1, "x": 0, "y": 0}
    _clean(shell)


def test_anchors_outside_the_visible_stage_are_hidden_and_the_hit_test_follows_v(shell, console, views, local_init_data):
    """At 1.6x about the stage's corner the agents beyond five eighths of it are hidden; a tap 25 px from a shown agent's dot
    (outside its 44 px target, inside the 28 px reach) picks that agent through the transformed anchor."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    _wide(shell)
    box = shell.page.evaluate(BOX)
    shell.page.evaluate("() => window.__studio.setZoom(1.6, 0, 0)")
    _settle(shell)
    seen = shell.page.evaluate(TARGETS)
    shown = [t["agent"] for t in seen if t["shown"]]
    assert shown and len(shown) < 7, shown
    assert all(t["inside"] for t in seen if t["shown"]), seen
    agent = shown[0]
    x, y = shell.page.evaluate(DOT, agent)
    shell.page.evaluate("() => { window.__picks.length = 0; }")
    shell.page.mouse.click(box[0] + x - 25, box[1] + y)
    picks = shell.page.evaluate("() => window.__picks")
    assert picks == [{"kind": "agent", "id": agent}], picks
    _clean(shell)


def test_the_right_inset_keeps_callouts_chips_and_labels_left_of_it(shell, console, views, local_init_data):
    """setOcclusion(bottom, right): every label is placed left of the right inset and above the bottom one. L1's tiers:
    the run strings at 1.5x about the first's anchor, the station chips at a floor stop, the marks at both."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], size=(390, 844), occlusion=120)
    shell.page.evaluate("() => window.__studio.setOcclusion(120, 60)")
    _settle(shell)
    kinds = set()

    def held() -> None:
        seen = shell.page.evaluate(LABELS)
        width, height = seen["stage"]
        kinds.update(b["kind"] for b in seen["boxes"])
        for b in seen["boxes"]:
            assert b["r"] <= width - 60 + 0.5 and b["b"] <= height - 120 + 0.5 and b["l"] >= -0.5 and b["t"] >= -0.5, b
    held()
    assert shell.page.evaluate("() => window.__studio.info().zoom.scale") == 1    # the insets set no zoom of their own
    shell.page.evaluate("(a) => window.__studio.setZoom(1.5, a[0], a[1])", shell.page.evaluate(ANCHOR_AT, ["runs", 0]))
    _settle(shell)
    held()
    _stop(shell, "floor", "bench")
    held()
    assert {"level", "station", "run"} <= kinds, kinds
    _clean(shell)


def test_the_2d_fallback_zooms_too(shell, console, views, local_init_data):
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], refuse_webgl=True, wait=READY_2D)
    shell.page.wait_for_function("() => window.__studio.info().frames > 0")
    _settle(shell)                                                       # the engine's front-elevation fit is drawn
    band = "() => window.__stage.querySelector('svg [data-band]').getBoundingClientRect().width"
    before = shell.page.evaluate(band)
    shell.page.evaluate("() => window.__studio.setZoom(2, 0, 0)")
    assert shell.page.evaluate(band) == pytest.approx(2 * before, rel=0.01)
    zoomed = shell.page.evaluate(band)
    shell.page.evaluate("() => window.__studio.setStop('floor', 'bench')")                     # the engine's camera moves
    assert shell.page.evaluate(ZOOM) == {"scale": 1, "x": 0, "y": 0}
    _settle(shell)                                                       # and the next frame draws the floor stop's fit
    # the floor stop's own camera is closer than the building's (A1's floor framing: about 2x), and the 2x zoom is gone,
    # not compounded on it (that would be about 4x)
    assert before < shell.page.evaluate(band) < 1.5 * zoomed
    _clean(shell)


@pytest.mark.parametrize(("size", "stop"), [((390, 844), None), ((1280, 800), None), ((390, 844), ("floor", "bench")),
                                           ((390, 844), ("agent", "analyst")), ((1280, 800), ("floor", "bench")),
                                           ((1280, 800), ("agent", "analyst")), ((648, 840), ("floor", "bench")),
                                           ((648, 840), None)])
def test_no_label_covers_another_nor_is_cut_and_the_run_strings_stay(shell, console, views, local_init_data, size, stop):
    """Labels go in priority order (level marks, agents and callouts, run strings, station chips); a later one moves along its
    row or is hidden, so no two visible boxes intersect by more than 1 px and none is cut by the stage. A hidden station
    chip keeps its button and accessible name. Agents' tags too (E2E-5: at the BENCH floor stop two overlapped): a named
    tag tries the rows above and below, then its pip alone. 648 x 752 is Home's stage at 1280 x 800. The floor stop's cut
    hides the level marks above it (art brief section 2.2). L1's tiers: the building's overview has six short marks (the
    badge) and no run string; at 1.5x about the first run string's anchor the marks are named and the run strings stay."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], size=size)
    if size[0] >= 980:
        _wide(shell)
    else:
        shell.page.evaluate(PIN)
        _settle(shell)
    if stop:
        _stop(shell, *stop)
    else:
        over = shell.page.evaluate(LABELS)
        assert _overlaps(over["boxes"]) == [] and not [b for b in over["boxes"] if b["kind"] == "run"], over
        marks = [b for b in over["boxes"] if b["kind"] == "level"]
        assert len(marks) == 6 and all((b["r"] - b["l"] <= 40) == (size[0] < 980) for b in marks), marks
        shell.page.evaluate("(a) => window.__studio.setZoom(1.5, a[0], a[1])", shell.page.evaluate(ANCHOR_AT, ["runs", 0]))
        _settle(shell)
    seen = shell.page.evaluate(LABELS)
    width, height = seen["stage"]
    assert _overlaps(seen["boxes"]) == []
    for b in seen["boxes"]:
        assert b["l"] >= -0.5 and b["t"] >= -0.5 and b["r"] <= width + 0.5 and b["b"] <= height + 0.5, b
    runs = [b for b in seen["boxes"] if b["kind"] == "run"]
    if stop is None:                                                   # the roof's run strings are in view at the building stop
        assert any(b["id"].startswith("A") for b in runs), runs
    levels = [b for b in seen["boxes"] if b["kind"] == "level"]
    assert all(b["r"] - b["l"] > 40 for b in levels)
    if stop is None:
        pass                                                          # the six were counted at the overview
    elif stop[0] == "floor":                                          # the cut: none above BENCH, BENCH's own in view
        assert "bench" in [b["id"] for b in levels] and {b["id"] for b in levels} <= set(LEVELS[:4]), levels
    else:
        assert levels == []
    chips = shell.page.evaluate("() => [...window.__stage.querySelectorAll('button[data-station]')]"
                                ".map((b) => b.getAttribute('aria-label'))")
    assert len(chips) == 9 and all(chips)
    _clean(shell)


def test_a_zoom_while_the_stream_is_stale_moves_the_building_with_its_labels(shell, console, views, local_init_data):
    """setStale freezes the loop, not the owner's lens: a zoom redraws the 3D camera once (the frame count stays) so the body
    sits at V(body) where the label dots are."""
    _scene(shell, console, views, local_init_data, [QUIET[2]])
    _wide(shell)
    box = shell.page.evaluate(BOX)
    dot = shell.page.evaluate(DOT, "intake")
    body, moved = [dot[0], dot[1] + 27], [dot[0], dot[1] + 54]
    shell.page.evaluate("() => window.__studio.setStale(true)")
    shell.page.wait_for_timeout(300)
    _settle(shell)
    frozen = _frames(shell)
    want = _pixel(shell, box[0] + body[0], box[1] + body[1])
    old = _pixel(shell, box[0] + moved[0], box[1] + moved[1])
    shell.page.evaluate("([x, y]) => window.__studio.setZoom(2, x, y)", dot)
    shell.page.wait_for_timeout(300)
    got = _pixel(shell, box[0] + moved[0], box[1] + moved[1])
    assert _frames(shell) == frozen
    assert sum(abs(a - b) for a, b in zip(want, got, strict=True)) <= BODY_TOLERANCE, (want, got, old)
    assert sum(abs(a - b) for a, b in zip(want, old, strict=True)) > 24, (want, old)
    _clean(shell)


def test_a_zoomed_drag_or_a_pinch_never_orbits_the_floor_camera(shell, console, views, local_init_data):
    """At 1x one finger orbits; above 1x the drag is Home's pan, and a second finger makes a pinch: neither turns the camera."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    _stop(shell, "floor", "bench")
    box = shell.page.evaluate(BOX)
    start = (box[0] + box[2] - 10, box[1] + box[3] / 2)

    def drag() -> list[float]:
        shell.page.mouse.move(*start)
        shell.page.mouse.down()
        shell.page.mouse.move(start[0] - 120, start[1], steps=6)
        shell.page.mouse.up()
        _settle(shell)
        return shell.page.evaluate(DOT, "analyst")

    pinch = """() => {
      const ev = (type, id, x) => window.__stage.querySelector('canvas').dispatchEvent(new PointerEvent(type, {
        pointerId: id, clientX: x, clientY: 300, bubbles: true, isPrimary: id === 1 }));
      ev("pointerdown", 1, 200); ev("pointerdown", 2, 260); ev("pointermove", 1, 80);
      ev("pointerup", 1, 80); ev("pointerup", 2, 260);
    }"""
    flat = shell.page.evaluate(DOT, "analyst")
    shell.page.evaluate(pinch)
    _settle(shell)
    assert math.dist(shell.page.evaluate(DOT, "analyst"), flat) <= 1                      # a pinch is not an orbit
    shell.page.evaluate("([x, y]) => window.__studio.setZoom(2, x, y)", [box[2] / 2, box[3] / 2])
    _settle(shell)
    zoomed = shell.page.evaluate(DOT, "analyst")
    assert math.dist(drag(), zoomed) <= 1                                                 # a zoomed drag is not an orbit
    shell.page.evaluate("() => window.__studio.setZoom(1, 0, 0)")
    _settle(shell)
    before = shell.page.evaluate(DOT, "analyst")
    assert math.dist(drag(), before) > 4                                                  # at 1x it still orbits
    _clean(shell)


def test_a_station_chip_that_has_no_room_keeps_its_button_in_the_tab_order(shell, console, views, local_init_data):
    """Zoomed about an agent at 1280: a station whose anchor is in view keeps a displayed button (focusable, 44 px) even when
    its chip finds no free slot."""
    _scene(shell, console, views, local_init_data, [QUIET[2]])
    _wide(shell)
    spots = shell.page.evaluate("() => [...window.__stage.querySelectorAll('button[data-station]')].map((b) => {"
                                " const r = b.getBoundingClientRect(); const s = window.__stage.getBoundingClientRect();"
                                " return [b.dataset.station, r.left + r.width / 2 - s.left, r.top + r.height / 2 - s.top]; })")
    width, height = shell.page.evaluate(BOX)[2:]
    seen = 0
    for agent, scale in [("analyst", 2)]:           # where a chip finds no room
        dot = shell.page.evaluate(DOT, agent)
        shell.page.evaluate("([s, x, y]) => window.__studio.setZoom(s, x, y)", [scale, *dot])
        _settle(shell)
        for name, x, y in spots:
            vx, vy = dot[0] + scale * (x - dot[0]), dot[1] + scale * (y - dot[1])
            if 5 <= vx <= width - 5 and 5 <= vy <= height - 5:
                seen += 1
                assert shell.page.evaluate("(n) => window.__stage.querySelector(`button[data-station='${n}']`).checkVisibility()",
                                           name), (agent, scale, name)
        shell.page.evaluate("() => window.__studio.setZoom(1, 0, 0)")
    assert seen >= 3, spots
    _clean(shell)


def test_set_stop_while_zoomed_glides_from_what_the_owner_sees(shell, console, views, local_init_data):
    """A stop change at 1.4x starts its glide from the drawn, zoomed view: an agent's dot does not jump inside setStop."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    _wide(shell)
    # L1: at 1.4x the building's tags are at their anchors (named ones, from 1.5x, may slide for room), and the researcher
    # (STACKS, under BENCH's cut) is a veiled target at its anchor at BENCH's floor stop too
    shell.page.evaluate("([x, y]) => window.__studio.setZoom(1.4, x, y)", shell.page.evaluate(DOT, "analyst"))
    _settle(shell)
    before = shell.page.evaluate(DOT, "researcher")
    after = shell.page.evaluate(f"() => {{ window.__studio.setStop('floor', 'bench'); return ({DOT})('researcher'); }}")
    assert math.dist(before, after) <= 2, (before, after)
    _clean(shell)


@pytest.mark.parametrize(("pick", "where"), [("agent:critic", "top"), ("station:vault", "top"), ("station:dag_board", "bottom"),
                                            ("station:owner", "bottom")])
def test_no_label_crosses_the_top_nor_the_bottom_inset_when_zoomed(shell, console, views, local_init_data, pick, where):
    """2x about the element's column, panned until one element sits 4 px inside the top (or above the 300 px bottom inset):
    an agent's tag is clamped inside the stage, every other label is hidden rather than cut."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], size=(1280, 800), occlusion=300)
    _wide(shell)
    kind, ident = pick.split(":")
    px, py = shell.page.evaluate(
        "([k, i]) => { const el = window.__stage.querySelector(k === 'agent' ? `button[data-agent='${i}'] [data-dot]`"
        " : `button[data-station='${i}']`); const r = el.getBoundingClientRect();"
        " const s = window.__stage.getBoundingClientRect();"
        " return [r.left + r.width / 2 - s.left, r.top + r.height / 2 - s.top]; }", [kind, ident])
    height = shell.page.evaluate(BOX)[3]
    shell.page.evaluate("(x) => window.__studio.setZoom(2, x, 0)", px)
    target = 4 if where == "top" else height - 300 - 4
    shell.page.evaluate("(dy) => window.__studio.panBy(0, dy)", target - 2 * py)
    _settle(shell)
    assert shell.page.evaluate(ZOOM)["y"] == pytest.approx(target - 2 * py), (py, target)
    seen = shell.page.evaluate(LABELS)
    assert kind != "agent" or ident in [b["id"] for b in seen["boxes"] if b["kind"] == "agent"]       # never hidden
    assert seen["boxes"]
    for b in seen["boxes"]:
        assert b["t"] >= -0.5 and b["b"] <= height - 300 + 0.5, b
    _clean(shell)


# --- L1: the owner's label tiers, the level under a point, the opening (the owner, 2026-11-20) ----------------------------

TIERS = {  # scene.js detail(stop, scale), as the lead's brief for L1 states it
    ("building", 1): {"marks": "short", "count": False, "tags": "alert", "stations": "none", "callouts": "alert", "notes": False,
                      "runs": False, "datum": False},
    ("building", 1.49): {"marks": "short", "count": False, "tags": "alert", "stations": "none", "callouts": "alert",
                         "notes": False, "runs": False, "datum": False},
    ("building", 1.5): {"marks": "named", "count": True, "tags": "name", "stations": "none", "callouts": "alert", "notes": False,
                        "runs": True, "datum": True},
    ("building", 2.5): {"marks": "named", "count": True, "tags": "name", "stations": "icon", "callouts": "alert", "notes": False,
                        "runs": True, "datum": True},
    ("floor", 1): {"marks": "auto", "count": True, "tags": "focus", "stations": "words", "callouts": "all", "notes": False,
                   "runs": True, "datum": True},
    ("floor", 2): {"marks": "auto", "count": True, "tags": "focus", "stations": "words", "callouts": "all", "notes": True,
                   "runs": True, "datum": True},
    ("agent", 1): {"marks": "auto", "count": True, "tags": "focus", "stations": "words", "callouts": "all", "notes": True,
                   "runs": True, "datum": True},
}
# what shows: each agent's pip, name and state word, the displayed agent buttons, the station chips and their words, the
# run strings, the callouts' texts, each shown mark's [level, ▽, name, count], the datum
SHOWN = """() => {
  const vis = (e) => Boolean(e) && e.checkVisibility({ visibilityProperty: true });
  const q = (s) => [...window.__stage.querySelectorAll(s)];
  const agents = q("button[data-agent]");
  const ids = (list, part) => list.filter((b) => vis(part(b))).map((b) => b.dataset.agent ?? b.dataset.station);
  return { pips: ids(agents, (b) => b.querySelector("[data-dot]")), names: ids(agents, (b) => b.querySelector("[data-name]")),
    words: ids(agents, (b) => b.children[3]), buttons: agents.filter((b) => b.checkVisibility()).length,
    chips: ids(q("button[data-station]"), (b) => b.firstChild),
    stationWords: ids(q("button[data-station]"), (b) => b.querySelector("[data-label]")),
    runs: q("[data-run]").filter(vis).length,
    callouts: q("[data-callout]").filter((c) => c.checkVisibility()).map((c) => c.textContent),
    marks: q("button[data-level]").filter((b) => b.checkVisibility()).map((b) => {
      const c = b.firstChild;
      return [b.dataset.level, vis(c.firstElementChild), vis(c.children[2]), vis(c.lastElementChild)]; }),
    datum: vis(window.__stage.querySelector("[data-datum]")) };
}"""
NOTE = "Fitting the model on the cleaned table; fold 3 of 5 done."


def _tiered() -> dict:
    """BUSIEST with the planner waiting for the owner, the data engineer blocked and the rest working with a note; no
    transient, so every agent stays at its place."""
    snap = copy.deepcopy(BUSIEST[2])
    states = {"planner": "waiting_owner", "data_engineer": "blocked"}
    for agent in snap["agents"]:
        state = states.get(agent["agent"], "working")
        act = _activity(snap, state, snap["at"], title="T-" + agent["agent"], note=NOTE)
        agent.update(state=state, since=snap["at"], activities=[act], flags=[])
    snap["transients"] = []
    return snap


def test_detail_is_the_owners_tiers_from_the_stop_and_the_scale_alone(shell, console, views, local_init_data):
    """One pure function decides what the scene labels, from (stop, zoom scale) only."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    seen = shell.page.evaluate("""async (cases) => {
      const { detail } = await import("/static/studio/scene/scene.js");
      return cases.map(([stop, scale]) => [detail(stop, scale), detail(stop, scale)]);
    }""", [list(k) for k in TIERS])
    assert [a for a, b in seen if a == b] == list(TIERS.values())
    _clean(shell)


@pytest.mark.parametrize("size", [(390, 844), (1280, 800)], ids=["390x844", "1280x800"])
@pytest.mark.parametrize("refuse", [False, True], ids=["3d", "2d"])
def test_the_building_shows_the_bots_then_names_then_icons_and_a_floor_its_labels_then_notes(shell, console, views,
                                                                                            local_init_data, refuse, size):
    """The owner's tiers, in 3D and the 2D tier alike. The building's overview: no station chip, run string, name tag or
    datum; the marks their badge alone; only the waiting and the blocked agent show a pip (bell, circle-x) and a callout
    (its title); every agent keeps its displayed button. From 1.5x: the marks named and counted, every agent in view named
    (no state word), still no station chip. From 2.5x: station icons, no words. The BENCH floor stop: its agents named with
    their state word, its station in words, callouts by title; from 2x their notes. The agent stop: its note."""
    _scene(shell, console, views, local_init_data, [_tiered()], refuse_webgl=refuse, wait=READY_2D if refuse else READY_3D,
           size=size)
    shell.page.wait_for_function("() => window.__studio.info().frames > 0")
    if size[0] >= 980:
        _wide(shell)
    over = shell.page.evaluate(SHOWN)
    assert set(over["pips"]) == {"planner", "data_engineer"} and over["names"] == over["words"] == [], over
    assert over["buttons"] == 7 and over["chips"] == [] and over["runs"] == 0 and over["datum"] is False, over
    assert sorted(over["callouts"]) == ["T-data_engineer", "T-planner"], over
    # the phone's marks their badge alone; a wide stage's named and counted (section 17's floor chips)
    assert len(over["marks"]) == 6 and all(m[1:] == [size[0] >= 980] * 3 for m in over["marks"]), over
    box = shell.page.evaluate(BOX)
    shell.page.evaluate("([x, y]) => window.__studio.setZoom(1.5, x, y)", [box[2] / 2, box[3] / 2])
    _settle(shell)
    near = shell.page.evaluate(SHOWN)
    assert near["names"] and set(near["names"]) == set(near["pips"]) and near["words"] == [], near
    assert near["chips"] == [] and all(m[1:] == [True, True, True] for m in near["marks"]), near
    assert sorted(near["callouts"]) == sorted(c for c in over["callouts"] if c[2:] in near["pips"]), near
    shell.page.evaluate("([x, y]) => window.__studio.setZoom(2.5, x, y)", [box[2] / 2, box[3] / 2])
    _settle(shell)
    icons = shell.page.evaluate(SHOWN)
    assert icons["chips"] and icons["stationWords"] == [], icons
    _stop(shell, "floor", "bench")
    bench = {a for a, b in zip(AGENTS, shell.page.evaluate("() => window.__read(['bodies']).fam.bodies"), strict=True)
             if round(b[1] / LEVEL_H) == 3} if not refuse else set(AGENTS)
    floor = shell.page.evaluate(SHOWN)
    assert floor["names"] and set(floor["names"]) <= bench and set(floor["words"]) == set(floor["names"]), (floor, bench)
    # the floor stop's chips in words; the 2D elevation on a phone has room for some of its nine chips only (kernels not)
    assert floor["stationWords"] and floor["stationWords"] == floor["chips"], floor
    assert (refuse and size[0] < 980) or "kernels" in floor["stationWords"], floor
    assert all(not c or c.startswith("T-") for c in floor["callouts"]), floor
    assert floor["callouts"], floor
    shell.page.evaluate("(a) => { const r = window.__stage.querySelector(`button[data-agent='${a}'] [data-dot]`)"
                        ".getBoundingClientRect(); const s = window.__stage.getBoundingClientRect();"
                        " window.__studio.setZoom(2, r.left + 5 - s.left, r.top + 5 - s.top); }", "analyst")
    _settle(shell)
    notes = shell.page.evaluate(SHOWN)
    assert all(c == NOTE for c in notes["callouts"]), notes
    _stop(shell, "agent", "analyst")
    agent = shell.page.evaluate(SHOWN)
    assert agent["names"] == ["analyst"], agent
    if refuse:
        _clean(shell)
        pytest.xfail("known 2D gap (pre-L1, the same on the base): 2D has no focused level (focus() is null, no foot "
                     "heights), so section 4.7's cap picks callouts over every level and can fill with agents out of view; "
                     "zoomed on the analyst or at its agent stop it may show none")
    assert notes["callouts"], notes                                     # zoomed on the working analyst: its note
    assert NOTE in agent["callouts"], agent
    _clean(shell)


@pytest.mark.parametrize("size", [(390, 844), (1280, 800)], ids=["390x844", "1280x800"])
def test_the_same_stop_and_scale_label_alike_whatever_led_there(shell, console, views, local_init_data, size):
    """The labels are the view's, not the gesture's: BENCH's floor stop at 2x reached straight, or after a zoom at the
    building (setStop resets the lens), or zoomed past 2x and back, shows the same parts."""
    _scene(shell, console, views, local_init_data, [_tiered()], size=size)
    # the waiting planner walks to the owner's slot for about 3.5 s: the cast stands still (two samples 0.5 s apart alike)
    shell.page.wait_for_function("""() => { const b = JSON.stringify(window.__read(["bodies"]).fam.bodies);
      const same = b === window.__castWas; window.__castWas = b; return same; }""", polling=500)
    if size[0] >= 980:
        _wide(shell)
    box = shell.page.evaluate(BOX)
    centre = [box[2] / 2, box[3] / 2]
    zoom = "([s, x, y]) => window.__studio.setZoom(s, x, y)"
    _stop(shell, "floor", "bench")
    shell.page.evaluate(zoom, [2, *centre])
    _settle(shell)
    straight = shell.page.evaluate(SHOWN)
    _stop(shell, "building", None)
    shell.page.evaluate(zoom, [2, *centre])
    _stop(shell, "floor", "bench")
    shell.page.evaluate(zoom, [2, *centre])
    _settle(shell)
    after_building = shell.page.evaluate(SHOWN)
    shell.page.evaluate(zoom, [3.5, *centre])
    _settle(shell)
    shell.page.evaluate(zoom, [2, *centre])
    _settle(shell)
    back = shell.page.evaluate(SHOWN)
    assert straight == after_building == back, (straight, after_building, back)
    _clean(shell)


# each level's front face at mid-height and a third of the way along, projected by the drawn camera (the engine's, through
# the zoom V) into stage px; then the scene's levelAt there, and at the stage's top-left corner (no building)
LEVEL_AT = """async () => {
  const abi = await import("/static/studio/engine/abi.js");
  const { LEVEL_H, BUILDING } = await import("/static/studio/engine/layout.js");
  const x = window.__wasm.exports;
  const f = new Float32Array(x.memory.buffer, x.eng_out_ptr(), x.eng_out_len());
  const c = f.subarray(abi.OUT.camera, abi.OUT.camera + 32);
  const [w, h] = [window.__stage.clientWidth, window.__stage.clientHeight];
  const z = window.__studio.zoom();
  const project = ([px, py, pz]) => {
    const v = [0, 1, 2].map((i) => c[i] * px + c[4 + i] * py + c[8 + i] * pz + c[12 + i]);
    const n = [0, 1].map((i) => c[16 + i] * v[0] + c[20 + i] * v[1] + c[24 + i] * v[2] + c[28 + i]);
    return [z.scale * (n[0] + 1) / 2 * w + z.x, z.scale * (1 - n[1]) / 2 * h + z.y];
  };
  return { levels: abi.LEVEL.map((id, l) => {
      const [sx, sy] = project([BUILDING.floor_x / 3, l * LEVEL_H + LEVEL_H / 2, BUILDING.depth]);
      return [id, sx >= 0 && sx <= w && sy >= 0 && sy <= h, window.__studio.levelAt(sx, sy)]; }),
    corner: window.__studio.levelAt(2, 2),
    errors: [[NaN, 1], [1, Infinity]].map((a) => { try { window.__studio.levelAt(...a); return "none"; }
      catch (e) { return e.name; } }) };
}"""


@pytest.mark.parametrize("refuse", [False, True], ids=["3d", "2d"])
def test_level_at_names_the_level_drawn_under_a_stage_point_through_the_zoom(shell, console, views, local_init_data, refuse):
    """L1's Scene API addition, levelAt(x, y): the level whose front face is drawn at a stage point (V included), null where
    no level is drawn; a non-finite point is a TypeError. In 2D from the elevation's fit (the engine's front camera)."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], refuse_webgl=refuse, wait=READY_2D if refuse else READY_3D)
    shell.page.wait_for_function("() => window.__studio.info().frames > 0")
    _wide(shell)
    seen = shell.page.evaluate(LEVEL_AT)
    assert [lv for lv, on, at in seen["levels"] if on and at == lv] == list(LEVELS), seen
    assert seen["corner"] is None and seen["errors"] == ["TypeError"] * 2, seen
    box = shell.page.evaluate(BOX)
    shell.page.evaluate("([x, y]) => window.__studio.setZoom(2, x, y)", [box[2] / 3, box[3] / 2])
    _settle(shell)
    zoomed = shell.page.evaluate(LEVEL_AT)["levels"]
    assert [lv for lv, on, at in zoomed if on] and all(at == lv for lv, on, at in zoomed if on), zoomed
    _clean(shell)


# during a move between stops: per drawn frame, the opening's uniform [from, to, rise, dissolve] (read from the drawn
# furniture's program) and the number of clipping planes three applies
OPENING = """async ([kind, id]) => {
  const three = await window.__three();
  const s = window.__studio;
  const seen = [];
  three.Mesh.prototype.onBeforeRender = function (r) {
    if (this.name !== "furniture") return;
    const u = r.properties.get(this.material).uniforms;
    seen.push([...(u && u.dsaOpen ? u.dsaOpen.value : [null]), r.clippingPlanes.length]);
  };
  s.setOcclusion(0);
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  seen.length = 0;
  s.setStop(kind, id);
  await new Promise((r) => setTimeout(r, 900));
  delete three.Mesh.prototype.onBeforeRender;
  return seen;
}"""


@pytest.mark.parametrize("motion", ["full", "reduced"])
def test_entering_a_floor_lifts_the_levels_above_away_and_leaving_brings_them_back(shell, console, views, local_init_data,
                                                                                 motion):
    """The opening (an exploded view): on the move from the building to BENCH's floor stop every material lifts what lies
    over BENCH's cut and dissolves it, both growing with the move (three's clipping plane off meanwhile); the end state is
    the cut alone (one plane, the opening inert). Going back to the building they come back, shrinking. Reduced motion:
    no opening frame, the cut at once."""
    if motion == "reduced":
        shell.page.emulate_media(reduced_motion="reduce")
    _scene(shell, console, views, local_init_data, [_quiet_lab()], quality="high")
    cut = 4 * LEVEL_H - 0.3
    down = shell.page.evaluate(OPENING, ["floor", "bench"])
    up = shell.page.evaluate(OPENING, ["building", None])
    inert = [1e4, 1e4, 0, 0]
    assert down and up, (down, up)
    assert down[-1] == pytest.approx([*inert, 1]) and up[-1] == pytest.approx([*inert, 0]), (down[-1], up[-1])
    opening = [row for row in down if row[0] != pytest.approx(1e4)]
    closing = [row for row in up if row[0] != pytest.approx(1e4)]
    if motion == "reduced":
        assert opening == closing == [], (down, up)
        _clean(shell)
        return
    assert len(opening) >= 5 and len(closing) >= 5, (down, up)
    for rows, rising in ((opening, True), (closing, False)):
        assert all(r[0] == pytest.approx(cut, abs=1e-3) and r[1] == pytest.approx(1e4) and r[4] == 0 for r in rows), rows
        lifts = [r[2] for r in rows]
        assert lifts == sorted(lifts, reverse=not rising) and all(0 <= v <= 3 + 1e-6 for v in lifts), lifts
        assert all(r[3] == pytest.approx((r[2] / 3) ** 2, abs=1e-5) for r in rows), rows      # dissolve = k^2, rise = 3 k
    assert opening[-1][2] > 2.5 and closing[0][2] > 2.5, (opening[-1], closing[0])
    _clean(shell)


# --- screenshots for L10 (outside the repository: DSA_STUDIO_SHOTS, else pytest's tmp_path) ------------------------------

def _working() -> dict:
    """BUSIEST with every agent working at its desk since its instant (the interiors lit, the goggles and screens on)."""
    snap = copy.deepcopy(BUSIEST[2])
    for agent in snap["agents"]:
        act = _activity(snap, "working", snap["at"], title="Fit")
        agent.update(state="working", since=snap["at"], activities=[act], flags=[])
    snap["transients"] = []
    return snap


def test_screenshots_of_the_building_a_floor_and_an_agent_for_l10(shell, console, views, local_init_data, tmp_path):
    """The art brief's section 9 shots: the building at the phone and wide stages in lab-night, lab-day and the kit's
    ledger; twice the size about the analyst; the BENCH floor stop and the analyst's agent stop at both sizes in both lab
    themes; a waiting agent at the counter (t2_ab_test's first checkpoint) at the phone, a blocked one (retry_then_fail's)
    and the whole cast working, wide, at night."""
    folder = Path(os.environ.get("DSA_STUDIO_SHOTS") or tmp_path)
    folder.mkdir(parents=True, exist_ok=True)
    shell.page.route("**/static/lab.css", lambda route: route.fulfill(status=200, content_type="text/css; charset=utf-8",
                                                                     body=LAB_CSS))
    retry = json.loads((ROOT / "contracts" / "golden" / "studio_scenario_retry_then_fail.v1.json").read_text(encoding="utf-8"))
    _scene(shell, console, views, local_init_data, [BUSIEST[2], T2[0], retry["checkpoints"][1]["snapshot"], _working()],
           size=(390, 844))
    shell.page.evaluate("() => new Promise((r) => { const l = document.createElement('link'); l.rel = 'stylesheet';"
                        " l.href = '/static/lab.css'; l.addEventListener('load', r); document.head.append(l); })")
    shots = []

    def shot(name: str, theme: str, wait: int | None = None) -> None:
        before = _frames(shell)
        shell.page.evaluate(f"() => document.documentElement.setAttribute('data-theme', '{theme}')")
        shell.page.evaluate("() => window.__studio.setOcclusion(0)")       # a fresh frame in every case
        shell.page.wait_for_function(f"() => window.__studio.info().frames > {before}")
        shell.page.wait_for_timeout(wait or 1200)                        # the bots breathe: never still (section 17)
        path = folder / f"{name}-{theme}.png"
        png = shell.page.locator("#view [data-stage]").screenshot(path=str(path))   # the stage alone
        box = shell.page.evaluate(BOX)
        size = struct.unpack(">II", png[16:24])
        assert abs(size[0] - box[2]) <= 1 and abs(size[1] - box[3]) <= 1, (size, box)        # whole device pixels
        shots.append(str(path))

    # the stage where section 5.1 puts it: the full width under the 88 px of the top bar and the KPI strip (S1's), above
    # the base shell's own page, so no sticky bar of the base covers it
    def stop(kind: str, ident: str | None) -> None:
        shell.page.evaluate("([k, i]) => window.__studio.setStop(k, i)", [kind, ident])
        shell.page.wait_for_timeout(700)

    def snap(n: int) -> None:
        shell.page.evaluate("(n) => window.__studio.setSnapshot(window.__snaps[n])", n)

    shell.page.evaluate(PIN)
    sizes = [(390, 844), (1280, 800)]
    for width, height in sizes:
        shell.page.set_viewport_size({"width": width, "height": height})
        for theme in ("lab-night", "lab-day", "ledger"):
            shot(f"building-{width}x{height}", theme)
    for width, height in sizes:                                          # twice the size about the analyst
        shell.page.set_viewport_size({"width": width, "height": height})
        _settle(shell)
        shell.page.evaluate("([x, y]) => window.__studio.setZoom(2, x, y)", shell.page.evaluate(DOT, "analyst"))
        shot(f"zoom2-{width}x{height}", "lab-night")
        shell.page.evaluate("() => window.__studio.setZoom(1, 0, 0)")
    for width, height in sizes:                                          # the floor and agent stops
        shell.page.set_viewport_size({"width": width, "height": height})
        for kind, ident in (("floor", "bench"), ("agent", "analyst")):
            stop(kind, ident)
            for theme in ("lab-night", "lab-day"):
                shot(f"{kind}-{ident}-{width}x{height}", theme)
        stop("building", None)
    shell.page.set_viewport_size({"width": 390, "height": 844})        # C6: waiting for the owner, at the counter
    snap(1)
    shot("waiting-390x844", "lab-night")
    shell.page.set_viewport_size({"width": 1280, "height": 800})       # C7: blocked; then every agent working
    snap(2)
    shot("blocked-1280x800", "lab-night")
    snap(3)
    shot("working-1280x800", "lab-night", wait=6000)
    stop("floor", "bench")
    shot("working-floor-bench-1280x800", "lab-night", wait=1500)
    print("screenshots:", *shots, sep="\n  ")
    assert len(shots) == 6 + 2 + 8 + 4
    assert shell.page.evaluate("() => [window.__studio.tier, window.__studio.degraded]")[1] is None
    _clean(shell)




# --- the bots (AGENT_STUDIO.md section 17: scene/bots.js, procedural) -----------------------------------------------------

BOT_PARTS = ["bot-arm", "bot-body", "bot-bulb", "bot-eye", "bot-glow", "bot-visor"]


def test_each_agent_is_a_procedural_bot_at_its_body_and_the_engines_figure_is_not_drawn(shell, console, views,
                                                                                       local_init_data):
    """Six InstancedMeshes draw the cast (body, visor, eyes, arms, antenna light, the eyes' halo), each body at the engine's body
    position in the agent's own colour; the engine's coat, head, goggles, arms and head-worn props are not drawn; the props in
    hand and the badges stay; every frame stays inside the pins (60 calls, 40k triangles); the opening reaches their
    materials; no asset is fetched."""
    fetched = []
    shell.page.on("request", lambda r: fetched.append(r.url) if "/vendor/bot@" in r.url else None)
    _scene(shell, console, views, local_init_data, [BUSIEST[2]])
    seen = shell.page.evaluate(f"""async () => {{
      const {{ drawn }} = await ({DRAWN})();
      const scene = drawn[0].parent;
      const parts = [...new Set(drawn.filter((m) => m.name.startsWith("bot-")).map((m) => m.name))].sort();
      const body = scene.getObjectByName("bot-body");
      const read = window.__read(["bodies"]).fam.bodies;
      const at = (i) => Array.from(body.instanceMatrix.array.subarray(16 * i + 12, 16 * i + 15));
      return {{ parts, count: body.count, degraded: window.__studio.degraded,
        flat: ["bodies", "heads", "visors", "arms", "prop_headset", "prop_glasses", "prop_hardhat"]
          .map((n) => drawn.includes(scene.getObjectByName(n))),
        keptProps: ["prop_stylus", "prop_pages", "prop_magnifier", "badges"].map((n) => !!drawn.find((m) => m.name === n)),
        places: read.map((p, i) => [at(i)[0] - p[0], at(i)[2] - p[2]]),
        colours: new Set(Array.from({{ length: 7 }}, (_, i) => body.instanceColor.array.slice(3 * i, 3 * i + 3).join())).size,
        opening: scene.children.filter((m) => m.name.startsWith("bot-")).every((m) =>
          m.material.onBeforeCompile.toString().includes("dsaOpen")),
        info: window.__studio.info() }};
    }}""")
    assert seen["parts"] == BOT_PARTS and seen["count"] == 7 and seen["degraded"] is None, seen
    assert seen["flat"] == [False] * 7 and all(seen["keptProps"][1:]), seen
    assert all(abs(dx) < 1e-3 and abs(dz) < 1e-3 for dx, dz in seen["places"]), seen["places"]
    assert seen["colours"] == 7 and seen["opening"], seen
    assert 0 < seen["info"]["drawCalls"] <= 60 and 0 < seen["info"]["triangles"] <= 40_000, seen["info"]
    assert fetched == [], fetched
    _clean(shell)


def test_the_low_tier_draws_the_bots_too(shell, console, views, local_init_data):
    """The low tier drops lights and dressing, not the cast: the bots are drawn and the engine's figure is not."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], quality="low")
    low = shell.page.evaluate(f"""async () => {{
      const {{ drawn }} = await ({DRAWN})();
      return {{ bots: drawn.filter((m) => m.name === "bot-body").length, bodies: drawn.some((m) => m.name === "bodies"),
        tier: window.__studio.tier }};
    }}""")
    assert low == {"bots": 1, "bodies": False, "tier": "low"}, low
    _clean(shell)


def test_the_bots_breathe_at_30_fps_and_reduced_motion_holds_them_still_with_no_frame(shell, console, views,
                                                                                    local_init_data):
    """Section 17: with full motion the quiet lab's bots keep the loop at 30 fps or less and their bodies move (breathing);
    under reduced motion they are drawn in their still poses and a quiet second draws no frame."""
    _scene(shell, console, views, local_init_data, [QUIET[2]], quality="high")
    shell.page.wait_for_timeout(2000)
    rate = _rate(shell)
    assert 5 <= rate <= 32, rate
    moved = shell.page.evaluate(f"""async () => {{
      const {{ drawn }} = await ({DRAWN})();
      const b = drawn[0].parent.getObjectByName("bot-body");
      const first = Array.from(b.instanceMatrix.array.slice(0, 16));
      await new Promise((r) => setTimeout(r, 400));
      return first.some((v, i) => Math.abs(v - b.instanceMatrix.array[i]) > 1e-5);
    }}""")
    assert moved
    shell.page.evaluate("""async () => {
      window.__studio.dispose();
      const s = await window.__make(window.__stage, { quality: "high", reducedMotion: true });
      await new Promise((r) => { const w = () => (s.info().firstFrameMs !== null ? r() : requestAnimationFrame(w)); w(); });
    }""")
    seen = shell.page.evaluate(f"""async () => {{
      const {{ drawn }} = await ({DRAWN})();
      return {{ bots: drawn.filter((m) => m.name === "bot-body").length, tier: window.__studio.tier }};
    }}""")
    assert seen == {"bots": 1, "tier": "high"}, seen
    _still(shell)
    frames = _frames(shell)
    shell.page.wait_for_timeout(1000)
    assert _frames(shell) == frames
    _clean(shell)


def test_hovering_a_level_lifts_the_levels_above_it_and_their_labels_with_them(shell, console, views, local_init_data):
    """Section 17's hover: hoverLevel (and a level mark's focus) lifts every level above it by lift.js's gap; the marks
    above move up by that gap on screen and the hovered level's own stays; the arrows move along the marks; reduced motion
    cuts to the end; another stop drops the lift; null lowers them back."""
    _scene(shell, console, views, local_init_data, [BUSIEST[2]], size=(1280, 800), reducedMotion=True)
    _wide(shell)
    marks = """() => Object.fromEntries([...window.__stage.querySelectorAll("button[data-level]")].map((b) =>
      [b.dataset.level, b.getBoundingClientRect().top]))"""
    flat = shell.page.evaluate(marks)
    shell.page.evaluate("() => window.__studio.hoverLevel('stacks')")
    _settle(shell)
    up = shell.page.evaluate(marks)
    lift = [flat[level] - up[level] for level in LEVELS]
    assert lift[:3] == [0, 0, 0] and min(lift[3:]) > 20 and max(lift[3:]) - min(lift[3:]) < 1, lift   # all above, together
    shell.page.evaluate("() => window.__stage.querySelector(\"button[data-level='press']\").focus()")
    _settle(shell)
    focused = shell.page.evaluate(marks)
    assert focused["review"] < flat["review"] - 20 and abs(focused["press"] - up["press"] - lift[3]) < 1, focused
    shell.page.keyboard.press("ArrowDown")                                # the arrows move along the marks
    assert shell.page.evaluate("() => document.activeElement.dataset.level") == "bench"
    shell.page.evaluate("() => document.activeElement.blur()")
    shell.page.evaluate("() => window.__studio.hoverLevel(null)")
    _settle(shell)
    assert shell.page.evaluate(marks) == flat
    shell.page.evaluate("() => window.__studio.hoverLevel('lobby')")
    _stop(shell, "floor", "bench")
    _stop(shell, "building", None)
    _settle(shell)
    assert shell.page.evaluate(marks) == flat                              # the stop dropped the hover
    _clean(shell)
