// studio/engine/engine.js: the studio engine's loader and its exports, wrapped (docs/contracts/M7.md sections 30.2 and
// 30.4; ADR-0017 Decision 2 and its security notes; S3).
//
// Contract:
// - This is the one static file that names the module API, and only to instantiate the checked bytes with an empty import
//   object: the module computes over its own memory and reaches nothing else.
// - loadEngine() never rejects. It resolves {engine, degraded}, exactly one of them null; degraded is {code, message}:
//   - studio_engine_unavailable: no crypto.subtle (not a secure context), nothing fetched; or the page refuses to compile
//     the verified bytes (a CSP without 'wasm-unsafe-eval', or no wasm support at all): the bytes are the committed
//     module's, so the refusal is the client's.
//   - studio_engine_error: the fetch of wasm.js's url failed, or its length is not WASM.bytes, or the hex of its SHA-256 is
//     not WASM.sha256 (nothing is instantiated); or, once instantiated, an export is missing or the module's ABI, input
//     capacity or frame length is not abi.js's.
// - The engine never throws into the frame loop: a negative eng_ingest code (section 30.4's -1 to -5) or a trap sets
//   engine.degraded to {code: "studio_engine_error", message}; from then on every call is a no-op (step answers 0, out() and
//   events() are empty) and the scene shows its 2D tier with the named banner.
// - The typed views over the module's memory are re-made whenever memory.buffer is another one (after a growth).
// - Only records cross into the module (Int32Arrays of whole 8 x i32 records from encode.js): no text, no clock here.

import { ABI, EVENT, IN_CAP, OUT, RECORD } from "./abi.js";
import { WASM } from "./wasm.js";

export const UNAVAILABLE = "studio_engine_unavailable";
export const ERROR = "studio_engine_error";
const EXPORTS = ["eng_init", "eng_in_ptr", "eng_in_cap", "eng_ingest", "eng_view", "eng_stop", "eng_orbit", "eng_motion",
  "eng_step", "eng_out_ptr", "eng_out_len", "eng_ev_ptr", "eng_ev_len"];
const EMPTY_F32 = new Float32Array(0);
const EMPTY_I32 = new Int32Array(0);

const failed = (code, message) => ({ engine: null, degraded: { code, message } });
const why = (err) => `${err && err.name}: ${err && err.message}`.slice(0, 200);
const hex = (digest) => Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");

/** The committed module, checked, instantiated and wrapped; or the named degradation. Never rejects. */
export async function loadEngine() {
  try {
    const subtle = globalThis.crypto && globalThis.crypto.subtle;
    if (!subtle) return failed(UNAVAILABLE, "no crypto.subtle: the page is not a secure context");
    let bytes;
    try {
      const response = await fetch(new URL(WASM.url, import.meta.url));
      if (!response.ok) return failed(ERROR, `the module answered ${response.status}`);
      bytes = await response.arrayBuffer();
    } catch (err) {
      return failed(ERROR, "the module could not be fetched: " + why(err));
    }
    if (bytes.byteLength !== WASM.bytes) return failed(ERROR, `the module has ${bytes.byteLength} bytes, not ${WASM.bytes}`);
    if (hex(await subtle.digest("SHA-256", bytes)) !== WASM.sha256) return failed(ERROR, "the module's SHA-256 is not wasm.js's");
    let instance;
    try {
      ({ instance } = await WebAssembly.instantiate(bytes, {}));
    } catch (err) {
      return failed(UNAVAILABLE, "the page refused to compile the module: " + why(err));
    }
    return wrap(instance.exports);
  } catch (err) {
    return failed(ERROR, why(err));
  }
}

function wrap(ex) {
  const missing = EXPORTS.filter((name) => typeof ex[name] !== "function");
  if (missing.length || !ex.memory) return failed(ERROR, "the module lacks " + (missing.join(", ") || "memory"));
  const abi = ex.eng_init();
  if (abi !== ABI || ex.eng_in_cap() !== IN_CAP || ex.eng_out_len() !== OUT.len) {
    return failed(ERROR, `the module is abi ${abi}, capacity ${ex.eng_in_cap()}, frame ${ex.eng_out_len()}; abi.js is another`);
  }
  let buffer = null;
  let input = null;
  let output = null;
  let events = null;
  const views = () => {
    if (ex.memory.buffer !== buffer) {
      buffer = ex.memory.buffer;
      input = new Int32Array(buffer, ex.eng_in_ptr(), IN_CAP * RECORD);
      output = new Float32Array(buffer, ex.eng_out_ptr(), OUT.len);
      events = new Int32Array(buffer, ex.eng_ev_ptr(), EVENT.cap * EVENT.size);
    }
  };
  const engine = {
    degraded: null,
    init() { guard(() => ex.eng_init()); },
    /** Applies whole records in order, a capacity at a time: true, or false with engine.degraded named. */
    ingest(records) {
      if (records.length % RECORD !== 0) return !stop(`${records.length} values are not whole records`);
      return guard(() => {
        for (let i = 0; i < records.length; i += IN_CAP * RECORD) {
          const chunk = records.subarray(i, i + IN_CAP * RECORD);
          views();
          input.set(chunk);
          const code = ex.eng_ingest(chunk.length / RECORD);
          if (code !== 0) return !stop(`eng_ingest returned ${code} in records ${i / RECORD} to ${(i + chunk.length) / RECORD}`);
        }
        return true;
      }, false);
    },
    view(w, h, occlusion, dprMilli) { guard(() => ex.eng_view(w, h, occlusion, dprMilli)); },
    stop(kind, idx) { guard(() => ex.eng_stop(kind, idx)); },
    orbit(dxMilli) { guard(() => ex.eng_orbit(dxMilli)); },
    motion(reduced, tier) { guard(() => ex.eng_motion(reduced, tier)); },
    /** The frame at t (ms after the scope's epoch): eng_step's dirty bits, 0 once degraded. */
    step(t) { return guard(() => ex.eng_step(t) >>> 0, 0); },
    /** The frame, laid out by abi.js's OUT; empty once degraded. */
    out() { return guard(() => { views(); return output; }, EMPTY_F32); },
    /** This step's events, EVENT.size values each; empty once degraded. */
    events() { return guard(() => { views(); return events.subarray(0, ex.eng_ev_len()); }, EMPTY_I32); },
  };
  function stop(message) {
    engine.degraded = { code: ERROR, message };
    return true;
  }
  function guard(fn, fallback) {
    if (engine.degraded) return fallback;
    try {
      return fn();
    } catch (err) {
      stop("the engine trapped: " + why(err));
      return fallback;
    }
  }
  return { engine, degraded: null };
}

