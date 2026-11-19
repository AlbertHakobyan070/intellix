// node tests/studio/engine_frames.mjs <repository root> [--bless]
//
// The golden contracts/golden/studio_engine_frames.v1.json (docs/contracts/M7.md section 30.5, S3; ADR-0017 Decision 4): for
// each M7-8 scenario golden, the records encode.js makes from its checkpoints (the first a snapshot; each later one a keyframe
// of the agents and stations that changed and the transients active at it, so repeated transients are sent once) and, after
// each batch, the FNV-1a 64 of the committed module's output bytes at fixed (t, view, stop, orbit, motion) cases. It prints
// that JSON; --bless writes the golden instead. tests/studio/test_engine_wasm.py compares the print with the golden, and
// studio-engine/tests/golden.rs checks every hash natively.
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const root = process.argv[2];
const engineDir = join(root, "src", "ds_agents", "api", "static", "studio", "engine");
const moduleUrl = (name) => pathToFileURL(join(engineDir, name)).href;
const { Encoder, timeMs } = await import(moduleUrl("encode.js"));
const abi = await import(moduleUrl("abi.js"));
const { WASM } = await import(moduleUrl("wasm.js"));
const bytes = readFileSync(new URL(WASM.url, moduleUrl("wasm.js")));
const { instance } = await WebAssembly.instantiate(bytes, {});
const ex = instance.exports;

// (dt after the checkpoint, [w, h, occlusion, dpr milli], [stop, index], orbit milliradians, [reduced, tier])
const CASES = [
  { dt_ms: 0, view: [390, 664, 112, 3000], stop: [0, 0], orbit: 0, motion: [0, 0] },
  { dt_ms: 700, view: [390, 664, 112, 3000], stop: [0, 0], orbit: 0, motion: [0, 0] },
  { dt_ms: 700, view: [1280, 800, 0, 1000], stop: [1, 3], orbit: 200, motion: [0, 1] },
  { dt_ms: 1300, view: [1280, 800, 0, 1000], stop: [2, 4], orbit: -120, motion: [1, 0] },
  { dt_ms: 5000, view: [360, 640, 112, 2000], stop: [2, 6], orbit: 0, motion: [0, 3] },
];

function ingest(records) {
  const cap = ex.eng_in_cap() * abi.RECORD;
  for (let i = 0; i < records.length; i += cap) {
    const chunk = records.subarray(i, i + cap);
    new Int32Array(ex.memory.buffer, ex.eng_in_ptr(), chunk.length).set(chunk);
    const code = ex.eng_ingest(chunk.length / abi.RECORD);
    if (code !== 0) throw new Error("eng_ingest returned " + code);
  }
}

function fnv1a64(data) {                 // 64-bit FNV-1a in two 32-bit halves: prime 2^40 + 0x1b3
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

function frame(c, t) {
  ex.eng_view(...c.view);
  ex.eng_stop(...c.stop);
  ex.eng_orbit(c.orbit);
  ex.eng_motion(...c.motion);
  ex.eng_step(t);
  return fnv1a64(new Uint8Array(ex.memory.buffer, ex.eng_out_ptr(), ex.eng_out_len() * 4));
}

function changed(before, after, key) {
  const was = new Map(before.map((x) => [x[key], JSON.stringify(x)]));
  return after.filter((x) => was.get(x[key]) !== JSON.stringify(x));
}

const dir = join(root, "contracts", "golden");
const scenarios = [];
for (const file of readdirSync(dir).filter((n) => /^studio_scenario_.+\.v1\.json$/.test(n)).sort()) {
  const { checkpoints } = JSON.parse(readFileSync(join(dir, file), "utf8"));
  const encoder = new Encoder();
  ex.eng_init();
  const batches = [];
  let before = null;
  for (const { snapshot } of checkpoints) {
    const records = before === null ? encoder.snapshot(snapshot) : encoder.keyframe({
      at: snapshot.at, seq: 0, agents: changed(before.agents, snapshot.agents, "agent"),
      stations: changed(before.stations, snapshot.stations, "station"), transients: snapshot.transients });
    ingest(records);
    const at = timeMs(snapshot.at) - encoder.epoch;
    const rows = [];
    for (let i = 0; i < records.length; i += abi.RECORD) rows.push(Array.from(records.subarray(i, i + abi.RECORD)));
    const frames = CASES.map((c, i) => ({ case: i, t_ms: at + c.dt_ms, fnv1a64: frame(c, at + c.dt_ms) }));
    batches.push({ records: rows, frames });
    before = snapshot;
  }
  scenarios.push({ name: file.replace(/^studio_scenario_/, "").replace(/\.v1\.json$/, ""), batches });
}

const about = "docs/contracts/M7.md section 30.5 (S3): written by tests/studio/engine_frames.mjs --bless";
const golden = { v: 1, abi: abi.ABI, about, cases: CASES, scenarios };
const compact = (_, nums) => "[" + nums.replace(/\s+/g, "") + "]";          // a row of numbers on one line
const text = JSON.stringify(golden, null, 1).replace(/\[\s*(-?\d+(?:,\s*-?\d+)*)\s*\]/g, compact) + "\n";
if (process.argv.includes("--bless")) writeFileSync(join(dir, "studio_engine_frames.v1.json"), text);
else process.stdout.write(text);
