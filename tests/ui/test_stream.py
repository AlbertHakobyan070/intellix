"""The live client `static/stream.js` in a real browser (docs/contracts/M7.md section 5.4; M7-3's acceptance, section 13;
O-5, R6-2, FC-6).

The module launches its own Chromium (headless) and its own fake server (`Fake`, a threaded `http.server` on 127.0.0.1),
and uses no fixture of M7-4's `tests/ui/conftest.py`. The fake serves a bare page with the api's own CSP
(`server.CSP`), the real `stream.js` from the package, and scripted answers for the three live routes: a stream is a
`Stream` plan the test feeds chunk by chunk (and cuts, ends or leaves silent), a poll is an `EventPage` or a `HomeView`.
`/static/auth.js` is a stub served through `page.route` (R6-2): `token()` gives a test token and `expired()` records its
calls. The browser's timers are Playwright's fake clock, paused, so the 30 s stall, the 1, 2, 4, 8 s backoff, the 2 s poll
and its 15 s timeout are stepped to the millisecond; the network is real, on the loopback only: every request to another
origin is aborted and the resolver knows no other host. At the end of every test each api request carried the stub's
token as Bearer and each polling request a `poll` of section 5.2, and the page reported no error and no CSP violation."""
from __future__ import annotations

import itertools
import json
import queue
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

pytest.importorskip("playwright")                              # section 14.1: CI installs only `dev` (R6-1)

from playwright.sync_api import Browser, Page, Route, sync_playwright  # noqa: E402
from playwright.sync_api import Error as PlaywrightError  # noqa: E402

from ds_agents.api import server  # noqa: E402

pytestmark = pytest.mark.ui

TOKEN = "ZQX-M7-TEST-TOKEN"                                    # a sentinel, never a real token
RUN = "run_" + "0" * 25 + "1"
STREAM, EVENTS = f"/api/runs/{RUN}/stream", f"/api/runs/{RUN}/events"
HOME_STREAM, HOME = "/api/stream", "/api/home"
RETRY, HB = b"retry: 2000\n\n", b": hb\n\n"
REASONS = ("ios", "quick_tunnel", "failures")                  # section 5.2's `poll` values
MESSAGE = "The session has ended. Open the console again."     # a 401's message, as the test's server words it
TUNNEL_HOST = "demo.trycloudflare.com"
T0 = 1_800_000_000_000                                         # the page's clock, ms
AUTH_STUB = f"""
export function token() {{ return "{TOKEN}"; }}
export function expired(message) {{
  (window.__expired ??= []).push([message, (window.__states ?? []).map((state) => state[0]).join(",")]);
}}
"""
OPEN = """
async (options) => {
  const { openStream } = await import("/static/stream.js");
  window.__states = [];
  window.__events = [];
  window.__timers = [];
  const setTimer = window.setTimeout;                    // the fake clock's; every delay the module asks for is noted
  window.setTimeout = (run, ms, ...rest) => { window.__timers.push(ms); return setTimer(run, ms, ...rest); };
  window.__view = openStream({
    ...options,
    onEvent: (kind, data, id) => { window.__events.push([kind, data, id]); },
    onState: (state, reason) => { window.__states.push([state, reason]); },
  });
  return Object.keys(window.__view);
}
"""
_CUT, _END = object(), object()
_AT = itertools.count()


def event(seq: int, kind: str = "step.started") -> dict[str, Any]:
    """One `EventView` as the api sends it (section 3.3); the summary holds a two-byte and a four-byte character."""
    return {"id": 1000 + seq, "seq": seq, "ts": "2026-11-17T10:02:31.402Z", "kind": kind, "step_id": "s1", "attempt": 1,
            "call_seq": None, "actor": "engine", "level": "info", "summary": f"étape {seq} \N{ROCKET}", "data": {"n": seq},
            "cost": None, "withheld": []}


def frame(seq: int, kind: str = "step.started") -> bytes:
    """Section 5.1's frame: `id`, `event`, one line of compact JSON."""
    data = json.dumps(event(seq, kind), separators=(",", ":"), ensure_ascii=False)
    return f"id: {seq}\nevent: {kind}\ndata: {data}\n\n".encode()


def home(title: str) -> dict[str, Any]:
    """Enough of a `HomeView` for a client that passes it on whole: `at` changes at every read."""
    return {"at": f"2026-11-17T10:{next(_AT) % 60:02d}:00Z", "waiting": [], "runs": [{"title": title}], "health": []}


@dataclass(frozen=True)
class Seen:
    """One api request as the fake server read it."""
    path: str
    query: dict[str, str]
    headers: dict[str, str]                                    # names in lower case
    host: str


class Stream:
    """The answer to one stream request, fed by the test: chunks, then a clean end, a cut, or silence."""

    def __init__(self, refuse: tuple[int, str, str] | None = None) -> None:
        self.refuse = refuse                                   # (status, code, message) in place of a body
        self._steps: queue.Queue[object] = queue.Queue()

    def send(self, data: bytes) -> Stream:
        self._steps.put(data)
        return self

    def end(self) -> Stream:
        """The body ends cleanly (the last chunk): section 5.1's recycle."""
        self._steps.put(_END)
        return self

    def cut(self) -> Stream:
        """The connection closes with the body unfinished; before any chunk, with no answer at all. The browser may drop
        the chunks it had not yet given the page, so a test cuts only after the view showed what was sent."""
        self._steps.put(_CUT)
        return self


class Fake:
    """The test's server: the page, the real `stream.js`, planned streams and the two polling routes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: list[Seen] = []
        self._streams: deque[Stream] = deque()
        self.events: list[dict[str, Any]] = []                 # the run's events, read by the polling route
        self.home: dict[str, Any] = home("first")
        self.fail: deque[tuple[int, str, str]] = deque()       # refusals for the next polls, one each
        self.hang = threading.Event()                          # set: a poll gets no answer until it is cleared
        self.closing = threading.Event()
        self.active = self.peak = 0                            # polls being answered now, and the most at once
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.fake = self                                # type: ignore[attr-defined]
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    def stream(self, refuse: tuple[int, str, str] | None = None) -> Stream:
        """Plan the answer to the next unplanned stream request. A stream request with no plan is a 503."""
        plan = Stream(refuse)
        with self._lock:
            self._streams.append(plan)
        return plan

    def planned(self) -> Stream | None:
        with self._lock:
            return self._streams.popleft() if self._streams else None

    def record(self, seen: Seen) -> None:
        with self._lock:
            self._seen.append(seen)

    def polling(self, delta: int) -> None:
        with self._lock:
            self.active += delta
            self.peak = max(self.peak, self.active)

    @property
    def api(self) -> list[Seen]:
        """Every `/api/` request so far, in arrival order."""
        with self._lock:
            return list(self._seen)

    def close(self) -> None:
        self.closing.set()
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(5)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        return                                                 # nothing on stderr

    @property
    def fake(self) -> Fake:
        return self.server.fake                                # type: ignore[attr-defined]

    def do_GET(self) -> None:  # noqa: N802 - the base class's name
        url = urlsplit(self.path)
        if url.path == "/":
            return self._answer(200, b"<!doctype html><meta charset=\"utf-8\"><title>stream.js</title>", "text/html")
        if url.path == "/static/stream.js":                    # the real file, as `server._static` would serve it
            return self._answer(200, (server.STATIC_DIR / "stream.js").read_bytes(), "text/javascript")
        if not url.path.startswith("/api/"):                   # /static/auth.js too: only the route stub serves it
            return self._answer(404, b"", "text/plain")
        seen = Seen(url.path, dict(parse_qsl(url.query, keep_blank_values=True)),
                    {name.lower(): value for name, value in self.headers.items()}, self.headers.get("Host", ""))
        self.fake.record(seen)
        if url.path in (STREAM, HOME_STREAM):
            return self._stream()
        self.fake.polling(+1)
        try:
            return self._poll(seen)
        finally:
            self.fake.polling(-1)

    def _answer(self, status: int, body: bytes, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", server.CSP)  # M7-1's, byte-equal: the module runs under it
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")                # a new connection per request: the browser itself
        self.close_connection = True                           # sends a request again when a reused one drops
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, code: str, message: str) -> None:
        self._answer(status, json.dumps({"error": {"code": code, "message": message}}).encode(), "application/json")

    def _stream(self) -> None:
        plan = self.fake.planned()
        if plan is None:
            return self._error(503, "unavailable", "The database is not reachable.")
        if plan.refuse is not None:
            return self._error(*plan.refuse)
        started = False
        self.close_connection = True
        while True:
            try:
                step = plan._steps.get(timeout=0.05)
            except queue.Empty:
                if not self.fake.closing.is_set():
                    continue
                step = _CUT
            try:
                if step is _CUT:
                    return
                if not started:
                    started = True
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Security-Policy", server.CSP)
                    self.send_header("Transfer-Encoding", "chunked")
                    self.send_header("Connection", "close")
                    self.end_headers()
                if step is _END:
                    self.wfile.write(b"0\r\n\r\n")
                    return
                assert isinstance(step, bytes)
                self.wfile.write(f"{len(step):x}\r\n".encode() + step + b"\r\n")
                self.wfile.flush()
            except OSError:                                    # the browser aborted the request
                return

    def _poll(self, seen: Seen) -> None:
        if seen.query.get("poll") not in REASONS:              # section 5.2: any other value, or none here, is 400
            return self._error(400, "bad_request", "poll is not one of ios, quick_tunnel, failures.")
        if self.fake.fail:
            return self._error(*self.fake.fail.popleft())
        if self.fake.hang.is_set():
            while self.fake.hang.is_set() and not self.fake.closing.is_set():
                time.sleep(0.02)
            self.close_connection = True                       # no answer: the client's 15 s were over long ago
            return None
        if seen.path == HOME:
            return self._answer(200, json.dumps(self.fake.home).encode(), "application/json")
        if seen.path != EVENTS:
            return self._error(404, "not_found", "No such run.")
        after, limit = int(seen.query["after"]), int(seen.query["limit"])
        events = self.fake.events
        page = [one for one in events if one["seq"] > after][:limit]
        body = {"events": page, "last_seq": events[-1]["seq"] if events else 0}
        return self._answer(200, json.dumps(body, ensure_ascii=False).encode(), "application/json")


class View:
    """One page with `stream.js` loaded under the fake clock, and what its callbacks recorded."""

    def __init__(self, page: Page, fake: Fake, problems: list[str], csp: str | None) -> None:
        self.page, self.fake = page, fake
        self.problems = problems                               # page errors and CSP violations; the test's end wants none
        self.csp = csp                                         # the page's own Content-Security-Policy header

    def open(self, url: str = STREAM, poll_url: str | None = EVENTS, last_id: int | None = 0) -> None:
        assert self.page.evaluate(OPEN, {"url": url, "pollUrl": poll_url, "lastId": last_id}) == ["close"]

    def tick(self, ms: int) -> None:
        """Move the page's clock on, firing the timers that fall due."""
        self.page.clock.run_for(ms)

    @property
    def states(self) -> list[list[Any]]:
        return self.page.evaluate("() => window.__states")

    @property
    def events(self) -> list[list[Any]]:
        return self.page.evaluate("() => window.__events")

    @property
    def ids(self) -> list[Any]:
        return self.page.evaluate("() => window.__events.map((one) => one[2])")

    @property
    def expired(self) -> list[list[str]]:
        return self.page.evaluate("() => window.__expired ?? []")

    def asleep(self, count: int, ms: int) -> None:
        """The view is in its `count`-th wait, of `ms`: only then does moving the clock move that wait. The 30 s and 15 s
        watchdogs are not waits."""
        def waits() -> list[int]:
            return [one for one in self.page.evaluate("() => window.__timers") if one not in (30_000, 15_000)]
        self.until(lambda: len(waits()) >= count, f"wait {count} of {ms} ms; waits {waits()}")
        assert (len(waits()), waits()[-1]) == (count, ms), waits()

    def until(self, check: Callable[[], bool], what: str) -> None:
        """Wait, in real time, for the network to catch up with the page; the page's clock stands still meanwhile."""
        end = time.monotonic() + 10
        while not check():
            if time.monotonic() > end:
                raise AssertionError(f"not reached: {what}; states {self.states}, ids {self.ids[-5:]}, "
                                     f"requests {[(one.path, one.query) for one in self.fake.api]}")
            self.page.wait_for_timeout(20)

    def requests(self, count: int) -> list[Seen]:
        """Exactly `count` api requests have arrived; a later one fails the next call."""
        self.until(lambda: len(self.fake.api) >= count, f"{count} api requests")
        seen = self.fake.api
        assert len(seen) == count, [(one.path, one.query) for one in seen]
        return seen

    def state(self, *expected: list[Any]) -> None:
        self.until(lambda: self.states == list(expected), f"states {list(expected)}")

    def quiet(self, count: int) -> None:
        """No request beyond `count` arrives while the clock stands still (a quarter of a second of real time)."""
        self.page.wait_for_timeout(250)
        self.page.evaluate("() => 0")
        assert len(self.fake.api) == count, [(one.path, one.query) for one in self.fake.api]


@pytest.fixture(scope="module")
def chromium() -> Iterator[Browser]:
    """This module's own browser: headless, its resolver knowing only the loopback and the test's tunnel name."""
    rules = f"MAP {TUNNEL_HOST} 127.0.0.1, MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=[f"--host-resolver-rules={rules}"])
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def fake() -> Iterator[Fake]:
    server_ = Fake()
    try:
        yield server_
    finally:
        server_.close()


@pytest.fixture
def opener(chromium: Browser, fake: Fake) -> Iterator[Callable[..., View]]:
    """`opener(host=..., ios=...)` gives a `View` on the fake server's page; the end of the test checks every request."""
    contexts, problems, hosts = [], [], set()

    def make(*, host: str = "127.0.0.1", ios: bool = False) -> View:
        origin = f"{host}:{fake.port}"
        hosts.add(origin)
        context = chromium.new_context()
        contexts.append(context)

        def offline(route: Route) -> None:                     # nothing leaves the test's own server
            if urlsplit(route.request.url).netloc == origin:
                route.continue_()
            else:
                problems.append(f"a request left the test server: {route.request.url}")
                route.abort()

        context.route("**/*", offline)
        page = context.new_page()
        page.route("**/static/auth.js", lambda route: route.fulfill(
            status=200, content_type="text/javascript; charset=utf-8", body=AUTH_STUB))
        page.on("pageerror", lambda error: problems.append(f"page error: {error}"))
        page.on("console", lambda message: problems.append(f"console: {message.text}")
                if "Content Security Policy" in message.text else None)
        if ios:                                                # the test's own stub of the SDK (O-5)
            page.add_init_script("window.Telegram = { WebApp: { platform: 'ios' } };")
        page.clock.install(time=T0)
        answer = page.goto(f"http://{origin}/")
        page.clock.pause_at(T0 + 3_600_000)
        return View(page, fake, problems, answer.headers.get("content-security-policy") if answer else None)

    try:
        yield make
        seen = fake.api
        assert problems == []
        assert seen, "the test sent no api request"
        assert [one for one in seen if one.headers.get("authorization") != f"Bearer {TOKEN}"] == []     # R6-2
        assert {one.host for one in seen} <= hosts
        polls = [one for one in seen if one.path not in (STREAM, HOME_STREAM)]
        assert [one for one in polls if one.query.get("poll") not in REASONS] == []                     # FC-6
        assert [one for one in seen if one.path in (STREAM, HOME_STREAM) and (
            one.query or one.headers.get("accept") != "text/event-stream")] == []
        assert fake.peak <= 1                                  # one polling request at a time
    finally:
        fake.closing.set()
        for context in contexts:
            context.close()


@pytest.fixture
def view(opener: Callable[..., View]) -> View:
    return opener()


# --- the module's text ---------------------------------------------------------------------------------------------------


def test_the_module_imports_only_token_and_expired_and_holds_no_eval_no_handler_no_dom_and_no_visibilitychange():
    """R6-2 and section 2.3: one import, of `token` and `expired` from `./auth.js`; a plain ES module the CSP allows; text
    reaches the page only through the callbacks. The file is LF and ASCII."""
    raw = (server.STATIC_DIR / "stream.js").read_bytes()
    source = raw.decode("ascii")
    assert b"\r" not in raw
    imports = re.findall(r"^[ \t]*import\b.*$", source, flags=re.M)
    assert len(imports) == 1 and re.fullmatch(
        r'import \{ (expired, token|token, expired) \} from "\./auth\.js";', imports[0]), imports
    assert "import(" not in source and "require(" not in source
    for banned in ("eval(", "new Function(", "visibilitychange", "document.", "innerHTML", "EventSource", "localStorage",
                   "sessionStorage", "console."):
        assert banned not in source, banned
    assert re.search(r"^export function openStream\(\{ url, pollUrl, lastId, onEvent, onState \}\)", source, flags=re.M)
    assert len(re.findall(r"^export\b", source, flags=re.M)) == 1


def test_the_module_runs_under_the_apis_csp_and_a_callback_that_throws_does_not_stop_the_view(view: View, fake: Fake):
    """Section 2.3: the page carries M7-1's CSP byte-equal and the browser enforces it (an inline script is refused), and
    the module loads and streams under it. A callback that throws gets the next frame all the same, and its error
    is thrown again from a timer, outside the module."""
    assert view.csp == server.CSP
    inline = """() => {
      const script = document.createElement("script");
      script.textContent = "window.__inline = 1;";
      document.head.append(script);
      return window.__inline ?? null;
    }"""
    assert view.page.evaluate(inline) is None                  # an inline script does not run
    view.until(lambda: len(view.problems) == 1, "the refusal in the page's console")
    assert "script-src 'self'" in view.problems.pop()          # so a directive the module broke would be seen too
    stream = fake.stream().send(RETRY + frame(1))
    view.open()
    view.until(lambda: view.ids == [1], "one frame")
    assert view.problems == []                                 # the module itself broke no directive
    view.page.evaluate("""() => {
      const push = window.__events.push.bind(window.__events);
      window.__events.push = (one) => { push(one); if (one[2] === 2) throw new Error("ZQX the view failed"); };
    }""")
    stream.send(frame(2) + frame(3))
    view.until(lambda: view.ids == [1, 2, 3], "the frames after the one whose callback threw")
    with pytest.raises(PlaywrightError, match="ZQX the view failed"):
        view.tick(1)                                           # thrown again from a timer, which the fake clock runs here
    assert view.states == [["live", None]]
    stream.cut()
    view.state(["live", None], ["reconnecting", None])
    view.asleep(2, 1000)                                       # the first timer was the error's
    view.tick(1000)
    assert view.requests(2)[1].headers["last-event-id"] == "3"


# --- the stream ----------------------------------------------------------------------------------------------------------


def test_a_cut_connection_resumes_with_last_event_id_and_a_clean_end_reconnects_at_once(view: View, fake: Fake):
    """Section 5.4's Stream and Reconnect: frames are dispatched by `event:`, the last `id:` is kept and sent as
    `Last-Event-ID` after a cut; a body that ends cleanly (the recycle) reconnects at once and is not a failure."""
    first, second, third = fake.stream(), fake.stream(), fake.stream()
    whole = frame(2, "step.completed")
    split = whole.index("é".encode()) + 1                      # inside a two-byte character
    first.send(RETRY + frame(1)).send(HB).send(whole[:split])
    view.open(last_id=0)
    view.until(lambda: view.ids == [1], "the first frame")
    view.page.wait_for_timeout(300)                            # so the two halves of the character are two reads
    first.send(whole[split:] + frame(3)[:9])
    view.until(lambda: view.ids == [1, 2], "two frames")
    assert view.events == [["step.started", event(1), 1], ["step.completed", event(2, "step.completed"), 2]]
    view.state(["live", None])
    seen = view.requests(1)
    assert (seen[0].path, seen[0].headers["last-event-id"]) == (STREAM, "0")
    first.cut()                                                # mid-frame: the unfinished frame 3 is dropped
    view.state(["live", None], ["reconnecting", None])
    view.asleep(1, 1000)
    view.tick(999)
    view.quiet(1)
    view.tick(1)
    seen = view.requests(2)
    assert (seen[1].path, seen[1].headers["last-event-id"]) == (STREAM, "2")
    second.send(RETRY + frame(3))
    view.until(lambda: view.ids == [1, 2, 3], "three frames")
    view.tick(2000)                                            # a stream that held 2 s (the server's holds 30 min)
    second.end()                                               # the server's recycle: a clean end
    seen = view.requests(3)                                    # at once: the clock has not moved since
    assert (seen[2].path, seen[2].headers["last-event-id"]) == (STREAM, "3")
    third.send(RETRY + frame(4))
    view.until(lambda: view.ids == [1, 2, 3, 4], "four frames")
    view.state(["live", None], ["reconnecting", None], ["live", None])   # the clean end is no state of its own
    view.asleep(1, 1000)                                       # and no wait
    view.tick(15_000)
    view.quiet(3)


def test_a_clean_end_right_after_the_first_byte_waits_like_a_failure_and_never_polls(view: View, fake: Fake):
    """A server that keeps answering 200 and ending the body at once (not the recycle: that comes after 30 min) must not
    make the view ask without pause: the view waits 1, 2, 4, then 8 s. A clean end is no failure, so it never polls."""
    pair = [["live", None], ["reconnecting", None]]
    for _ in range(5):
        fake.stream().send(RETRY).end()
    fake.stream()                                              # the sixth is silent
    view.open()
    for count, wait in enumerate((1000, 2000, 4000, 8000, 8000), start=1):
        view.state(*pair * count)
        view.requests(count)
        view.asleep(count, wait)
        view.tick(wait - 1)
        view.quiet(count)
        view.tick(1)
    seen = view.requests(6)
    assert {one.path for one in seen} == {STREAM} and view.states == pair * 5


def test_a_reset_frame_moves_the_cursor_and_the_home_stream_sends_no_last_event_id(opener, fake: Fake):
    """Section 5.1's reset: `event: reset` with `last_seq` reaches the view and is the next `Last-Event-ID`. Section 5.3:
    the home stream's frames have no `id`, so its requests carry no `Last-Event-ID`."""
    view = opener()
    first = fake.stream().send(RETRY + b'event: reset\ndata: {"last_seq": 5}\n\n' + frame(6))
    second = fake.stream().send(RETRY + b'event: reset\ndata: {"last_seq": 2}\n\n')
    view.open(last_id=40)
    view.until(lambda: view.ids == [None, 6], "the reset and one frame")
    assert view.events[0] == ["reset", {"last_seq": 5}, None]
    first.cut()
    view.state(["live", None], ["reconnecting", None])
    view.asleep(1, 1000)
    view.tick(1000)
    view.until(lambda: view.ids == [None, 6, None], "the second reset")
    assert view.events[2] == ["reset", {"last_seq": 2}, None]
    second.cut()
    view.state(["live", None], ["reconnecting", None], ["live", None], ["reconnecting", None])
    view.asleep(2, 2000)
    view.tick(2000)
    seen = view.requests(3)
    assert [one.headers["last-event-id"] for one in seen] == ["40", "6", "2"]

    other = opener()                                           # a second page; the first one's clock stands still
    first = home("first")
    data = json.dumps(first, separators=(",", ":")).encode()
    stream = fake.stream().send(RETRY + b"event: home\ndata: " + data + b"\n\n")
    other.open(url=HOME_STREAM, poll_url=None, last_id=None)
    other.until(lambda: other.events == [["home", first, None]], "one home frame")
    stream.cut()
    other.state(["live", None], ["reconnecting", None])
    other.asleep(1, 1000)
    other.tick(1000)
    seen = other.requests(5)
    assert [one.path for one in seen[3:]] == [HOME_STREAM, HOME_STREAM]
    assert ["last-event-id" in one.headers for one in seen[3:]] == [False, False]


def test_30_s_with_no_byte_aborts_the_fetch_and_counts_a_failed_reconnect(view: View, fake: Fake):
    """Section 5.4's Stall (ADR-0005:21-24): any byte restarts the 30 s; when they pass the fetch is aborted and the view
    reconnects after 1 s with its `Last-Event-ID`. A stall with no byte at all counts too: with the failure before it and
    the one after it, it makes the three that start polling."""
    fake.events = [event(seq) for seq in range(1, 9)]
    first = fake.stream().send(RETRY + frame(7))
    view.open()
    view.until(lambda: view.ids == [7], "one frame")
    view.tick(20_000)
    first.send(frame(8))                                       # 20 s in: the 30 s start again
    view.until(lambda: view.ids == [7, 8], "the second frame")
    view.tick(29_999)
    view.quiet(1)
    assert view.states == [["live", None]]
    fake.stream()                                              # the next stream is silent: no status line, no byte
    view.tick(1)                                               # 30 s after the last byte: the first failure
    view.state(["live", None], ["reconnecting", None])
    view.asleep(1, 1000)
    first.send(frame(9))                                       # into an aborted request: it never reaches the view
    view.tick(999)
    view.quiet(1)
    view.tick(1)
    seen = view.requests(2)
    assert seen[1].headers["last-event-id"] == "8"
    view.tick(29_999)
    view.quiet(2)
    view.tick(1)                                               # the second failure: 30 s with no byte at all
    view.asleep(2, 2000)
    view.tick(1999)
    view.quiet(2)
    view.tick(1)                                               # the third stream request has no plan: 503
    view.until(lambda: len(fake.api) >= 4, "the third stream request and the first poll")
    view.state(["live", None], ["reconnecting", None], ["polling", "failures"])
    seen = view.requests(4)
    assert [one.path for one in seen] == [STREAM, STREAM, STREAM, EVENTS]
    assert seen[3].query == {"after": "8", "limit": "200", "poll": "failures"}
    assert view.ids == [7, 8]


def test_the_backoff_is_1_2_4_then_8_s(view: View, fake: Fake):
    """Section 5.4's Reconnect: after a failure the view waits 1, 2, 4, then 8 s and stays at 8. Each of these streams
    gives its first byte and is then cut, so the count of failed reconnects is reset each time and the view never polls;
    a stream that held for 30 s starts the waits at 1 s again."""
    pair = [["live", None], ["reconnecting", None]]
    stream = fake.stream().send(RETRY)
    view.open()
    count = 1
    for wait in (1000, 2000, 4000, 8000, 8000):
        view.state(*pair * (count - 1), ["live", None])       # the first byte came
        stream, live = fake.stream().send(RETRY), stream
        live.cut()
        view.state(*pair * count)
        view.requests(count)
        view.asleep(count, wait)
        view.tick(wait - 1)
        view.quiet(count)
        view.tick(1)
        count += 1
        view.requests(count)
    view.state(*pair * 5, ["live", None])
    held = fake.stream().send(RETRY + frame(1))
    stream.cut()
    view.state(*pair * 6)
    view.asleep(6, 8000)
    view.tick(8000)
    view.until(lambda: view.ids == [1], "a frame on the seventh stream")
    view.tick(15_000)
    held.send(frame(2))
    view.until(lambda: view.ids == [1, 2], "a second frame")
    view.tick(15_000)
    held.cut()                                                 # 30 s after its first byte
    view.state(*pair * 7)
    view.asleep(7, 1000)
    view.tick(999)
    view.quiet(7)
    view.tick(1)
    seen = view.requests(8)
    assert {one.path for one in seen} == {STREAM}
    assert seen[7].headers["last-event-id"] == "2"


@pytest.mark.parametrize("failure", ["refused", "dropped", "empty"])
def test_three_failed_reconnects_in_a_row_poll_every_2_s_with_reason_failures(view: View, fake: Fake, failure: str):
    """Section 5.4's Fallback: after 3 failures in a row (a 503, a dropped connection, a 200 with no byte) the view polls
    every 2 s with `poll=failures`, state `polling` and reason `failures`, and never tries the stream again."""
    if failure == "dropped":
        for _ in range(3):
            fake.stream().cut()
    if failure == "empty":
        for _ in range(3):
            fake.stream().end()
    fake.events = [event(1), event(2)]
    view.open(last_id=0)
    view.state(["reconnecting", None])
    view.requests(1)
    view.asleep(1, 1000)
    view.tick(999)
    view.quiet(1)
    view.tick(1)
    view.requests(2)
    view.asleep(2, 2000)
    view.tick(1999)
    view.quiet(2)
    view.tick(1)
    view.until(lambda: len(fake.api) >= 4, "the third stream request and the first poll")   # no wait between them
    view.state(["reconnecting", None], ["polling", "failures"])
    seen = view.requests(4)
    assert [one.path for one in seen] == [STREAM, STREAM, STREAM, EVENTS]
    assert seen[3].query == {"after": "0", "limit": "200", "poll": "failures"}
    view.until(lambda: view.ids == [1, 2], "the polled events")
    assert view.events[0] == ["step.started", event(1), 1]
    fake.events.append(event(3))
    view.asleep(3, 2000)
    view.tick(1999)
    view.quiet(4)
    view.tick(1)
    seen = view.requests(5)
    assert (seen[4].path, seen[4].query) == (EVENTS, {"after": "2", "limit": "200", "poll": "failures"})
    view.until(lambda: view.ids == [1, 2, 3], "the third event")
    for count in (6, 7, 8):                                    # for the rest of the view's life
        view.asleep(count - 2, 2000)
        view.tick(2000)
        view.requests(count)
    assert [one.path for one in fake.api[3:]] == [EVENTS] * 5
    assert view.states == [["reconnecting", None], ["polling", "failures"]]


# --- polling -------------------------------------------------------------------------------------------------------------


def test_platform_ios_polls_from_the_start_one_request_at_a_time_until_a_page_is_short(opener, fake: Fake):
    """Section 5.4's Start and Polling: with the SDK's `platform` "ios" the view never opens the stream; it reads pages
    of 200 until one is shorter, one request at a time, each with `poll=ios`, and again 2 s later from its cursor."""
    view = opener(ios=True)
    fake.events = [event(seq) for seq in range(1, 451)]
    view.open(last_id=0)
    view.until(lambda: len(view.ids) == 450, "450 polled events")
    assert view.ids == list(range(1, 451))
    seen = view.requests(3)
    assert [one.path for one in seen] == [EVENTS] * 3
    assert [one.query for one in seen] == [{"after": after, "limit": "200", "poll": "ios"} for after in ("0", "200", "400")]
    assert view.states == [["polling", "ios"]]
    assert fake.peak == 1
    view.asleep(1, 2000)
    view.tick(1999)
    view.quiet(3)
    view.tick(1)
    seen = view.requests(4)
    assert seen[3].query == {"after": "450", "limit": "200", "poll": "ios"}
    view.asleep(2, 2000)
    fake.events = fake.events[:10]                             # a database restored from a backup (section 5.1's reset)
    view.tick(2000)
    view.requests(5)
    view.until(lambda: len(view.ids) == 451, "the reset")
    assert view.events[450] == ["reset", {"last_seq": 10}, None]
    view.asleep(3, 2000)
    view.tick(2000)
    assert view.requests(6)[5].query == {"after": "10", "limit": "200", "poll": "ios"}
    assert view.states == [["polling", "ios"]]


def test_a_trycloudflare_host_polls_with_reason_quick_tunnel(opener, fake: Fake):
    """Section 5.4's Start (D14): a `location.hostname` ending in `.trycloudflare.com` polls from the start."""
    view = opener(host=TUNNEL_HOST)
    assert view.page.evaluate("() => location.hostname") == TUNNEL_HOST
    fake.events = [event(1)]
    view.open(last_id=0)
    view.until(lambda: view.ids == [1], "one polled event")
    view.asleep(1, 2000)
    view.tick(2000)
    seen = view.requests(2)
    assert [(one.path, one.query["poll"], one.query["after"]) for one in seen] == [
        (EVENTS, "quick_tunnel", "0"), (EVENTS, "quick_tunnel", "1")]
    assert view.states == [["polling", "quick_tunnel"]]


@pytest.mark.parametrize(("ios", "host", "reason"), [(True, "127.0.0.1", "ios"), (False, TUNNEL_HOST, "quick_tunnel")])
def test_the_home_fallback_polls_api_home_with_its_reason(opener, fake: Fake, ios: bool, host: str, reason: str):
    """Sections 5.3 and 5.4 (FC-6): with `pollUrl` null the view polls `GET /api/home?poll=<reason>` every 2 s and gives
    each changed `HomeView` as a `home` event with no id; a change of `at` alone is no event, as on the stream."""
    view = opener(ios=ios, host=host)
    view.open(url=HOME_STREAM, poll_url=None, last_id=None)
    view.until(lambda: len(view.events) == 1, "the first Home")
    assert view.events[0][0::2] == ["home", None] and view.events[0][1]["runs"] == [{"title": "first"}]
    seen = view.requests(1)
    assert (seen[0].path, seen[0].query) == (HOME, {"poll": reason})
    view.asleep(1, 2000)
    view.tick(1999)
    view.quiet(1)
    view.tick(1)
    view.requests(2)                                           # the same Home, a new `at`
    view.asleep(2, 2000)
    assert len(view.events) == 1
    fake.home = home("second")
    view.tick(2000)
    seen = view.requests(3)
    view.until(lambda: len(view.events) == 2, "the changed Home")
    assert view.events[1][1]["runs"] == [{"title": "second"}]
    assert [(one.path, one.query) for one in seen] == [(HOME, {"poll": reason})] * 3
    assert view.states == [["polling", reason]]


def test_three_failed_polls_in_a_row_give_offline_and_polling_goes_on(opener, fake: Fake):
    """Section 5.4's Polling: each request has 15 s; 3 failed polls in a row (two 503s and a timeout here) give state
    `offline`, polling goes on, and the next answer gives `polling` again."""
    view = opener(ios=True)
    fake.fail.extend([(503, "unavailable", "The database is not reachable.")] * 2)
    fake.hang.set()
    fake.events = [event(1)]
    view.open(last_id=0)
    view.requests(1)
    view.asleep(1, 2000)
    view.tick(2000)
    view.requests(2)
    view.asleep(2, 2000)
    view.tick(2000)
    view.requests(3)                                           # this one gets no answer
    view.tick(14_999)
    view.quiet(3)
    assert view.states == [["polling", "ios"]]
    view.tick(1)                                               # 15 s: aborted, the third failure
    view.state(["polling", "ios"], ["offline", "ios"])
    view.asleep(3, 2000)
    fake.hang.clear()
    view.tick(1999)
    view.quiet(3)
    view.tick(1)
    view.requests(4)
    view.state(["polling", "ios"], ["offline", "ios"], ["polling", "ios"])
    assert view.ids == [1]
    view.asleep(4, 2000)
    view.tick(2000)
    assert view.requests(5)[4].query == {"after": "1", "limit": "200", "poll": "ios"}


# --- the end of the session and of the view ------------------------------------------------------------------------------


@pytest.mark.parametrize("where", ["stream", "reconnect", "poll", "home_poll"])
def test_a_401_is_terminal_state_expired_then_one_call_of_expired_with_its_message(opener, fake: Fake, where: str):
    """Section 5.4's 401: on the stream and on the poll the view gives state `expired` through `onState`, then calls
    `expired()` once with the 401's message, and sends nothing more."""
    refusal = (401, "expired", MESSAGE)
    view = opener(ios=where.endswith("poll"))
    before: list[list[Any]] = []
    if where == "stream":
        fake.stream(refusal)
    elif where == "reconnect":
        live = fake.stream().send(RETRY + frame(1))
        fake.stream(refusal)
        before = [["live", None], ["reconnecting", None]]
    else:
        fake.fail.append(refusal)
        before = [["polling", "ios"]]
    if where == "home_poll":
        view.open(url=HOME_STREAM, poll_url=None, last_id=None)
    else:
        view.open()
    if where == "reconnect":
        view.until(lambda: view.ids == [1], "one frame")
        live.cut()
        view.state(*before)
        view.asleep(1, 1000)
        view.tick(1000)
    view.until(lambda: len(view.expired) == 1, "one call of expired()")
    count = 2 if where == "reconnect" else 1
    view.requests(count)
    calls = [[MESSAGE, ",".join([*(state for state, _ in before), "expired"])]]   # the state came before the call
    assert view.states == [*before, ["expired", None]]
    assert view.expired == calls
    view.tick(120_000)
    view.quiet(count)
    assert view.expired == calls
    assert view.states == [*before, ["expired", None]]


@pytest.mark.parametrize("ios", [False, True])
def test_close_ends_the_view_no_request_and_no_callback_follows(opener, fake: Fake, ios: bool):
    """`openStream` returns `{close()}`: after it the open request is aborted and nothing more is sent or called."""
    view = opener(ios=ios)
    held = fake.stream().send(RETRY + frame(1))
    fake.events = [event(1)]
    view.open()
    view.until(lambda: view.ids == [1], "one event")
    states = view.states
    view.page.evaluate("() => window.__view.close()")
    held.send(frame(2)).cut()
    fake.events.append(event(2))
    view.tick(120_000)
    view.quiet(1)
    assert (view.ids, view.states) == ([1], states)
