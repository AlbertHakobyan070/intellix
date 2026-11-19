"""The end-to-end chain of the console (the lead's e2e suite over 68ab1a0): nothing here is a fake of a product part.

What runs, in order, for each test:
- a REAL PostgreSQL clone of the migrated template (`pg_dsn`, tests/db/pg_support), where `dsa_api` is the role the app uses;
- the REAL app as `dsa serve api` builds it (`server.build_app(deps)`, `server.setup_modules(app)`, `server.runner(app)`):
  the real `StudioService` over the pool, the real routes, the real static files and CSP, listening on 127.0.0.1 at a free
  port, on a loop of its own in a thread (Playwright's sync API owns the test's thread);
- a second ADMIN connection (autocommit, the superuser of the throwaway server) that writes the scenario's events as the
  orchestrator would (`seed` and `load` of tests/api/test_studio_api.py, the recorded scenarios of tests/studio/scenarios.py);
- a headless Chromium (WebGL2 through SwiftShader) on the real static files: the real Home, the real studio session, the
  real scene (Rust/WASM engine and three.js).

What is NOT the production wiring, and why (the only differences):
- `serve()` itself is not called: it reads `DSA_DB_URL` and `ApiConfig.from_env()` (real keys from the environment) and binds
  0.0.0.0:8790. The test builds the same objects the same way (`ApiDeps` over a `make_pool` pool as `dsa_api`, the same
  three calls on the app and the runner) with throwaway keys (tests/api/support.py's sentinels, never a real key).
- No heartbeat task (`server.heartbeater`): nothing but the Ops health list reads it, and no seeded view shows it.
- The orchestrator is not running: the admin connection plays it, writing events through the same tables (`core.events` and
  `pg_notify('run_events')`, as `append_event` does), so the service's own listener and the stream are the real ones.
- The Telegram SDK is absent (the local page, section 6.1): the browser signs in with the fragment's `tgWebAppData`, signed
  with the test k_local, which is `dsa console open`'s own flow.

Playwright is the `ui` extra: this package skips without it. Every module of it is marked `ui` and `pg` (the existing markers).
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Coroutine, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

pytest.importorskip("playwright")

import psycopg  # noqa: E402
from aiohttp import web  # noqa: E402
from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright  # noqa: E402

from ds_agents.api import server  # noqa: E402
from ds_agents.db.pool import connect  # noqa: E402
from tests.api import support  # noqa: E402
from tests.api.test_studio_api import load, seed  # noqa: E402
from tests.studio import scenarios as sc  # noqa: E402

SHOTS = Path(os.environ.get("E2E_SHOTS") or Path(tempfile.gettempdir()) / "e2e-shots")     # screenshots a test takes
PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1280, "height": 800}
SIZES = {"phone": PHONE, "desktop": DESKTOP}
# No name but 127.0.0.1 resolves: nothing can leave the machine, and no Python route predicate stands between the page and the
# server (a predicate is called in the test's thread, which stalls every request while the test sleeps). The browser's own
# `request` events still record every attempt in `Tab.outside`.
CHROMIUM_ARGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist",
                 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]


@dataclass
class Stack:
    """The running chain: its address, the admin's hands and the sign-in link."""

    dsn: str
    port: int
    loop: asyncio.AbstractEventLoop
    admin: psycopg.AsyncConnection
    runs: list[str] = field(default_factory=list)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def run(self, coro: Coroutine[Any, Any, Any], timeout: float = 30) -> Any:
        """Run a coroutine on the server's loop (where the admin connection lives) and wait for it."""
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def sql(self, query: str, params: tuple = ()) -> list[tuple]:
        async def go() -> list[tuple]:
            cur = await self.admin.execute(query, params)
            return await cur.fetchall() if cur.description else []

        return self.run(go())

    def db_now(self) -> float:
        """The database's clock as epoch seconds (initData's auth_date is checked against it, not the test's)."""
        return float(self.sql("SELECT extract(epoch FROM now())")[0][0])

    def init_data(self) -> str:
        """`dsa console open`'s initData: k_local-signed, dated now on the database's clock."""
        return support.sign_init_data(support.local_fields(auth_date=int(self.db_now())))

    def link(self, route: str = "/") -> str:
        return f"{self.base}/#tgWebAppData={quote(self.init_data(), safe='')}" if route == "/" else \
            f"{self.base}/#{route}?tgWebAppData={quote(self.init_data(), safe='')}"

    def seed(self, name: str, upto: int | None = None) -> sc.Scenario:
        """The scenario's projects and runs, and its events up to `upto` (all when None)."""
        s = sc.SCENARIOS[name]
        self.run(seed(self.admin, s))
        self.run(load(self.admin, s, len(s.events) if upto is None else upto))
        self.runs = list(s.plans)
        for e in s.events:                                                  # the orchestrator names a run from its request
            if e.kind == "run.created":
                self.sql("UPDATE core.runs SET title = %s WHERE id = %s", (e.data["title"], e.run_id))
        return s

    def more(self, s: sc.Scenario, start: int, upto: int) -> None:
        """The orchestrator's next events: `start` to `upto` of the scenario."""
        self.run(load(self.admin, s, upto, start))


@pytest.fixture
def stack(pg_dsn: str) -> Iterator[Stack]:
    loop = asyncio.SelectorEventLoop()                  # psycopg's async mode needs the selector loop on Windows
    thread = threading.Thread(target=loop.run_forever, name="e2e-server", daemon=True)
    thread.start()
    exit_ = contextlib.AsyncExitStack()

    async def start() -> Stack:
        deps = await exit_.enter_async_context(support.pg_deps(pg_dsn))
        app = server.build_app(deps)
        server.setup_modules(app)
        running = server.runner(app)
        await running.setup()
        exit_.push_async_callback(running.cleanup)
        site = web.TCPSite(running, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]          # noqa: SLF001 - aiohttp has no public port of a port-0 site
        admin = await connect(pg_dsn, autocommit=True)
        exit_.push_async_callback(admin.close)
        return Stack(dsn=pg_dsn, port=port, loop=loop, admin=admin)

    try:
        out = asyncio.run_coroutine_threadsafe(start(), loop).result(60)
        yield out
    finally:
        asyncio.run_coroutine_threadsafe(exit_.aclose(), loop).result(60)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(30)
        loop.close()


@pytest.fixture(scope="module")
def chromium() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
        try:
            yield browser
        finally:
            browser.close()


@dataclass
class Tab:
    """One browser page with what a test asserts on (as tests/ui/conftest.py's Shell, over the real console)."""

    page: Page
    context: BrowserContext
    size: str
    errors: list[str] = field(default_factory=list)
    csp: list[str] = field(default_factory=list)
    requests: list[tuple[str, str]] = field(default_factory=list)
    outside: list[str] = field(default_factory=list)
    failed: list[tuple[int, str]] = field(default_factory=list)       # every response of 400 or more: (status, url)

    def shot(self, name: str) -> Path:
        SHOTS.mkdir(parents=True, exist_ok=True)
        path = SHOTS / f"{name}-{self.size}.png"
        self.page.screenshot(path=str(path))
        return path

    def eval(self, source: str, arg: Any = None) -> Any:
        return self.page.evaluate(source, arg)

    def session(self, fn: str) -> Any:
        """`fn` (a JS arrow function source, `(s) => ...`) over the page's own studio session: the module instance the
        page's Home holds (same URL), so `s.scene`, `s.snapshot` and `s.home` are the live objects."""
        return self.page.evaluate("async () => { const m = await import('/static/studio/ui/session.js');"
                                  f" return ({fn})(m.studioSession()); }}")

    def wait(self, predicate: str, arg: Any = None, timeout: float = 15_000) -> None:
        """Poll `predicate` (a JS function source, sync or async) until it is truthy: Playwright's wait_for_function does not
        await a promise, and the session's module is reached by an async import."""
        deadline = time.monotonic() + timeout / 1000
        while not self.page.evaluate(predicate, arg):
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out after {timeout / 1000:.0f} s waiting for {predicate[:120]}")
            time.sleep(0.15)

    def api(self, path: str) -> Any:
        """GET `path` (an /api/ path) with the page's own session token: the server's answer, parsed."""
        return self.page.evaluate("async (p) => { const { token } = await import('/static/auth.js');"
                                  " const r = await fetch(p, { headers: { Authorization: 'Bearer ' + token() } });"
                                  " if (!r.ok) throw new Error(p + ' ' + r.status); return r.json(); }", path)

    def home(self, stack: Stack, route: str = "/") -> None:
        """Sign in from the launch fragment at `route` and wait for the studio: its snapshot read and the scene's first frame
        (or the 2D tier's section when WebGL2 is refused)."""
        self.page.goto(stack.link(route))
        self.scene_ready()

    def scene_ready(self) -> None:
        self.wait("async () => { if (!document.querySelector('.lab[data-state=ready], .run-mini')) return false;"
                  " const m = await import('/static/studio/ui/session.js'); const s = m.studioSession();"
                  " const sc = s.scene; return !!s.snapshot && !!sc && (sc.info().frames > 0 || sc.tier === '2d'); }",
                  timeout=30_000)


def _open(browser: Browser, stack: Stack, size: str, *, webgl: bool = True) -> Iterator[Tab]:
    context = browser.new_context(viewport=SIZES[size], has_touch=size == "phone", is_mobile=size == "phone")
    page = context.new_page()
    page.set_default_timeout(15_000)
    tab = Tab(page=page, context=context, size=size)
    origin = stack.base + "/"


    def seen_request(r: Any) -> None:
        tab.requests.append((r.method, r.url))
        if not r.url.startswith((origin, "data:", "blob:")):
            tab.outside.append(r.url)

    context.on("request", seen_request)
    page.on("console", lambda m: tab.errors.append(f"{m.type}: {m.text}") if m.type == "error" else None)
    page.on("response", lambda r: tab.failed.append((r.status, r.url)) if r.status >= 400 else None)
    page.on("pageerror", lambda e: tab.errors.append(f"uncaught: {e}"))
    page.expose_function("__cspViolation", lambda what: tab.csp.append(what))
    page.add_init_script("document.addEventListener('securitypolicyviolation', "
                         "(e) => window.__cspViolation(`${e.violatedDirective} ${e.blockedURI}`));")
    if not webgl:
        page.add_init_script("const g = HTMLCanvasElement.prototype.getContext;"
                             "HTMLCanvasElement.prototype.getContext = function (t, ...r) {"
                             " return /webgl/i.test(String(t)) ? null : g.call(this, t, ...r); };")
    try:
        yield tab
    finally:
        context.close()


@pytest.fixture(params=["phone", "desktop"])
def tab(request: pytest.FixtureRequest, chromium: Browser, stack: Stack) -> Iterator[Tab]:
    yield from _open(chromium, stack, request.param)


@pytest.fixture
def tab_factory(chromium: Browser, stack: Stack) -> Callable[..., contextlib.AbstractContextManager[Tab]]:
    @contextlib.contextmanager
    def make(size: str, *, webgl: bool = True) -> Iterator[Tab]:
        gen = _open(chromium, stack, size, webgl=webgl)
        t = next(gen)
        try:
            yield t
        finally:
            with contextlib.suppress(StopIteration):
                next(gen)

    return make


def wait_until(tab: Tab, check: Callable[[], bool], what: str, seconds: float = 15.0) -> None:
    """Poll `check` until it holds. The wait is the page's own (`wait_for_timeout`): Playwright runs a route handler or an event
    callback only while the test's thread is inside one of its calls, so a plain sleep would freeze both."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        tab.page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


# --- what the page shows, and what the server says it should (the projector's snapshot and Home's view) ------------------------

KPI_STATES = {"work": {"working", "thinking", "reviewing", "handing_off"},
              "wait": {"queued", "waiting", "paused", "waiting_owner"}, "stuck": {"blocked"}, "rest": {"idle", "done"}}
# scene.js's state words (the rest: the state, "_" as " ")
WORD = {"waiting_owner": "needs you", "handing_off": "handing off"}
SEEN = """() => ({
  kpi: Object.fromEntries([...document.querySelectorAll('#kpi [data-kpi]')]
    .map((e) => [e.dataset.kpi, e.querySelector('.num').textContent])),
  rail: Object.fromEntries([...document.querySelectorAll('.rail-level')].map((e) => [e.dataset.level, {
    count: e.querySelector('.count').textContent,
    wait: Number(e.querySelector('.badge.wait')?.textContent ?? 0),
    block: Number(e.querySelector('.badge.block')?.textContent ?? 0)}])),
  labels: Object.fromEntries([...document.querySelectorAll('[data-studio] button[data-agent]')]
    .map((e) => [e.dataset.agent, e.getAttribute('aria-label')])),
})"""


def seen(tab: Tab) -> dict[str, Any]:
    """The KPI strip, the LEVELS rail and each agent's accessible name as the DOM holds them now, plus the scene's `levels()`."""
    out = tab.page.evaluate(SEEN)
    out["levels"] = tab.session("s => s.scene.levels()")
    return out


def served(tab: Tab) -> tuple[dict, dict]:
    """What the server says now, over the page's own session: GET /api/studio's snapshot and GET /api/home's view."""
    return tab.api("/api/studio"), tab.api("/api/home")


def mismatches(snapshot: dict, home: dict, dom: dict[str, Any]) -> list[str]:
    """Every way the page disagrees with the server's snapshot and Home (empty when it agrees)."""
    bad: list[str] = []
    agents = snapshot["agents"]
    for key, states in KPI_STATES.items():
        want = sum(a["state"] in states for a in agents)
        if dom["kpi"].get(key) != str(want):
            bad.append(f"KPI {key}: page {dom['kpi'].get(key)!r}, snapshot {want}")
    if dom["kpi"].get("you") != str(len(home["waiting"])):
        bad.append(f"KPI YOU: page {dom['kpi'].get('you')!r}, home.waiting {len(home['waiting'])}")
    today, cap = home["spend"]["today_usd"], home["spend"]["cap_usd"]
    text = dom["kpi"].get("spend", "")
    nums = [float(x) for x in re.findall(r"\$([0-9]+(?:\.[0-9]+)?)", text)]
    if nums != ([today] if cap is None else [today, cap]):
        bad.append(f"KPI $: page {text!r}, home.spend {today}/{cap}")
    for a in agents:
        prefix = f"{a['agent'].replace('_', ' ').capitalize()}, {WORD.get(a['state'], a['state'].replace('_', ' '))}"
        label = dom["labels"].get(a["agent"], "")
        if not label.startswith(prefix):
            bad.append(f"agent {a['agent']}: page {label!r}, snapshot state {a['state']!r}")
    levels = {row["level"]: row for row in dom["levels"]}
    for level, row in dom["rail"].items():
        have = levels[level]
        if (row["count"], row["wait"], row["block"]) != (str(have["present"]), have["waiting"], have["blocked"]):
            bad.append(f"LEVELS {level}: rail {row}, scene.levels() {have}")
    if sum(r["present"] for r in dom["levels"]) != len(agents):
        bad.append(f"LEVELS present sums to {sum(r['present'] for r in dom['levels'])}, not {len(agents)} agents")
    for key, state in (("waiting", "waiting_owner"), ("blocked", "blocked")):
        if sum(r[key] for r in dom["levels"]) != sum(a["state"] == state for a in agents):
            bad.append(f"LEVELS {key} sums to {sum(r[key] for r in dom['levels'])}, snapshot has "
                       f"{sum(a['state'] == state for a in agents)} agents {state}")
    return bad


def agrees(tab: Tab, seconds: float = 15.0) -> list[str]:
    """Wait for the page to agree with the server (a fresh read at each try); the last disagreement if it never does."""
    deadline = time.monotonic() + seconds
    while True:
        snapshot, home = served(tab)
        bad = mismatches(snapshot, home, seen(tab))
        if not bad or time.monotonic() > deadline:
            return bad
        time.sleep(0.3)


# modules the console imports dynamically that no package has added yet (S4's cards, roster, list and replay): each answers 404,
# and the browser logs a console error for it (E2E-4)
PENDING = tuple(f"/static/studio/ui/{name}.js" for name in ("cards", "roster", "list", "replay"))


def pending(tab: Tab) -> list[str]:
    """The 404s of the modules above."""
    return [url for status, url in tab.failed if status == 404 and url.endswith(PENDING)]


def quiet(tab: Tab) -> None:
    """The three things every test holds to: no console error, no CSP violation, no request outside the console. A 404 of a
    pending S4 module is the one exception (E2E-4 has its own test), and nothing else may have failed."""
    others = [(status, url) for status, url in tab.failed if not (status == 404 and url.endswith(PENDING))]
    assert others == [], others
    logged = [e for e in tab.errors if not e.endswith("404 (Not Found)")]
    not_found = len(tab.errors) - len(logged)
    assert logged == [] and not_found <= len(pending(tab)), (tab.errors, tab.failed)
    assert tab.csp == [] and tab.outside == [], (tab.csp, tab.outside)
