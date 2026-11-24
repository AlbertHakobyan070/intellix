// Sign-in and the session (docs/contracts/M7.md sections 6.2, 2.4, 2.5, 2.8; ported from ARGUS static/auth.js at 44f7076,
// which sent initData on every call: here it is exchanged once for a session token).
//
//   signIn(): initData is the SDK's (`window.Telegram?.WebApp`), read as it is. Without the SDK (the local page, section
//     6.1) it is the fragment's `tgWebAppData`, as `dsa console open` writes it (section 2.8), copied to sessionStorage
//     once the server accepted it and before app.js's normaliseLocation() drops the fragment, as the SDK keeps its own
//     launch parameters, so a reload signs in again until that initData's hour ends. A fragment the server refuses is
//     never stored: a link cannot replace the initData a tab signs in with. Without a fragment it is the stored one.
//     Then `POST /api/session` with `Authorization: tma <initData>`;
//     `{token, expiresAt}` stays in this module's memory and nowhere else. A refusal throws api.js's ApiError; a 401
//     `expired` (initData too old, dated ahead, or from before the last /logout) calls expired(message) first.
//   token(): the session token, or null.
//   onExpired(fn): registers fn(message); app.js paints the expired panel there.
//   expired(message): runs those callbacks once, however many 401s arrive (api.js, stream.js and the studio's client
//     call it; R6-2); one registered after that is called at once with the same message.
//
// Nothing here is logged, and no value of initData or of the token reaches a URL the server sees.
import { ApiError, request } from "./api.js";

const STORE = "dsa.initData";                 // sessionStorage: the local page's initData only, never the token
let session = null;                           // {token, expiresAt}
let ended = null;                             // {message} once expired() ran
const listeners = [];

// {raw, keep}: keep is true for the fragment's, which is stored only once the server accepted it
function initData() {
  const sdk = window.Telegram?.WebApp;
  if (sdk) return { raw: sdk.initData || "", keep: false };
  const at = location.hash.search(/(?:^#|[?&])tgWebAppData=/);
  if (at >= 0) return { raw: new URLSearchParams(location.hash.slice(at + 1)).get("tgWebAppData") || "", keep: true };
  return { raw: sessionStorage.getItem(STORE) || "", keep: false };
}

export async function signIn() {
  const found = initData();                   // read before anything awaits: the fragment is still whole
  try {
    const out = await request("POST", "/api/session", { headers: { Authorization: `tma ${found.raw}` } });
    session = { token: out.token, expiresAt: out.expires_at };
    if (found.keep) sessionStorage.setItem(STORE, found.raw);
  } catch (e) {
    if (e instanceof ApiError && e.status === 401 && e.code === "expired") expired(e.message);
    throw e;
  }
}

export function token() {
  return session ? session.token : null;
}

export function onExpired(fn) {
  listeners.push(fn);
  if (ended) fn(ended.message);
}

export function expired(message) {
  if (ended) return;
  ended = { message };
  session = null;
  for (const fn of listeners) fn(message);
}
