// The studio's delta, applied in the browser (docs/contracts/M7.md sections 9.1 and 30.3's 6.2; S1).
//
//   applyDelta(snapshot, delta) -> snapshot: studio/projector.py's apply_delta in JavaScript, over the JSON the api serves
//     (a StudioSnapshot and a StudioDelta). Pure: a new object, the inputs unchanged.
//
// Contract (the Python function's, line by line; tests/studio/test_delta_js.py compares both on M7-8's goldens):
// - The new snapshot is at `delta.at` with `delta.cursor`.
// - The delta's one field says what changes: a presence or a station replaces its own; a transient is added (one with the
//   same id is replaced); a run is added or replaced, the chips kept in tag order (shorter tags first, then by tag);
//   `run_id` (run_removed) takes the run's chip and its transients; `banners` is the whole list.
// - Then the transients whose window ended (`at + duration_ms <= delta.at`) are dropped, the rest sorted by (`at`, `id`).
// - Instants are compared to the microsecond, as Python compares datetimes: an ISO 8601 string with a zone, its fraction
//   kept to six digits. Anything else is a TypeError.

const ISO = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})$/;

function micros(iso) {
  const found = ISO.exec(iso);
  if (!found) throw new TypeError(`applyDelta: ${String(iso)} is not an ISO 8601 instant with a zone`);
  return Date.parse(found[1] + found[3]) * 1000 + Number((found[2] ?? "").padEnd(6, "0").slice(0, 6));
}

const order = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

export function applyDelta(snapshot, delta) {
  let { agents, stations, transients, runs, banners } = snapshot;
  if (delta.presence != null) {
    agents = agents.map((a) => (a.agent === delta.presence.agent ? delta.presence : a));
  } else if (delta.station != null) {
    stations = stations.map((s) => (s.station === delta.station.station ? delta.station : s));
  } else if (delta.transient != null) {
    transients = [...transients.filter((t) => t.id !== delta.transient.id), delta.transient];
  } else if (delta.run != null) {
    runs = [...runs.filter((r) => r.run_id !== delta.run.run_id), delta.run]
      .sort((a, b) => a.tag.length - b.tag.length || order(a.tag, b.tag));
  } else if (delta.run_id != null) {
    runs = runs.filter((r) => r.run_id !== delta.run_id);
    transients = transients.filter((t) => t.run_id !== delta.run_id);
  } else if (delta.banners != null) {
    banners = delta.banners;
  }
  const at = micros(delta.at);
  const live = transients.filter((t) => micros(t.at) + t.duration_ms * 1000 > at)
    .sort((a, b) => micros(a.at) - micros(b.at) || order(a.id, b.id));
  return { ...snapshot, at: delta.at, cursor: delta.cursor, agents, stations, transients: live, runs, banners };
}
