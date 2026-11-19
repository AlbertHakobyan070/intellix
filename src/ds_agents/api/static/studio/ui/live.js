// The studio's live client over stream.js (docs/contracts/M7.md sections 9.3, 30.3's 6.2 and 30.4's 9.6; S1).
//
//   openStudio(scope, {signal, onEvent, onState}) -> {snapshot, close()}
//     scope {run_id, project}, a null field meaning every run (section 9.3's `?run=&project=`, a null one left out).
//     GET /api/studio?<scope> first (a plain read, section 5.2); then openStream({url: /api/studio/stream?<scope>,
//     pollUrl: /api/studio?<scope>, lastId: snapshot.cursor, studio: true}), whose frames and polls reach onEvent(kind,
//     data, cursor) and whose states reach onState(state, reason) (section 5.4). `signal` ends the first read only.
//
// Contract:
// - The first read is api.js's: a refusal throws its ApiError, and a 401 has called expired(<its message>) once
//   (section 6.2; R7-3); nothing is opened then. On the stream and the poll a 401 is stream.js's: state "expired", then
//   one expired(<its message>).
// - Every request goes to the console's own /api/ with the session's Bearer (api.js and stream.js hold that).
import { api } from "../../api.js";
import { openStream } from "../../stream.js";

function query(scope) {
  const out = new URLSearchParams();
  if (scope?.run_id != null) out.set("run", scope.run_id);
  if (scope?.project != null) out.set("project", scope.project);
  const text = out.toString();
  return text ? "?" + text : "";
}

export async function openStudio(scope, { signal, onEvent, onState } = {}) {
  const tail = query(scope);
  const snapshot = await api("GET", "/api/studio" + tail, { signal });
  const stream = openStream({ url: "/api/studio/stream" + tail, pollUrl: "/api/studio" + tail, lastId: snapshot.cursor,
    onEvent, onState, studio: true });
  return { snapshot, close: stream.close };
}
