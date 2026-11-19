"""The console's browser fixtures (docs/contracts/M7.md section 13, M7-4; sections 14.1, 6.1; R4-1, R4-2, O-5).

Every fixture here is requested by name and none is autouse, so a module under tests/ui that asks for none (M7-3's
test_stream.py) runs as written (O-5). Playwright is the `ui` extra: this module skips without it (R6-1).

- `console`: the app over fakes (`tests/api/support.py`'s `make_deps` and `make_app`), listening on 127.0.0.1 at a free
  port, with the real static files and the real CSP. `GET /api/me` is answered by a fake that sits behind the real
  Bearer check, so a session that ended is still the server's own 401. `console.db` is the fake database (its clock is
  the test's), `console.appearance` what the fake answers, `console.local` and `console.edge` the two origins:
  `http://127.0.0.1:<port>` and `http://console.test:<port>` (not a local host, so `is_local` is false there).
- `local_init_data`, `telegram_init_data`: initData signed by `support.sign_init_data`, a `dsa_local` one with k_local
  and Telegram's with the test `DSA_INITDATA_KEY`.
- `telegram_stub`: `telegram_stub(init_data=None, color_scheme="light", version="7.0")` is the source of a stand-in for
  telegram-web-app.js. A test injects it with `page.add_init_script` for the SDK's features on 127.0.0.1, or serves it
  with `page.route` at Telegram's URL off the local page (R4-2). It takes its initData from the fragment at its load
  when none is given, as the SDK does, and keeps what the page did in `window.__sdk`: `hashAtLoad`, `calls`
  (`[name, ...arguments]`), `click(button)` (runs that button's handlers) and `fire(event)`.
- `chromium`: a headless Chromium launched with `--host-resolver-rules=MAP console.test 127.0.0.1` (R4-2), one for a
  test module: it is closed at the module's end, so Playwright's loop never stays in the thread under another module.
- `views`: the view modules the browser gets, by module name: section 6.3's modules belong to other packages, so the
  shell is driven with these (`VIEW`), each painting its name, parameters and query. A test replaces one, or deletes
  one for a view that is not built. Every `/static/views/<name>.js` but `common.js` is answered from this dict, a 404
  when the name is not in it, whatever the static directory then holds.
- `shell`: a page of `chromium` with what a test asserts on: `errors` (the console's errors and uncaught exceptions),
  `lines` (every console message's text, whatever its type: nothing of a session is ever logged),
  `csp` (each `securitypolicyviolation`), `requests` (`(method, url)`, in order), `sessions` (the `Authorization` of each
  `POST /api/session`), `outside` (every request to another origin than the console's two) and `stopped` (those of them
  the fixture aborted). Nothing reaches the network: a request outside the console is aborted here unless the test
  routes it itself (section 14.1); `shell.offline()` asserts that each was one or the other.

Playwright's sync API, and the server on a loop of its own in a thread: on Windows the suite's tests run on a selector
event loop (tests/conftest.py, for psycopg), which cannot start Playwright's driver process.

For a test's own waits: the real CSP has no `unsafe-eval`, so `page.wait_for_function` takes a function (`"() => ..."`),
never a bare expression, which Playwright would evaluate as text. `inner_text()` gives the text as the kit's CSS shows it
(upper-case kickers); `text_content()` gives it as the shell wrote it.

axe-core 4.14.0 (tests/ui/vendor, the owner's go of 2026-11-19), under the console's own CSP: `load_axe(page, origin)`
answers a same-origin URL the console does not serve (`AXE_URL`) with the vendored file through `page.route`, and loads it
as a `<script src>` (script-src 'self'); nothing is inlined. `axe(page, rules=None)` runs it over the document with
`AXE_TAGS` (or only `rules`) once CSS transitions have ended, with `preload: false`: axe's cssom preload parses each sheet
in an inline `<style>`, which style-src 'self' refuses (a violation per sheet). Only css-orientation-lock reads that
preload, and in 4.14 it is tagged "experimental", so `AXE_TAGS` never selects it; run by its id, it would be "incomplete".
Its answer: the rule ids that passed, and each violation's and each incomplete rule's nodes (`target`, `scene` when the
node is S3's markup under `[data-studio]`, the start of its `html`, and for color-contrast `fg`, `bg` and `ratio`: `fg`
named by the first of `TOKENS` the theme defines with that value, `bg` by the first of `SURFACES`, then `TOKENS`).

Section 14.1 names two stubs served through `page.route` (M7-3's and M7-5a's); `views` is a third, of this package's own.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("playwright")

from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestServer  # noqa: E402
from playwright.sync_api import Browser, Page, Route, sync_playwright  # noqa: E402

from ds_agents.api import auth  # noqa: E402
from ds_agents.api.models import Appearance, MeOut  # noqa: E402
from tests.api import support  # noqa: E402

SDK_URL = "https://telegram.org/js/telegram-web-app.js"
# views/<module>.js of section 6.3's table
VIEW_MODULES = ("home", "new", "runs", "run", "step", "gate", "artifact", "evidence", "projects", "cookbooks", "engines",
                "ops", "settings", "recipes", "upload")
_VIEW_URL = re.compile(r"^http://(?:127\.0\.0\.1|console\.test):[0-9]+/static/views/([^/?#]+)\.js$")

VIEW = """\
import { h } from "./common.js";
export async function mount(el, { params, query }) {
  const box = h("section", "sec", "view NAME");
  box.dataset.view = "NAME";
  box.dataset.params = JSON.stringify(params);
  box.dataset.query = query.toString();
  el.append(box);
}
"""

_STUB = """\
(() => {
  const given = OPTIONS;
  const at = location.hash.search(/(?:^#|[?&])tgWebAppData=/);
  const launched = at < 0 ? "" : new URLSearchParams(location.hash.slice(at + 1)).get("tgWebAppData") || "";
  const calls = [];
  const handlers = {};
  const plain = (args) => args.filter((a) => typeof a !== "function");
  const note = (name) => (...args) => { calls.push([name, ...plain(args)]); };
  const on = (name) => (fn) => { calls.push([name]); (handlers[name.split(".")[0]] ||= []).push(fn); };
  const off = (name) => (fn) => {
    calls.push([name]);
    const key = name.split(".")[0];
    handlers[key] = (handlers[key] || []).filter((x) => x !== fn);
  };
  const button = (name, more) => Object.fromEntries(
    ["onClick", "offClick", "show", "hide", ...more].map((m) => [m,
      m === "onClick" ? on(`${name}.onClick`) : m === "offClick" ? off(`${name}.offClick`) : note(`${name}.${m}`)]));
  const parts = (v) => v.split(".").map(Number);
  window.Telegram = { WebApp: {
    initData: given.initData === null ? launched : given.initData,
    colorScheme: given.colorScheme,
    version: given.version,
    isVersionAtLeast(v) {
      const [a, b] = parts(given.version);
      const [c, d] = parts(v);
      return a > c || (a === c && b >= d);
    },
    ready: note("ready"),
    expand: note("expand"),
    setHeaderColor: note("setHeaderColor"),
    setBackgroundColor: note("setBackgroundColor"),
    onEvent(name, fn) { calls.push(["onEvent", name]); (handlers[name] ||= []).push(fn); },
    MainButton: button("MainButton", ["setText", "enable", "disable"]),
    BackButton: button("BackButton", []),
    SettingsButton: button("SettingsButton", []),
  } };
  window.__sdk = {
    hashAtLoad: location.hash,
    calls,
    click(name) { for (const fn of [...(handlers[name] || [])]) fn(); },
    fire(name, colorScheme) {
      if (colorScheme) window.Telegram.WebApp.colorScheme = colorScheme;
      for (const fn of [...(handlers[name] || [])]) fn();
    },
  };
})();
"""


AXE_FILE = Path(__file__).resolve().parent / "vendor" / "axe-core@4.14.0" / "axe.min.js"
AXE_URL = "/__tests__/axe-core@4.14.0/axe.min.js"          # answered by page.route alone: the console serves no such path
AXE_TAGS = ("wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice")
# the tokens a text colour is named by, first match first (lab.css and the kit's theme blocks)
TOKENS = ("ink", "ink-dim", "ink-faint", "accent", "on-fill", "why", "trap", "mech", "cost", "status-good", "status-warning",
          "status-serious", "status-critical")
SURFACES = ("ground", "panel", "panel-2", "accent")     # the theme's surfaces, which name a background before TOKENS do
_AXE = """async ([tags, rules, tokens, surfaces]) => {
  await Promise.all(document.getAnimations().filter((a) => a instanceof CSSTransition).map((a) => a.finished.catch(() => null)));
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  const run = await axe.run(document, { runOnly: rules ? { type: "rule", values: rules } : { type: "tag", values: tags },
                                        resultTypes: ["violations", "incomplete"], elementRef: true, preload: false });
  const hex = (c) => "#" + c.match(/[\\d.]+/g).slice(0, 3).map((v) => Math.round(Number(v)).toString(16).padStart(2, "0"))
    .join("");
  const probe = document.createElement("i");
  document.body.append(probe);
  const root = getComputedStyle(document.documentElement);
  const naming = (names) => {
    const named = {};
    for (const name of names.filter((one) => root.getPropertyValue(`--${one}`).trim())) {    // the theme's own, only
      probe.style.setProperty("color", `var(--${name})`);
      named[hex(getComputedStyle(probe).color)] ??= name;
    }
    return named;
  };
  const fg = naming(tokens), bg = naming([...surfaces, ...tokens]);
  probe.remove();
  const node = (n) => {
    const c = [...n.any, ...n.all, ...n.none].find((one) => one.id === "color-contrast")?.data;
    return { target: n.target.join(" "), scene: n.element?.closest("[data-studio]") != null, html: n.html.slice(0, 160),
             ...(c ? { fg: fg[c.fgColor] ?? c.fgColor, bg: bg[c.bgColor] ?? c.bgColor, ratio: c.contrastRatio } : {}) };
  };
  const nodes = (v) => ({ id: v.id, nodes: v.nodes.map(node) });
  return { passes: run.passes.map((v) => v.id), violations: run.violations.map(nodes), incomplete: run.incomplete.map(nodes) };
}"""


def load_axe(page: Page, origin: str) -> None:
    url = origin + AXE_URL
    page.route(url, lambda route: route.fulfill(status=200, content_type="text/javascript; charset=utf-8",
                                                body=AXE_FILE.read_bytes()))
    page.add_script_tag(url=url)
    assert page.evaluate("() => window.axe?.version") == "4.14.0"


def axe(page: Page, rules: tuple[str, ...] | None = None) -> dict[str, Any]:
    return page.evaluate(_AXE, [list(AXE_TAGS), list(rules) if rules else None, list(TOKENS), list(SURFACES)])


@dataclass
class Console:
    db: support.FakeDb
    port: int
    appearance: dict[str, Any]

    @property
    def local(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def edge(self) -> str:
        return f"http://console.test:{self.port}"


@pytest.fixture
def console() -> Iterator[Console]:
    db = support.FakeDb()
    appearance = Appearance().model_dump()

    @web.middleware
    async def fake_me(request: web.Request, handler: Any) -> web.StreamResponse:
        # Inside auth.middleware: the Bearer check already ran, so `request["owner"]` is the real session's.
        if request.method != "GET" or request.path != "/api/me":
            return await handler(request)
        owner = request["owner"]
        me = MeOut(user_id=owner.user_id, version="0.0.0-test", public_url=None, session_expires_at=owner.expires_at,
                   appearance=Appearance(**appearance), local=owner.local and auth.is_local(request), upload_max_bytes=1)
        return web.Response(text=me.model_dump_json(), content_type="application/json", charset="utf-8")

    app = support.make_app(support.make_deps(db))
    app.middlewares.append(fake_me)
    served = TestServer(app, host="127.0.0.1")
    # The server runs on a loop of its own, in a thread: the test's thread is Playwright's (its sync API).
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, name="console-under-test", daemon=True)
    thread.start()
    try:
        asyncio.run_coroutine_threadsafe(served.start_server(access_log=None), loop).result(30)
        yield Console(db=db, port=served.port, appearance=appearance)
    finally:
        asyncio.run_coroutine_threadsafe(served.close(), loop).result(30)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(30)
        loop.close()


@pytest.fixture
def local_init_data() -> str:
    """What `dsa console open` puts in the fragment (section 2.8), signed with k_local."""
    return support.sign_init_data(support.local_fields())


@pytest.fixture
def telegram_init_data() -> str:
    """Telegram's initData, signed with the test DSA_INITDATA_KEY."""
    return support.sign_init_data(support.init_fields())


@pytest.fixture
def telegram_stub() -> Callable[..., str]:
    def source(init_data: str | None = None, color_scheme: str = "light", version: str = "7.0") -> str:
        options = {"initData": init_data, "colorScheme": color_scheme, "version": version}
        return _STUB.replace("OPTIONS", json.dumps(options))

    return source


@pytest.fixture(scope="module")
def chromium() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--host-resolver-rules=MAP console.test 127.0.0.1"])
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def views() -> dict[str, str]:
    return {name: VIEW.replace("NAME", name) for name in VIEW_MODULES}


@dataclass
class Shell:
    page: Page
    errors: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    csp: list[str] = field(default_factory=list)
    requests: list[tuple[str, str]] = field(default_factory=list)
    sessions: list[str | None] = field(default_factory=list)
    outside: list[str] = field(default_factory=list)
    stopped: list[str] = field(default_factory=list)
    routed: list[str] = field(default_factory=list)

    def serve_sdk(self, source: str | None) -> None:
        """Answer Telegram's URL with `source`, or abort it when None; either way the request never leaves the browser."""
        def handle(route: Route) -> None:
            self.routed.append(route.request.url)
            if source is None:
                route.abort()
            else:
                route.fulfill(status=200, content_type="text/javascript; charset=utf-8", body=source)

        self.page.unroute(SDK_URL)
        self.page.route(SDK_URL, handle)

    def offline(self) -> None:
        """No request reached the network: each one outside the console was aborted here or routed by the test."""
        assert sorted(self.outside) == sorted(self.stopped + self.routed), (self.outside, self.stopped, self.routed)


@pytest.fixture
def shell(chromium: Browser, console: Console, views: dict[str, str]) -> Iterator[Shell]:
    inside = (console.local + "/", console.edge + "/")
    context = chromium.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    page.set_default_timeout(10_000)
    out = Shell(page=page)

    def stop(route: Route) -> None:
        out.stopped.append(route.request.url)
        route.abort()

    def view(route: Route) -> None:
        name = _VIEW_URL.match(route.request.url).group(1)
        if name in views:
            route.fulfill(status=200, content_type="text/javascript; charset=utf-8", body=views[name])
        else:
            route.fulfill(status=404, body="")

    def seen(request: Any) -> None:
        out.requests.append((request.method, request.url))
        if not request.url.startswith(inside):
            out.outside.append(request.url)
        if request.method == "POST" and request.url.endswith("/api/session"):
            out.sessions.append(request.headers.get("authorization"))

    context.route(lambda url: not url.startswith((*inside, "data:", "blob:", "about:")), stop)
    context.route(lambda url: (m := _VIEW_URL.match(url)) is not None and m.group(1) != "common", view)
    context.on("request", seen)
    page.on("console", lambda m: (out.lines.append(m.text), out.errors.append(m.text) if m.type == "error" else None))
    page.on("pageerror", lambda e: out.errors.append(f"uncaught: {e}"))
    page.expose_function("__cspViolation", lambda what: out.csp.append(what))
    page.add_init_script(
        "document.addEventListener('securitypolicyviolation', "
        "(e) => window.__cspViolation(`${e.violatedDirective} ${e.blockedURI}`));")
    try:
        yield out
    finally:
        context.close()
