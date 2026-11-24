"""The studio's live client in a real browser: `stream.js`'s studio mode, `studio/ui/live.js` and `studio/ui/session.js`
(docs/contracts/M7.md section 30.3's 6.2 and 6.5, section 30.4's live clock, sections 5.4 and 9.3; S1's acceptance in
section 30.5; R7-3, FC-6; CONSOLE_DESIGN.md section 4.8; AGENT_STUDIO.md:411).

The page is the console's own origin (`tests/ui/conftest.py`'s `console`: the app over fakes, the real static files and the
real CSP), so every module is served as the api serves it. S2's studio routes are not on this branch: `Api` answers
`/api/studio`, `/api/studio/stream`, `/api/home` and `/api/stream` through `page.route`, from M7-8's scenario goldens. A
stream is fulfilled whole (frames, then a clean end), refused, or held unanswered. S3's scene is `FAKE_SCENE`, served at
`/static/studio/scene/scene.js`, recording each call in `window.__scene`; one test answers it 404. The tests of the stream
and the session's own state run on a bare page with `auth.js` stubbed (`token()` a test token, `expired()` recorded,
`onExpired()` kept); the route-change test runs the real shell (`app.js`, its router and sign-in) with a stand-in
`views/home.js` that holds the session as Home will. The browser's timers, `performance.now()` and animation frames are
Playwright's fake clock, paused; nothing leaves the console's origin."""
from __future__ import annotations

import json
import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit

import pytest

pytest.importorskip("playwright")

from playwright.sync_api import Browser, Page, Route  # noqa: E402

from ds_agents.api import server  # noqa: E402
from ds_agents.studio import projector  # noqa: E402
from ds_agents.studio.models import StudioSnapshot  # noqa: E402
from tests.ui.conftest import Console, Shell  # noqa: E402

pytestmark = pytest.mark.ui

GOLDEN = Path(__file__).resolve().parents[2] / "contracts" / "golden" / "studio_scenario_t2_ab_test.v1.json"
TOKEN = "ZQX-M7-STUDIO-TOKEN"                                  # a sentinel, never a real token
RUN = "run_01JAAAAAAAAAAAAAAAAAAAAAAA"
EPOCH = "0a1b2c3d"
STREAM, POLL, HOME_STREAM, HOME = "/api/studio/stream", "/api/studio", "/api/stream", "/api/home"
RETRY = "retry: 2000\n\n"
REASONS = ("ios", "quick_tunnel", "failures")
MESSAGE = "The session has ended. Open the console again."
T0 = 1_800_000_000          # the page's wall clock at install, in s (Playwright's Python clock takes seconds): far from the db's
STALL = 30_000
AUTH_STUB = f"""
export function token() {{ return "{TOKEN}"; }}
export function expired(message) {{
  (window.__expired ??= []).push([message, (window.__states ?? []).map((state) => state[0]).join(",")]);
}}
export function onExpired(fn) {{ (window.__onExpired ??= []).push(fn); }}
"""
# S3's scene as section 30.4 states it, recording every call: a value is named by its cursor, an element by its
# data-stage. Its options' functions are kept for the test to call.
FAKE_SCENE = """\
const log = (window.__scene ??= { created: 0, calls: [] });
const name = (v) => (v instanceof Element ? `#${v.dataset.stage}` : v && typeof v === "object" ? v.cursor ?? "object" : v);
export async function createScene(stage, options) {
  log.created += 1;
  log.calls.push(["createScene", name(stage), options.quality, options.reducedMotion, options.signal instanceof AbortSignal]);
  window.__scenePick = options.onPick;
  window.__sceneEvent = options.onEvent;
  const note = (method) => (...args) => { log.calls.push([method, ...args.map(name)]); };
  const scene = { tier: "2d", degraded: null, levels: () => [],
    info: () => ({ contexts: 1, drawCalls: 0, triangles: 0, tier: "2d", frames: 0, firstFrameMs: null }) };
  for (const method of ["setSnapshot", "applyDelta", "setTimeline", "setTime", "setStop", "setRoster", "setStale",
                        "setOcclusion", "attach", "detach", "dispose"]) scene[method] = note(method);
  return scene;
}
"""
# The page of the stream and session tests: nothing but the module the test imports, under the api's CSP.
BARE = "<!doctype html><meta charset=\"utf-8\"><title>studio</title><div id=\"stage\" data-stage=\"1\"></div>"
OPEN = """
async (options) => {
  const { openStream } = await import("/static/stream.js");
  window.__states = [];
  window.__timers = [];
  const setTimer = window.setTimeout;                    // the fake clock's; every delay the module asks for is noted
  window.setTimeout = (run, ms, ...rest) => { window.__timers.push(ms); return setTimer(run, ms, ...rest); };
  window.__events = [];
  window.__view = openStream({ ...options,
    onEvent: (kind, data, id) => { window.__events.push([kind, data, id]); },
    onState: (state, reason) => { window.__states.push([state, reason]); } });
}
"""
OPEN_LIVE = """
async (scope) => {
  const { openStudio } = await import("/static/studio/ui/live.js");
  window.__states = [];
  window.__timers = [];
  const setTimer = window.setTimeout;                    // the fake clock's; every delay the module asks for is noted
  window.setTimeout = (run, ms, ...rest) => { window.__timers.push(ms); return setTimer(run, ms, ...rest); };
  window.__events = [];
  try {
    window.__view = await openStudio(scope, {
      onEvent: (kind, data, id) => { window.__events.push([kind, data, id]); },
      onState: (state, reason) => { window.__states.push([state, reason]); } });
    return ["opened", window.__view.snapshot.cursor];
  } catch (e) { return [e.name, e.status, e.code]; }
}
"""
# The session on the bare page: opened on a scope, its changes recorded, its stage mounted on #stage.
SESSION = """
async ([scope, stop]) => {
  const { studioSession } = await import("/static/studio/ui/session.js");
  const session = window.__session = studioSession();
  window.__changes = [];
  session.on((change) => { window.__changes.push(change.kind); });
  await session.open(scope);
  window.__release = session.mountStage(document.getElementById("stage"), { stop });
  return session.snapshot.cursor;
}
"""
# Home as S1's later stage will hold the session (section 30.3's 6.5): one session, opened on every mount, the stage
# mounted at the route's stop; the cleanup is the release.
STUB_HOME = """\
import { h } from "./common.js";
import { studioSession } from "../studio/ui/session.js";
let n = 0;
export async function mount(el, { params, signal }) {
  const session = studioSession();
  (window.__sessions ??= []).push(session);
  await session.open({ run_id: null, project: null }, { signal });
  const stage = h("div", "lab-stage");
  stage.dataset.stage = String(++n);
  stage.dataset.view = "home";
  el.append(stage);
  const stop = params.level ? { kind: "floor", id: params.level } : params.agent ? { kind: "agent", id: params.agent }
    : { kind: "building" };
  return session.mountStage(stage, { stop });
}
"""


# --- fixtures from M7-8's goldens ---------------------------------------------------------------------------------------


@cache
def _points() -> tuple[StudioSnapshot, ...]:
    return tuple(StudioSnapshot.model_validate(c["snapshot"]) for c in json.loads(GOLDEN.read_text("utf-8"))["checkpoints"])


def snapshot(i: int, cursor: str) -> dict[str, Any]:
    """Checkpoint `i` of the T2 scenario as the api serves it, with its cursor."""
    return _points()[i].model_copy(update={"cursor": cursor}).model_dump(mode="json")


def deltas(i: int, first: int) -> list[dict[str, Any]]:
    """The deltas from checkpoint `i` to `i + 1`, numbered from `<EPOCH>.<first>` as the service numbers them."""
    out = projector.diff(_points()[i], _points()[i + 1])
    return [d.model_copy(update={"cursor": f"{EPOCH}.{first + n}"}).model_dump(mode="json") for n, d in enumerate(out)]


def ms(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp() * 1000


def banner(cursor: str, at: str) -> dict[str, Any]:
    """A delta that changes nothing but the instant (the banners stay none)."""
    return {"cursor": cursor, "at": at, "kind": "banner", "presence": None, "station": None, "transient": None, "run": None,
            "run_id": None, "banners": []}


def frame(kind: str, data: dict[str, Any], cursor: str | None) -> str:
    """Section 9.3's frame: `id: <cursor>`, `event: <kind>`, one line of compact JSON."""
    head = "" if cursor is None else f"id: {cursor}\n"
    return f"{head}event: {kind}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def home(title: str) -> dict[str, Any]:
    return {"at": "2026-11-18T09:00:00Z", "active": [], "recent": [], "waiting": [], "health": [],
            "spend": {"today_usd": 0.0, "cap_usd": None, "warn": False}, "title": title}


# --- the fake studio api --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Seen:
    path: str
    query: dict[str, str]
    headers: dict[str, str]                                    # names in lower case


Refusal = tuple[int, str, str]


class Api:
    """S2's routes and the home routes, scripted: a stream plan is a body (fulfilled whole), a refusal, or None (held)."""

    def __init__(self, first: dict[str, Any]) -> None:
        self.snapshot = first                                  # GET /api/studio without after
        self.get_refusal: Refusal | None = None
        self.home = home("first")
        self.streams: deque[str | Refusal | None] = deque()
        self.home_streams: deque[str | Refusal | None] = deque()
        self.polls: deque[dict[str, Any] | Refusal] = deque()
        self.held: list[Route] = []
        self.seen: list[Seen] = []

    def __call__(self, route: Route) -> None:
        url = urlsplit(route.request.url)
        query = dict(parse_qsl(url.query, keep_blank_values=True))
        self.seen.append(Seen(url.path, query, {k.lower(): v for k, v in route.request.headers.items()}))
        if url.path in (STREAM, HOME_STREAM):
            plans = self.streams if url.path == STREAM else self.home_streams
            plan = plans.popleft() if plans else None
            if plan is None:
                self.held.append(route)
            elif isinstance(plan, tuple):
                _refuse(route, plan)
            else:
                route.fulfill(status=200, headers={"Content-Type": "text/event-stream; charset=utf-8",
                                                   "Cache-Control": "no-store"}, body=plan)
        elif url.path == HOME:
            _json(route, self.home)
        elif "poll" in query:
            answer = self.polls.popleft() if self.polls else {"cursor": query.get("after", ""), "snapshot": None, "deltas": []}
            _refuse(route, answer) if isinstance(answer, tuple) else _json(route, answer)
        elif self.get_refusal is not None:
            _refuse(route, self.get_refusal)
        else:
            _json(route, self.snapshot)

    def take(self, view: View, path: str) -> Route:
        """The held request to `path`, once it has come, to be answered now."""
        view.until(lambda: any(urlsplit(r.request.url).path == path for r in self.held), f"a held request to {path}")
        route = next(r for r in self.held if urlsplit(r.request.url).path == path)
        self.held.remove(route)
        return route


def _json(route: Route, body: Any) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def _refuse(route: Route, refusal: Refusal) -> None:
    status, code, message = refusal
    route.fulfill(status=status, content_type="application/json", body=json.dumps({"error": {"code": code, "message": message}}))


def _api_route(url: str) -> bool:
    path = urlsplit(url).path
    return path.startswith(POLL) or path in (HOME, HOME_STREAM)


class View:
    """A page under the paused fake clock, what it recorded, and the api it talked to."""

    def __init__(self, page: Page, api: Api, problems: list[str]) -> None:
        self.page, self.api, self.problems = page, api, problems

    def tick(self, ms_: int) -> None:
        self.page.clock.run_for(ms_)

    def get(self, expression: str) -> Any:
        return self.page.evaluate(f"() => {expression}")

    @property
    def states(self) -> list[list[Any]]:
        return self.get("window.__states")

    @property
    def events(self) -> list[list[Any]]:
        return self.get("window.__events")

    @property
    def expired(self) -> list[list[str]]:
        return self.get("window.__expired ?? []")

    def calls(self, method: str) -> list[list[Any]]:
        """The fake scene's calls of `method`, each without the method's name."""
        return [call[1:] for call in self.get("window.__scene?.calls ?? []") if call[0] == method]

    def until(self, check: Callable[[], bool], what: str) -> None:
        """Wait, in real time, for the network to catch up with the page; the page's clock stands still meanwhile."""
        end = time.monotonic() + 10
        while not check():
            if time.monotonic() > end:
                raise AssertionError(f"not reached: {what}; requests {[(one.path, one.query) for one in self.api.seen]}")
            self.page.wait_for_timeout(20)

    def requests(self, count: int) -> list[Seen]:
        """Exactly `count` api requests have arrived."""
        self.until(lambda: len(self.api.seen) >= count, f"{count} api requests")
        assert len(self.api.seen) == count, [(one.path, one.query) for one in self.api.seen]
        return self.api.seen

    def asleep(self, count: int, ms_: int) -> None:
        """The view is in its `count`-th wait, of `ms_`: only then does moving the clock move that wait. The 30 s and 15 s
        watchdogs are not waits (tests/ui/test_stream.py's rule)."""
        def waits() -> list[int]:
            return [one for one in self.get("window.__timers ?? []") if one not in (30_000, 15_000)]
        self.until(lambda: len(waits()) >= count, f"wait {count} of {ms_} ms; waits {waits()}")
        assert (len(waits()), waits()[-1]) == (count, ms_), waits()

    def quiet(self, count: int) -> None:
        """No request beyond `count` arrives while the clock stands still (a quarter of a second of real time)."""
        self.page.wait_for_timeout(250)
        self.page.evaluate("() => 0")
        assert len(self.api.seen) == count, [(one.path, one.query) for one in self.api.seen]


def _watch(page: Page, problems: list[str]) -> None:
    page.on("pageerror", lambda error: problems.append(f"page error: {error}"))
    page.on("console", lambda m: problems.append(f"console: {m.text}") if "Content Security Policy" in m.text else None)


@pytest.fixture
def bare(chromium: Browser, console: Console) -> Iterator[Callable[..., View]]:
    """`bare(api, ios=False, scene=True)`: the bare page on the console's origin; the end of the test checks each request."""
    contexts, views = [], []

    def make(api: Api, *, ios: bool = False, scene: bool = True) -> View:
        problems: list[str] = []
        context = chromium.new_context()
        contexts.append(context)
        origin = console.local + "/"

        def route(route: Route) -> None:
            url = route.request.url
            if not url.startswith(origin):                     # nothing leaves the console's origin
                problems.append(f"a request left the console: {url}")
                route.abort()
            elif url == origin:
                route.fulfill(status=200, body=BARE, headers={"Content-Type": "text/html; charset=utf-8",
                                                              "Content-Security-Policy": server.CSP})
            elif url == origin + "static/auth.js":
                route.fulfill(status=200, content_type="text/javascript; charset=utf-8", body=AUTH_STUB)
            elif url == origin + "static/studio/scene/scene.js":
                route.fulfill(status=200 if scene else 404, content_type="text/javascript; charset=utf-8",
                              body=FAKE_SCENE if scene else "")
            elif _api_route(url):
                api(route)
            else:
                route.continue_()                              # the console's own static files

        context.route("**/*", route)
        page = context.new_page()
        _watch(page, problems)
        if ios:                                                # the test's own stub of the SDK (O-5)
            page.add_init_script("window.Telegram = { WebApp: { platform: 'ios' } };")
        page.clock.install(time=T0)
        page.goto(origin)
        page.clock.pause_at(T0 + 1)
        view = View(page, api, problems)
        views.append(view)
        return view

    try:
        yield make
        for view in views:
            assert view.problems == []
            seen = view.api.seen
            assert [one for one in seen if one.headers.get("authorization") != f"Bearer {TOKEN}"] == []     # R6-2
            assert [one for one in seen if one.path in (POLL, HOME) and "poll" in one.query
                    and one.query["poll"] not in REASONS] == []                                            # FC-6
            assert [one for one in seen if one.path in (STREAM, HOME_STREAM) and one.headers.get("accept")
                    != "text/event-stream"] == []
    finally:
        for context in contexts:
            context.close()


def _open(view: View, *, last_id: str | None, url: str = f"{STREAM}?run={RUN}", poll_url: str | None = f"{POLL}?run={RUN}",
          studio: bool = True) -> None:
    view.page.evaluate(OPEN, {"url": url, "pollUrl": poll_url, "lastId": last_id, "studio": studio})


# --- the module's text ---------------------------------------------------------------------------------------------------


def test_the_session_reads_no_wall_clock_and_loads_the_scene_by_its_literal():
    """Section 30.4's live clock reads `performance.now()`, never the wall clock; section 30.3's 6.5: the scene is
    `../scene/scene.js`, by a dynamic import. No module of the client names `WebAssembly` (section 30.2)."""
    ui = server.STATIC_DIR / "studio" / "ui"
    session = (ui / "session.js").read_text("utf-8")
    assert "Date.now" not in session and "new Date" not in session and "performance.now()" in session
    assert session.count('import("../scene/scene.js")') == 1 and session.count("import(") == 1
    for name in ("delta.js", "live.js", "session.js"):
        assert "WebAssembly" not in (ui / name).read_text("utf-8"), name


# --- stream.js's studio mode ---------------------------------------------------------------------------------------------


def test_resume_sends_the_opaque_cursor_back_verbatim_as_last_event_id(bare):
    """6.2: a studio id is an opaque cursor; the last one given is sent back as it came, whatever its epoch. The frames
    reach onEvent by their `event:`, with the cursor as the id."""
    first = deltas(0, 11)
    api = Api(snapshot(0, f"{EPOCH}.10"))
    fresh = snapshot(1, "ffff0000.3")                          # another epoch: a snapshot first (section 9.3)
    api.streams.append(RETRY + "".join(frame(d["kind"], d, d["cursor"]) for d in first) + ": hb\n\n")
    api.streams.append(RETRY + frame("snapshot", fresh, "ffff0000.3"))
    view = bare(api)
    _open(view, last_id=f"{EPOCH}.10")
    view.until(lambda: len(view.events) == len(first), "the first stream's frames")
    assert view.events == [[d["kind"], d, d["cursor"]] for d in first]
    view.until(lambda: view.states == [["live", None], ["reconnecting", None]], "the clean end")
    view.asleep(1, 1000)                                       # it ended at once: the view waits as after a failure
    view.tick(1000)
    view.until(lambda: len(view.events) == len(first) + 1, "the second stream's snapshot")
    assert view.events[-1] == ["snapshot", fresh, "ffff0000.3"]
    view.asleep(2, 2000)
    view.tick(2000)
    seen = view.requests(3)
    assert [(one.path, one.query, one.headers.get("last-event-id")) for one in seen] == [
        (STREAM, {"run": RUN}, f"{EPOCH}.10"), (STREAM, {"run": RUN}, first[-1]["cursor"]),
        (STREAM, {"run": RUN}, "ffff0000.3")]


@pytest.mark.parametrize("bad", ["12", "0A1B2C3D.5", "0a1b2c3d.", "0a1b2c3d.5x", "../0a1b2c3d.5", None])
def test_a_malformed_id_fails_the_stream_and_is_never_sent_back(bare, bad):
    """6.2: any other id fails the stream (section 5.4's failure: the body is dropped and the view waits, then resumes);
    the bad id, and every frame after it, never reach onEvent, and the next request resumes from the last good cursor.
    A frame with no id fails it too: every studio frame has one (section 9.3). A lastId that is no cursor is refused
    before anything is sent (tests/api/test_static.py runs that guard in node)."""
    good = deltas(0, 11)[:2]
    api = Api(snapshot(0, f"{EPOCH}.10"))
    after = deltas(0, 50)[0]
    api.streams.append(RETRY + frame(good[0]["kind"], good[0], good[0]["cursor"]) + frame(good[1]["kind"], good[1], bad)
                       + frame(after["kind"], after, after["cursor"]))
    view = bare(api)
    _open(view, last_id=f"{EPOCH}.10")
    view.until(lambda: view.states == [["live", None], ["reconnecting", None]], "the failure")
    assert view.events == [[good[0]["kind"], good[0], good[0]["cursor"]]]
    view.asleep(1, 1000)
    view.tick(1000)
    seen = view.requests(2)
    assert [one.headers.get("last-event-id") for one in seen] == [f"{EPOCH}.10", good[0]["cursor"]]
    refused = view.page.evaluate("""async () => {
      const { openStream } = await import("/static/stream.js");
      try { openStream({ url: "/api/studio/stream", pollUrl: "/api/studio", lastId: "12", onEvent() {}, onState() {},
                         studio: true }); return "opened"; } catch (e) { return e.name; }
    }""")
    assert refused == "TypeError"
    view.quiet(2)


def test_three_failures_poll_with_poll_failures_and_a_studio_poll_gives_its_snapshot_then_its_deltas(bare):
    """6.2 and section 5.4's Fallback: 3 failed stream requests in a row, then one GET of pollUrl per poll, with
    `after=<cursor>` and `poll=failures`, no `limit`. A StudioPoll gives onEvent("snapshot", poll.snapshot, poll.cursor)
    when set, then each delta by its kind with its cursor; the next poll is after poll.cursor. A poll whose cursor is no
    cursor, or one of whose deltas' cursor is none (its last, after good ones), is a failed poll: nothing of it is given,
    and the next poll resumes from the last good cursor."""
    api = Api(snapshot(0, f"{EPOCH}.10"))
    api.streams.extend([(503, "unavailable", "The database is not reachable.")] * 3)
    reset = snapshot(1, "ffff0000.7")
    after_reset = deltas(1, 8)
    for d in after_reset:
        d["cursor"] = "ffff0000." + d["cursor"].split(".")[1]
    api.polls.append({"cursor": "ffff0000.20", "snapshot": reset, "deltas": after_reset})
    api.polls.append({"cursor": "not-a-cursor", "snapshot": None, "deltas": deltas(2, 30)})
    spoilt = deltas(2, 30)
    spoilt[-1]["cursor"] = "ffff0000."
    api.polls.append({"cursor": "ffff0000.30", "snapshot": None, "deltas": spoilt})
    later = deltas(2, 21)
    api.polls.append({"cursor": "ffff0000.40", "snapshot": None, "deltas": later})
    view = bare(api)
    _open(view, last_id=f"{EPOCH}.10")
    view.until(lambda: view.states == [["reconnecting", None]], "the first failure")
    view.asleep(1, 1000)
    view.tick(1000)
    view.requests(2)
    view.asleep(2, 2000)
    view.tick(2000)                                            # the third failure: polling at once, with no wait
    view.until(lambda: len(view.events) == 1 + len(after_reset), "the first poll's events")
    assert view.states == [["reconnecting", None], ["polling", "failures"]]
    assert view.events == [["snapshot", reset, "ffff0000.20"], *([d["kind"], d, d["cursor"]] for d in after_reset)]
    view.asleep(3, 2000)
    view.tick(2000)
    view.requests(5)
    view.asleep(4, 2000)                                       # the failed poll: nothing given, the same wait
    assert len(view.events) == 1 + len(after_reset) and view.states == [["reconnecting", None], ["polling", "failures"]]
    view.tick(2000)
    view.requests(6)
    view.asleep(5, 2000)                                       # the poll with a spoilt delta: nothing of it either
    assert len(view.events) == 1 + len(after_reset) and view.states == [["reconnecting", None], ["polling", "failures"]]
    view.tick(2000)
    view.until(lambda: len(view.events) == 1 + len(after_reset) + len(later), "the fourth poll's deltas")
    assert view.events[1 + len(after_reset):] == [[d["kind"], d, d["cursor"]] for d in later]
    seen = view.requests(7)
    assert [one.path for one in seen] == [STREAM] * 3 + [POLL] * 4
    assert [one.query for one in seen[3:]] == [{"run": RUN, "after": after, "poll": "failures"}
                                               for after in (f"{EPOCH}.10", "ffff0000.20", "ffff0000.20", "ffff0000.20")]


def test_ios_polls_from_the_start_with_poll_ios_and_live_js_resumes_after_the_snapshots_cursor(bare):
    """Section 5.4's Start: with the SDK's platform "ios" the view never opens the stream. live.js reads
    `GET /api/studio?run=` first (a plain read, no `poll`), then polls `GET /api/studio?run=&after=<its cursor>&poll=ios`
    every 2 s, one request at a time. A first poll with no cursor yet has no `after` (R3-4); the route then answers the
    scope's snapshot (section 9.3), which reaches onEvent as a snapshot."""
    api = Api(snapshot(0, f"{EPOCH}.10"))
    step = deltas(0, 11)
    api.polls.extend([{"cursor": step[-1]["cursor"], "snapshot": None, "deltas": step}])
    view = bare(api, ios=True)
    assert view.page.evaluate(OPEN_LIVE, {"run_id": RUN, "project": None}) == ["opened", f"{EPOCH}.10"]
    view.until(lambda: len(view.events) == len(step), "the polled deltas")
    assert view.events == [[d["kind"], d, d["cursor"]] for d in step]
    view.asleep(1, 2000)
    view.tick(2000)
    seen = view.requests(3)
    assert [(one.path, one.query) for one in seen] == [
        (POLL, {"run": RUN}), (POLL, {"run": RUN, "after": f"{EPOCH}.10", "poll": "ios"}),
        (POLL, {"run": RUN, "after": step[-1]["cursor"], "poll": "ios"})]
    assert view.states == [["polling", "ios"]]

    other = bare(Api(snapshot(1, f"{EPOCH}.20")), ios=True)    # no cursor yet: the first poll has no `after`
    other.api.polls.append(snapshot(1, f"{EPOCH}.20"))
    _open(other, last_id=None, url=f"{STREAM}?project=demo", poll_url=f"{POLL}?project=demo")
    other.until(lambda: len(other.events) == 1, "the snapshot")
    assert other.events == [["snapshot", snapshot(1, f"{EPOCH}.20"), f"{EPOCH}.20"]]
    other.asleep(1, 2000)
    other.tick(2000)
    assert [one.query for one in other.requests(2)] == [{"project": "demo", "poll": "ios"},
                                                        {"project": "demo", "after": f"{EPOCH}.20", "poll": "ios"}]


@pytest.mark.parametrize("where", ["stream", "poll", "get"])
def test_a_401_gives_state_expired_then_exactly_one_expired_with_its_message(bare, where):
    """Section 5.4's 401, kept by the studio mode, and R7-3: on the stream, on the poll and on live.js's first read the
    view ends with one call of expired(<the 401's message>), after the state `expired` where a stream was open, and sends
    nothing more."""
    refusal = (401, "expired", MESSAGE)
    api = Api(snapshot(0, f"{EPOCH}.10"))
    if where == "stream":
        api.streams.append(refusal)
    elif where == "poll":
        api.polls.append(refusal)
    else:
        api.get_refusal = refusal
    view = bare(api, ios=where == "poll")
    opened = view.page.evaluate(OPEN_LIVE, {"run_id": RUN, "project": None})
    view.until(lambda: len(view.expired) == 1, "one call of expired()")
    if where == "get":
        assert opened == ["ApiError", 401, "expired"]          # api.js called expired() once and threw: no stream
        assert view.states == [] and view.expired == [[MESSAGE, ""]]
    else:
        before = [["polling", "ios"]] if where == "poll" else []
        assert opened == ["opened", f"{EPOCH}.10"]
        assert view.states == [*before, ["expired", None]]
        assert view.expired == [[MESSAGE, ",".join([*(state for state, _ in before), "expired"])]]   # the state came first
    count = len(view.requests(2 if where != "get" else 1))
    view.tick(120_000)
    view.quiet(count)
    assert len(view.expired) == 1


def test_studio_false_is_section_5_4_and_studio_true_needs_its_own_poll_route(bare):
    """6.2: `studio: false` is section 5.4 in behaviour, so a numeric id stays a seq and the poll pages with `limit`;
    the studio mode never polls /api/home in place of its route."""
    api = Api(snapshot(0, f"{EPOCH}.10"))
    api.streams.append(RETRY + "id: 7\nevent: step.started\ndata: {\"seq\":7}\n\n")
    view = bare(api)
    _open(view, last_id=None, url="/api/studio/stream", poll_url="/api/studio", studio=False)
    view.until(lambda: view.events == [["step.started", {"seq": 7}, 7]], "a seq id")
    view.asleep(1, 1000)
    view.tick(1000)
    assert view.requests(2)[1].headers.get("last-event-id") == "7"


# --- the session ---------------------------------------------------------------------------------------------------------


def test_the_session_survives_a_route_change_between_studio_routes_and_disposes_120_s_after_the_last_release(
        shell: Shell, console: Console, views: dict[str, str], local_init_data: str):
    """6.2 and 6.5 with the real router: #/ and #/studio/floor/bench are one module, so the remount keeps the session, its
    stream and the one scene: createScene once, mountStage twice (attach, then setStop at each stop), nothing read again.
    The last release starts 120 s (AGENT_STUDIO.md:411); a mount within them cancels the timer; when they pass, the
    stream and the home stream close, the scene is disposed, and the next studioSession() is a new one."""
    views["home"] = STUB_HOME
    page = shell.page
    api = Api(snapshot(0, f"{EPOCH}.10"))
    page.route(lambda url: url.startswith(console.local) and _api_route(url), api)
    page.route(f"{console.local}/static/studio/scene/scene.js", lambda route: route.fulfill(
        status=200, content_type="text/javascript; charset=utf-8", body=FAKE_SCENE))
    view = View(page, api, shell.errors)
    page.clock.install(time=T0)
    page.goto(f"{console.local}/#tgWebAppData={quote(local_init_data, safe='')}&tgWebAppVersion=7.0")
    view.until(lambda: view.calls("setStop") == [["building", None]], "the building stop")
    page.clock.pause_at(view.get("Date.now()") / 1000 + 1)     # seconds, as install's
    assert view.get("window.__scene.created") == 1
    view.until(lambda: len(api.seen) == 4, "the studio's and Home's first read and stream")
    assert sorted(one.path for one in api.seen) == sorted([POLL, STREAM, HOME, HOME_STREAM])

    def go(route: str) -> None:
        page.evaluate("(route) => { location.hash = '#' + route; }", route)

    go("/studio/floor/bench")
    view.until(lambda: view.calls("setStop")[-1:] == [["floor", "bench"]], "the floor stop")
    assert view.get("window.__sessions.length === 2 && window.__sessions[0] === window.__sessions[1]")
    assert view.get("window.__scene.created") == 1 and view.calls("dispose") == []
    assert view.calls("attach") == [["#2"]] and view.calls("detach") == [[]]
    assert [one.path for one in api.seen].count(POLL) == 1     # the same scope: nothing read again
    go("/runs")
    view.until(lambda: len(view.calls("detach")) == 2, "the release")
    view.tick(60_000)
    go("/studio/agent/analyst")                                # within the 120 s: the timer is cancelled
    view.until(lambda: view.calls("setStop")[-1:] == [["agent", "analyst"]], "the agent stop")
    view.tick(120_000)
    assert view.calls("dispose") == [] and view.get("window.__scene.created") == 1
    go("/runs")
    view.until(lambda: len(view.calls("detach")) == 3, "the last release")
    view.tick(119_999)
    assert view.calls("dispose") == []
    view.tick(1)
    assert view.calls("dispose") == [[]]
    count = len(api.seen)
    view.tick(STALL * 3)
    view.quiet(count)                                          # both streams are closed: nothing is asked again
    assert view.get("window.__sessions[0]") is not None
    assert page.evaluate("""async () => {
      const { studioSession } = await import("/static/studio/ui/session.js");
      return studioSession() !== window.__sessions[0];
    }""")
    assert shell.errors == [] and shell.csp == []
    shell.offline()


def test_the_live_clock_follows_the_database_clock_never_goes_back_and_freezes_while_stale(bare):
    """Section 30.4: the scene keeps the live clock (setTime(null)); this session never passes setTime a number and has
    no per-frame loop, so nothing here reads a wall clock. Its own now() (Home's DOM) is a_last + (performance.now() -
    p_last), re-anchored at each frame to the later of itself and the frame's `at`. CONSOLE_DESIGN.md section 4.8:
    `reconnecting` (or `offline`) is stale: setStale(true). A new scope closes the old stream and resets the scene, in
    the order setSnapshot, setStale, setTime(null)."""
    first = snapshot(0, f"{EPOCH}.10")
    a0 = ms(first["at"])
    at = datetime.fromisoformat(first["at"])

    def iso(offset_ms: int) -> str:
        return (at + timedelta(milliseconds=offset_ms)).isoformat().replace("+00:00", "Z")

    api = Api(first)
    view = bare(api)
    assert view.page.evaluate(SESSION, [{"run_id": RUN, "project": None}, {"kind": "building"}]) == f"{EPOCH}.10"
    view.until(lambda: view.calls("setTime") != [], "the first setTime")
    assert view.calls("setSnapshot") == [[f"{EPOCH}.10"]] and view.calls("setStale") == [[False]]
    assert view.calls("setTime") == [[None]]                   # live: the scene's own clock
    names = [call[0] for call in view.get("window.__scene.calls")]
    assert names[names.index("setSnapshot"):][:3] == ["setSnapshot", "setStale", "setTime"]
    view.tick(500)
    assert view.calls("setTime") == [[None]]                   # no per-frame loop
    held = api.take(view, STREAM)                              # the studio stream, answered now
    held.fulfill(status=200, headers={"Content-Type": "text/event-stream; charset=utf-8"},
                 body=RETRY + frame("banner", banner(f"{EPOCH}.11", iso(200)), f"{EPOCH}.11")
                 + frame("banner", banner(f"{EPOCH}.12", iso(5000)), f"{EPOCH}.12"))
    view.until(lambda: len(view.calls("applyDelta")) == 2, "two deltas")
    view.until(lambda: view.calls("setStale")[-1:] == [[True]], "the clean end: reconnecting")
    assert view.calls("setTime") == [[None]]                   # a delta is not a time: the scene anchors itself
    assert view.get("window.__session.now()") == a0 + 5000     # Home's clock: never back, a later `at` moves it on
    view.tick(999)
    assert view.calls("setTime") == [[None]]
    view.tick(1)                                               # the reconnect (the clean end came at once)
    second = api.take(view, STREAM)
    assert second.request.headers.get("last-event-id") == f"{EPOCH}.12"
    second.fulfill(status=200, headers={"Content-Type": "text/event-stream; charset=utf-8"},
                   body=RETRY + frame("banner", banner(f"{EPOCH}.13", iso(5500)), f"{EPOCH}.13"))
    view.until(lambda: len(view.calls("applyDelta")) == 3, "the third delta")
    stale = [flag for (flag,) in view.calls("setStale")]
    assert stale[:3] == [False, True, False]                   # live again, then the second clean end
    assert view.calls("setTime") == [[None]]
    assert view.get("window.__session.snapshot.cursor") == f"{EPOCH}.13"
    assert view.get("window.__session.now()") == a0 + 6000

    api.snapshot = snapshot(1, f"{EPOCH}.40")                  # a new scope: the old stream closes, the scene resets
    start = len(api.seen)
    view.page.evaluate("() => window.__session.open({ run_id: null, project: 'demo' })")
    view.until(lambda: view.calls("setSnapshot")[-1:] == [[f"{EPOCH}.40"]], "the reset")
    api.take(view, STREAM)                                     # the new scope's stream; the old one is closed
    view.tick(STALL + 1000)                                    # the old stream would have come back within this
    api.take(view, STREAM)
    later = [(one.path, one.query) for one in api.seen[start:] if one.path in (POLL, STREAM)]   # Home's stream goes on
    assert later == [(POLL, {"project": "demo"}), (STREAM, {"project": "demo"}), (STREAM, {"project": "demo"})]
    view.page.evaluate("() => window.__release()")


def test_without_the_scene_the_state_is_named_and_the_session_keeps_the_snapshot_activity_and_home(bare):
    """6.5: when `../scene/scene.js` cannot be imported, `sceneError` names it ("The studio scene is not available yet"),
    `scene` stays null, and the snapshot, the activity and Home go on. 6.2: `activity` is this session's transients,
    newest first, at most 50; `home` is GET /api/home, then each frame of /api/stream; on(fn) hears every change."""
    first = snapshot(0, f"{EPOCH}.10")
    at = datetime.fromisoformat(first["at"])
    template = next(t for p in _points() for t in p.transients)
    moves = []
    for i in range(55):
        moment = (at + timedelta(milliseconds=10 * i)).isoformat().replace("+00:00", "Z")
        transient = {**template.model_dump(mode="json"), "id": f"9{i:03d}:0", "at": moment, "duration_ms": 600_000}
        moves.append({**banner(f"{EPOCH}.{11 + i}", moment), "kind": "transient", "banners": None, "transient": transient})
    api = Api(first)
    api.streams.append(RETRY + "".join(frame("transient", d, d["cursor"]) for d in moves))
    second = home("second")
    api.home_streams.append(RETRY + frame("home", second, None))
    view = bare(api, scene=False)
    view.page.evaluate(SESSION, [{"run_id": RUN, "project": None}, {"kind": "floor", "id": "bench"}])
    view.until(lambda: view.get("window.__session.sceneError") is not None, "the named state")
    assert view.get("window.__session.sceneError") == {"code": "unavailable", "message": "The studio scene is not available yet"}
    assert view.get("window.__session.scene") is None
    view.until(lambda: view.get("window.__session.snapshot.cursor") == moves[-1]["cursor"], "every delta")
    activity = view.get("window.__session.activity.map((t) => t.id)")
    assert activity == [m["transient"]["id"] for m in reversed(moves)][:50]
    assert view.get("window.__session.snapshot.transients.length") == 55
    view.until(lambda: view.get("window.__session.home?.title") == "second", "the home stream's frame")
    changes = view.get("window.__changes")
    assert {"snapshot", "transient", "home", "state", "scene"} <= set(changes) and changes.count("transient") == 55
    assert view.get("window.__session.state") == {"state": "reconnecting", "reason": None}
    assert [one.path for one in api.seen].count(HOME) == 1 and view.calls("createScene") == []
    view.page.evaluate("() => window.__release()")
