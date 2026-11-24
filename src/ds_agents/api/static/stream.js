// The console's live client (docs/contracts/M7.md section 5.4; ADR-0005). Adapted from the M0 spike's fetch-stream client
// (prototypes/sse_tunnel/static/stream.js and state.js): the same block parser, stall watchdog and terminal 401.
//
// openStream({url, pollUrl, lastId, onEvent, onState}) -> {close()}
//   url: the SSE route; pollUrl: its polling route, or null for /api/stream (then GET /api/home is polled);
//   lastId: the last seq the view holds (a run stream), or null (the home stream, whose frames have no id);
//   onEvent(kind, data, id): one frame or one polled event; data is the parsed JSON (an EventView, a HomeView, or
//     {last_seq} for "reset"), id its seq as a number, or null ("home", "reset");
//   onState(state, reason): state "live" | "reconnecting" | "polling" | "offline" | "expired"; reason is "ios",
//     "quick_tunnel" or "failures" with "polling" and "offline", else null. Called when the state or its reason changes.
//
// Contract:
// - Imports (R6-2): `token` and `expired` from ./auth.js, nothing else. Every request carries
//   Authorization: "Bearer " + token(). The module touches no DOM: text leaves it only through the two callbacks.
// - Start: Telegram's platform "ios" polls from the start (reason "ios", ADR-0005 Status); a hostname ending in
//   .trycloudflare.com polls (reason "quick_tunnel", D14); otherwise the stream.
// - Stream: fetch + ReadableStream; frames dispatched by `event:`; the last `id:` (or a reset's `last_seq`) is the
//   cursor, sent as Last-Event-ID. 30 s with no byte aborts the fetch: a failure.
// - Reconnect: a failure is an attempt that did not end cleanly, or a 200 with no byte. After one the view waits 1, 2, 4,
//   then 8 s (and stays at 8); a stream that held for 30 s after its first byte starts the waits at 1 s again. A 200
//   whose first byte arrives resets the count of failures in a row. A body that ends cleanly (the server's 30 min
//   recycle) reconnects at once and is not a failure. One that ends cleanly within 2 s of its first byte is not the
//   recycle: it is no failure either (it never leads to polling), but the view waits as after one, so a server that
//   keeps answering 200 and ending cannot make the view ask without pause.
// - Fallback: 3 failures in a row: poll every 2 s, reason "failures", for the rest of the view's life.
// - Polling: one request at a time, 15 s each, pages of 200 until one is shorter; every polling request carries
//   poll=<reason>, GET /api/home included (FC-6). 3 failed polls in a row: state "offline"; polling goes on. Home is
//   given when it changed but for `at`, as the stream gives it (section 5.3). A page whose last_seq is below the cursor
//   is the stream's reset (section 5.1).
// - 401: terminal on the stream and the poll: state "expired", then expired(<the 401's message>); no retry.
// - Visibility: not used; Telegram Desktop never fires the page-visibility event (ADR-0005:70-71).
// - A callback that throws does not stop the view: its error is thrown again from a timer, so the page's error handler
//   sees it.
//
// The studio mode (section 30.3's 6.2, S1): openStream({url, pollUrl, lastId, onEvent, onState, studio = false}). The
// line below keeps M7-3's five names (tests/ui/test_stream.py pins it), so `studio` is read from the options object.
// - studio: true: an id is an opaque cursor matching CURSOR, `lastId` one or null; it is sent back verbatim as
//   Last-Event-ID. A frame whose id is any other value, or that has none, fails the stream (a failure, as above): it and
//   the rest of its body reach no callback, and the next request resumes from the last good cursor.
// - Each poll is one GET of pollUrl (which must be given) with after=<cursor> (omitted before the first) and
//   poll=<reason>, answering a StudioPoll: onEvent("snapshot", poll.snapshot, poll.cursor) when it is set, then
//   onEvent(delta.kind, delta, delta.cursor) for each delta; the next poll is after poll.cursor. Before the first cursor
//   the route answers the scope's StudioSnapshot (section 9.3), given as onEvent("snapshot", it, it.cursor). An answer
//   holding a cursor that is no cursor is a failed poll: nothing of it is given.
// - Every other rule above holds as written. studio: false is section 5.4 byte for byte in behaviour.

import { expired, token } from "./auth.js";

const STALL_MS = 30000; // twice the server's 15 s heartbeat (ADR-0005:21-24)
const SETTLED_MS = 30000; // a stream that held this long after its first byte starts the backoff again
const QUICK_MS = 2000; // a clean end sooner than this after the first byte is not the recycle: the view waits first
const BACKOFF_MS = [1000, 2000, 4000, 8000];
const FAILURES_MAX = 3;
const POLL_EVERY_MS = 2000;
const POLL_TIMEOUT_MS = 15000;
const POLL_LIMIT = 200; // section 5.2's default page
const OFFLINE_AFTER = 3;
const HOME_POLL_URL = "/api/home";
const TUNNEL_SUFFIX = ".trycloudflare.com";
const CURSOR = /^[0-9a-f]{8}\.[0-9]+$/; // the studio's <epoch>.<n> (section 9.2)

function surface(error) {
  setTimeout(() => { throw error; }, 0);
}

// Complete "\n\n"-terminated blocks out of text: [[{event, data, id}, ...], rest]. A comment (": hb") and `retry:` give
// a block with no event, which the caller skips.
function parseBlocks(text) {
  const blocks = [];
  let end;
  while ((end = text.indexOf("\n\n")) >= 0) {
    const block = { event: null, data: null, id: null };
    for (const line of text.slice(0, end).split("\n")) {
      if (line.startsWith("event: ")) block.event = line.slice(7);
      else if (line.startsWith("data: ")) block.data = line.slice(6);
      else if (line.startsWith("id: ")) block.id = line.slice(4);
    }
    text = text.slice(end + 2);
    blocks.push(block);
  }
  return [blocks, text];
}

function seq(value) {
  if (!Number.isSafeInteger(value) || value < 0) throw new Error("the stream gave a cursor that is no seq");
  return value;
}

function opaque(value) {
  if (typeof value !== "string" || !CURSOR.test(value)) throw new Error("the studio gave an id that is no cursor");
  return value;
}

export function openStream({ url, pollUrl, lastId, onEvent, onState }) {
  const studio = arguments[0].studio === true; // the sixth option of section 30.3's 6.2 (see the contract above)
  if (studio && pollUrl == null) throw new TypeError("openStream: the studio mode polls its own route, and none was given");
  if (studio && lastId != null && (typeof lastId !== "string" || !CURSOR.test(lastId))) {
    throw new TypeError("openStream: the studio's lastId is not a cursor");
  }
  for (const path of [url, pollUrl ?? HOME_POLL_URL]) { // the bearer goes to the console's own API only, as api() holds
    if (!String(path).startsWith("/api/")) throw new TypeError(`openStream: ${String(path).split("?")[0]} is not an /api/ path`);
  }
  let closed = false;
  let cursor = lastId ?? null; // the last seq given to onEvent; null on the home stream
  let request = null; // the open request's AbortController
  let timer = null; // the pending wait and its resolver
  let wake = null;
  let state = null;
  let stateReason = null;
  let failures = 0; // failed attempts in a row; a first byte resets it
  let step = 0; // the next wait's place in BACKOFF_MS
  let liveSince = null; // when the open stream's first byte came
  let lastHome = null; // the last Home given, without `at`

  function emit(kind, data, id) {
    if (closed) return;
    try { onEvent(kind, data, id); } catch (error) { surface(error); }
  }

  function say(next, reason) {
    if (closed || (next === state && reason === stateReason)) return;
    state = next;
    stateReason = reason;
    try { onState(next, reason); } catch (error) { surface(error); }
  }

  function close() {
    closed = true;
    if (request) request.abort();
    clearTimeout(timer);
    if (wake) wake();
  }

  function sleep(ms) {
    return new Promise((resolve) => {
      wake = resolve;
      timer = setTimeout(resolve, ms);
    });
  }

  // The 401's message for the expired panel (section 6.2). The 401 itself is the fact: a body that is not the api's
  // error envelope gives an empty message, and the panel shows its fixed text alone.
  async function refuse(response) {
    let message = "";
    try {
      const body = await response.json();
      if (typeof body?.error?.message === "string") message = body.error.message;
    } catch { /* see above */ }
    if (closed) return;
    say("expired", null);
    close();
    expired(message);
  }

  function dispatch(block) {
    if (block.event === null || block.data === null) return; // a heartbeat or `retry:`
    if (studio) {
      const id = opaque(block.id); // before the parse and the cursor: a bad id fails the stream and is never kept
      const data = JSON.parse(block.data);
      cursor = id;
      emit(block.event, data, id);
      return;
    }
    const data = JSON.parse(block.data);
    if (block.event === "reset") { // section 5.1: the view drops its timeline; the stream goes on from last_seq + 1
      cursor = seq(data.last_seq);
      emit("reset", data, null);
    } else if (block.id === null) {
      emit(block.event, data, null);
    } else {
      if (!/^[0-9]+$/.test(block.id)) throw new Error("the stream gave an id that is no seq");
      cursor = seq(Number(block.id)); // before the callback: a view that throws is not sent the frame again
      emit(block.event, data, cursor);
    }
  }

  // One stream request: true when its body ended cleanly after at least one byte; throws on every other end but a 401.
  async function attempt() {
    const controller = new AbortController();
    request = controller;
    let watchdog = null;
    const arm = () => {
      clearTimeout(watchdog);
      watchdog = setTimeout(() => controller.abort(), STALL_MS);
    };
    arm();
    try {
      const headers = { Authorization: "Bearer " + token(), Accept: "text/event-stream" };
      if (cursor !== null) headers["Last-Event-ID"] = String(cursor);
      const response = await fetch(url, { headers, signal: controller.signal });
      if (response.status === 401) {
        await refuse(response);
        return false;
      }
      if (response.status !== 200) throw new Error("the stream answered " + response.status);
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let text = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) {
          if (liveSince === null) throw new Error("the stream ended with no byte");
          return true;
        }
        arm();
        if (liveSince === null) {
          liveSince = Date.now();
          failures = 0;
          say("live", null);
        }
        let blocks;
        [blocks, text] = parseBlocks(text + decoder.decode(value, { stream: true }));
        for (const block of blocks) {
          if (closed) return false;
          dispatch(block);
        }
      }
    } finally {
      clearTimeout(watchdog);
      controller.abort(); // a body left unread (a refusal, a bad frame) is not kept open
      if (request === controller) request = null;
    }
  }

  async function stream() {
    for (;;) {
      let clean = false;
      liveSince = null;
      try { clean = await attempt(); } catch { clean = false; } // every failure is counted and shown as a state below
      if (closed) return;
      const held = liveSince === null ? 0 : Date.now() - liveSince;
      if (clean && held >= QUICK_MS) {
        step = 0;
        continue;
      }
      if (!clean) failures += 1; // a clean end that came too soon is no failure, but it waits like one: no hot loop
      if (held >= SETTLED_MS) step = 0;
      if (failures >= FAILURES_MAX) {
        await poll("failures");
        return;
      }
      say("reconnecting", null);
      await sleep(BACKOFF_MS[step]);
      step = Math.min(step + 1, BACKOFF_MS.length - 1);
      if (closed) return;
    }
  }

  // One polling request: the parsed body, or null after a 401; throws on every other answer, a timeout included.
  async function get(reason) {
    const target = new URL(pollUrl ?? HOME_POLL_URL, location.href);
    target.searchParams.set("poll", reason);
    if (studio) {
      if (cursor !== null) target.searchParams.set("after", cursor);
    } else if (pollUrl != null) {
      target.searchParams.set("after", String(cursor ?? 0));
      target.searchParams.set("limit", String(POLL_LIMIT));
    }
    const controller = new AbortController();
    request = controller;
    const watchdog = setTimeout(() => controller.abort(), POLL_TIMEOUT_MS);
    try {
      const response = await fetch(target, { headers: { Authorization: "Bearer " + token() }, signal: controller.signal });
      if (response.status === 401) {
        await refuse(response);
        return null;
      }
      if (response.status !== 200) throw new Error("the poll answered " + response.status);
      return await response.json();
    } finally {
      clearTimeout(watchdog);
      if (request === controller) request = null;
    }
  }

  // One poll: the studio's one answer, Home once, or a run's pages until one is shorter than the limit (section 5.2).
  async function round(reason) {
    if (studio) {
      const body = await get(reason);
      if (body === null || closed) return;
      const answer = cursor === null && !("deltas" in body) ? { cursor: body.cursor, snapshot: body, deltas: [] } : body;
      const next = opaque(answer.cursor); // every cursor is checked before anything of the answer is given
      answer.deltas.forEach((delta) => opaque(delta.cursor));
      if (answer.snapshot != null) {
        cursor = next;
        emit("snapshot", answer.snapshot, next);
      }
      for (const delta of answer.deltas) {
        if (closed) return;
        cursor = delta.cursor;
        emit(delta.kind, delta, delta.cursor);
      }
      cursor = next;
      return;
    }
    if (pollUrl == null) {
      const home = await get(reason);
      if (home === null || closed) return;
      const { at: _at, ...rest } = home;
      const content = JSON.stringify(rest);
      if (content !== lastHome) {
        lastHome = content;
        emit("home", home, null);
      }
      return;
    }
    for (;;) {
      const page = await get(reason);
      if (page === null || closed) return;
      if (seq(page.last_seq) < (cursor ?? 0)) { // a restored database: the stream's reset
        cursor = page.last_seq;
        emit("reset", { last_seq: page.last_seq }, null);
      }
      for (const event of page.events) {
        if (closed) return;
        cursor = seq(event.seq);
        emit(event.kind, event, cursor);
      }
      if (page.events.length < POLL_LIMIT) return;
    }
  }

  async function poll(reason) {
    let failed = 0;
    say("polling", reason);
    for (;;) {
      try {
        await round(reason);
        failed = 0;
        say("polling", reason);
      } catch { // counted; shown as "offline" at the third in a row
        failed += 1;
        if (failed >= OFFLINE_AFTER) say("offline", reason);
      }
      if (closed) return;
      await sleep(POLL_EVERY_MS);
      if (closed) return;
    }
  }

  function start() {
    if (closed) return;
    if (window.Telegram?.WebApp?.platform === "ios") poll("ios");
    else if (location.hostname.endsWith(TUNNEL_SUFFIX)) poll("quick_tunnel");
    else stream();
  }

  queueMicrotask(start); // after openStream returned, so a callback can use the handle
  return { close };
}
