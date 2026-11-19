// studio/engine/encode.js: StudioSnapshot, StudioDelta and Keyframe to the engine's records (docs/contracts/M7.md section
// 30.4, abi.v1; S3).
//
// Contract:
// - A record is 8 x i32, [op, at_ms, a, b, c, d, e, f]; every method returns an Int32Array of whole records. No text leaves
//   this module: the engine gets enum indices, times, cents and counts only.
// - at_ms counts ms after the scope's epoch: the first snapshot's `at` live, the timeline's `start` in replay. Before a time
//   would leave i32 the encoder re-bases: a reset at the new epoch, then the latest presence, station and active transient it
//   has sent. A `since` before the epoch by more than 2^31 - 1 ms is NEVER (-2^31): the projector's 1970 `since` of an agent
//   never active in scope (projector.py:102, :1029), which the engine draws settled.
// - Each Transient.id is sent once per epoch (a set cleared at each reset): consecutive keyframes repeat the transients active
//   at their instant (studio/models.py:158).
// - An unknown enum value or a station number that is no finite number throws a TypeError, a time outside i32 ms of the
//   epoch or a negative station number a RangeError, before any state of the encoder changes. A station's count, seconds
//   or cents above i32 saturate at 2^31 - 1: the projector serves up to 1e12, and one absurd value must not refuse the frame.
// - Run slots are the dag_board's first three rows (tags A, B, C: the order of snapshot.runs, projector.py:999); a slot's
//   `run` record carries its row's step count and its first 64 steps follow as board_step records; an emptied slot gets
//   `run_removed`. The kernels station sends its first 16 kernels; its n1 is the whole count, so the DOM can show "+n".
// - A record's place is the station of activities[0].tool by projector.py:267-274's rule, its target activities[0].targets[0].

import { AGENT, ARENA, ARTIFACT_FAMILY, BOARD_STATE, FLAG_KIND, KERNEL_STATE, NEVER, OP, PRESENCE_STATE, STATION,
  STATION_STATE, TARGET_STATION, TRANSIENT_KIND } from "./abi.js";

const I32_MAX = 2147483647;
const TIME = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})$/;
const BUDGET = ["warning_80", "exhausted"];

/** Milliseconds since 1970 of an ISO 8601 time with its offset (pydantic's and isoformat's forms); sub-ms digits cut.
 *  Integer arithmetic only (the civil-from-days inverse): the encoder reads no clock. */
export function timeMs(text) {
  const m = TIME.exec(typeof text === "string" ? text : "");
  const [y0, mo, d, h, mi, s] = m ? m.slice(1, 7).map(Number) : [];
  if (!m || mo < 1 || mo > 12 || d < 1 || d > 31 || h > 23 || mi > 59 || s > 59) {
    throw new TypeError("not a time with an offset: " + String(text).slice(0, 40));
  }
  const y = y0 - (mo <= 2 ? 1 : 0);
  const era = Math.floor(y / 400);
  const yoe = y - era * 400;
  const doy = Math.floor((153 * (mo + (mo > 2 ? -3 : 9)) + 2) / 5) + d - 1;
  const doe = yoe * 365 + Math.floor(yoe / 4) - Math.floor(yoe / 100) + doy;
  const days = era * 146097 + doe - 719468;
  let t = (((days * 24 + h) * 60 + mi) * 60 + s) * 1000 + Number((m[7] || "").padEnd(3, "0").slice(0, 3));
  if (m[8] !== "Z") t -= (m[8][0] === "-" ? -1 : 1) * (Number(m[8].slice(1, 3)) * 60 + Number(m[8].slice(4, 6))) * 60000;
  return t;
}

function index(list, value, what) {
  const i = list.indexOf(value);
  if (i < 0) throw new TypeError(`unknown ${what}: ${String(value).slice(0, 40)}`);
  return i;
}

function code(name) {                                      // an agent, 16 + a station, -1 for none
  if (name == null) return -1;
  const agent = AGENT.indexOf(name);
  return agent >= 0 ? agent : TARGET_STATION + index(STATION, name, "agent or station");
}

function stationOfTool(tool) {                             // projector.py:267-274
  if (tool == null) return -1;
  if (tool.startsWith("sandbox.")) return STATION.indexOf("kernels");
  if (tool.startsWith("noetrix.")) return STATION.indexOf("vault");
  return tool.startsWith("argus.") || tool.startsWith("web.") ? STATION.indexOf("window") : -1;
}

// absent: -1; seconds, cents and counts rounded and saturated at i32 (the projector admits up to 1e12, projector.py:109)
function num(value) {
  if (value == null) return -1;
  if (typeof value !== "number" || !Number.isFinite(value)) throw new TypeError("not a number: " + String(value).slice(0, 40));
  const n = Math.round(value);
  if (n < -1) throw new RangeError("a number below the record's range: " + value);
  return Math.min(n, I32_MAX);
}

function rec(op, at, a = 0, b = 0, c = 0, d = 0, e = 0, f = 0) {
  return [op, at, a, b, c, d, e, f];
}

function stationNumbers(s) {
  const d = s.detail || {};
  switch (s.station) {
    case "ledger":
      return [d.used == null ? -1 : num(d.used * 100), d.cap == null ? -1 : num(d.cap * 100),
        d.budget == null ? 0 : index(BUDGET, d.budget, "budget") + 1, -1];
    case "clock": return [num(d.p50_s), num(d.p80_s), d.owner_wait == null ? -1 : d.owner_wait ? 1 : 0, -1];
    case "owner": return [num(d.gates), num(d.questions), -1, -1];
    case "vault": return [num(d.evidence), -1, -1, -1];
    case "kernels": return [(d.kernels || []).length, -1, -1, -1];
    case "dag_board": return [(d.runs || []).length, -1, -1, -1];
    default: return [-1, -1, -1, -1];
  }
}

export class Encoder {
  constructor() {
    this.epoch = null;            // ms since 1970
    this.seen = new Set();        // Transient.id sent since the last reset
    this.slots = [false, false, false];
    this.agents = new Map();      // the latest presence and station sent, and the transients: re-sent at a re-base
    this.stations = new Map();
    this.transients = [];
  }

  /** Live: the epoch is the first snapshot's `at` (or this one's, when it would leave i32); a reset, then every entity. */
  snapshot(snap) {
    const at = timeMs(snap.at);
    if (this.epoch === null || Math.abs(at - this.epoch) > I32_MAX) this.epoch = at;
    const state = this._fresh();
    const out = this._entities(state, at - this.epoch, snap.agents, snap.stations, snap.transients);
    return this._commit(state, at, out);
  }

  /** Replay: the epoch is the timeline's start; a reset there. Its keyframes follow through keyframe(). */
  timeline(timeline) {
    const start = timeMs(timeline.start);
    this.epoch = start;
    const state = this._fresh();
    return this._commit(state, start, this._entities(state, 0, [], [], []));
  }

  /** The agents and stations that changed, and the transients active at `kf.at` not yet sent. */
  keyframe(kf) {
    const at = timeMs(kf.at);
    const state = this._state(at);
    const out = state.out;
    const atMs = at - state.epoch;
    for (const p of kf.agents) out.push(this._presence(state, atMs, p));
    for (const s of kf.stations) out.push(...this._station(state, atMs, s));
    for (const t of kf.transients) out.push(...this._transient(state, t));
    return this._commit(state, at, out);
  }

  /** One StudioDelta, in cursor order. A run, run_removed or banner delta has no record: run slots follow the dag_board. */
  delta(delta) {
    const at = timeMs(delta.at);
    const state = this._state(at);
    const atMs = at - state.epoch;
    if (delta.kind === "presence") state.out.push(this._presence(state, atMs, delta.presence));
    else if (delta.kind === "station") state.out.push(...this._station(state, atMs, delta.station));
    else if (delta.kind === "transient") state.out.push(...this._transient(state, delta.transient));
    else if (!["run", "run_removed", "banner"].includes(delta.kind)) throw new TypeError("unknown delta kind: " + delta.kind);
    return this._commit(state, at, state.out);
  }

  // --- internals: every record is built against a working copy of the state, committed only when nothing threw -----------

  _fresh() {
    return { epoch: this.epoch, seen: new Set(), slots: [false, false, false], agents: new Map(), stations: new Map(),
      transients: [], out: [] };
  }

  _state(at) {
    if (this.epoch === null) throw new TypeError("a snapshot or a timeline comes first");
    if (at - this.epoch <= I32_MAX && at - this.epoch >= -I32_MAX) {
      return { epoch: this.epoch, seen: new Set(this.seen), slots: [...this.slots], agents: new Map(this.agents),
        stations: new Map(this.stations), transients: [...this.transients], out: [] };
    }
    const active = this.transients.filter((t) => timeMs(t.at) + t.duration_ms > at);     // re-base: a reset at `at`
    const state = { ...this._fresh(), epoch: at };
    state.out = this._entities(state, 0, [...this.agents.values()], [...this.stations.values()], active);
    return state;
  }

  _entities(state, atMs, agents, stations, transients) {
    const out = [rec(OP.reset, atMs)];
    for (const p of agents) out.push(this._presence(state, atMs, p));
    for (const s of stations) out.push(...this._station(state, atMs, s));
    for (const t of transients) out.push(...this._transient(state, t));
    return out;
  }

  _commit(state, at, out) {
    this.epoch = state.epoch;
    this.seen = state.seen;
    this.slots = state.slots;
    this.agents = state.agents;
    this.stations = state.stations;
    this.transients = state.transients.filter((t) => timeMs(t.at) + t.duration_ms > at);
    return Int32Array.from(out.flat());
  }

  _ms(state, text) {
    const v = timeMs(text) - state.epoch;
    if (v > I32_MAX || v < -I32_MAX) throw new RangeError("a time outside i32 ms of the epoch: " + text);
    return v;
  }

  _presence(state, atMs, p) {
    const act = p.activities && p.activities[0];
    const sinceMs = timeMs(p.since) - state.epoch;
    if (sinceMs > I32_MAX) throw new RangeError("a since after the epoch by more than i32 ms: " + p.since);
    const flags = (p.flags || []).reduce((bits, f) => bits | (1 << index(FLAG_KIND, f.kind, "flag kind")), 0);
    const target = act && act.targets && act.targets.length ? code(act.targets[0]) : -1;
    const record = rec(OP.presence, atMs, index(AGENT, p.agent, "agent"), index(PRESENCE_STATE, p.state, "presence state"),
      sinceMs < -I32_MAX ? NEVER : sinceMs, flags, act ? stationOfTool(act.tool) : -1, target);
    state.agents.set(p.agent, p);
    return record;
  }

  _station(state, atMs, s) {
    const id = index(STATION, s.station, "station");
    const out = [rec(OP.station, atMs, id, index(STATION_STATE, s.state, "station state"), ...stationNumbers(s))];
    const detail = s.detail || {};
    if (s.station === "kernels") {
      (detail.kernels || []).slice(0, ARENA.kernels).forEach((k, i) => {
        out.push(rec(OP.kernel, atMs, i, index(KERNEL_STATE, k.state, "kernel state"), k.egress_host ? 1 : 0));
      });
    } else if (s.station === "dag_board") {
      const rows = detail.runs || [];
      for (let slot = 0; slot < ARENA.run_slots; slot += 1) {
        const row = rows[slot];
        if (row) {
          const steps = row.steps || [];
          out.push(rec(OP.run, atMs, slot, steps.length));
          steps.slice(0, ARENA.board_steps).forEach((step, j) => {
            out.push(rec(OP.board_step, atMs, slot, j, index(BOARD_STATE, step.state, "board state")));
          });
        } else if (state.slots[slot]) {
          out.push(rec(OP.run_removed, atMs, slot));
        }
        state.slots[slot] = Boolean(row);
      }
    }
    state.stations.set(s.station, s);
    return out;
  }

  _transient(state, t) {
    if (state.seen.has(t.id)) return [];
    const kinds = (t.artifact_kinds || []).slice(0, 3);
    const families = kinds.reduce((bits, kind, i) => {
      if (!Object.hasOwn(ARTIFACT_FAMILY, kind)) throw new TypeError("unknown artifact kind: " + String(kind).slice(0, 40));
      return bits | ((ARTIFACT_FAMILY[kind] + 1) << (4 * i));
    }, 0);
    if (!Number.isInteger(t.duration_ms) || t.duration_ms < 0 || t.duration_ms > 60000) {
      throw new RangeError("a transient's duration outside 0..60000 ms: " + t.duration_ms);
    }
    const record = rec(OP.transient, this._ms(state, t.at), index(TRANSIENT_KIND, t.kind, "transient kind"), code(t.source),
      code(t.target), t.duration_ms, families);
    state.seen.add(t.id);
    state.transients.push(t);
    return [record];
  }
}
