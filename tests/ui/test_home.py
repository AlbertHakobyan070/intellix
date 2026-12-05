"""Home in a real browser: `views/home.js` over the page's studio session (docs/contracts/M7.md section 30.3's 6.3, 6.5 and
the MainButton line, section 30.4's scene API, section 30.5's S1 acceptance; docs/CONSOLE_DESIGN.md sections 4.3, 4.7,
4.8, 5, 6, 7 and 8; AGENT_STUDIO.md sections 10 and 16.4).

The harness (`make_lab`, also tests/ui/test_runs.py's): the console of tests/ui/conftest.py (the app over fakes, the real
static files and the real CSP) in a context of the test's size, with touch when asked and the UTC time zone. S2's studio
routes are not on this branch and Home's reads are scripted: `Api` answers `/api/studio`, `/api/studio/stream`,
`/api/home`, `/api/stream`, `/api/runs...` and `/api/projects` through `page.route`, from M7-8's scenario checkpoints
and section 3.3's models (each fixture validated by its model). A stream is held unless the test scripts it. S3's scene
is `SCENE`, served at `/static/studio/scene/scene.js`, recording every call of section 30.4's API in `window.__scene`
(setTime too: Home only ever sends null) and answering `levels()` from `window.__levels`; a click on
its canvas is its hit test, which calls onPick with `window.__hit` when set. One test answers it 404. The view modules
`home`, `runs` and `run` are the real files; every other one is conftest's stand-in `VIEW`. S4's modules
(`studio/ui/cards.js`, `roster.js`, `list.js`, `replay.js`) are the real files; the one test of the named state routes
the three panels' modules to a 404. Nothing leaves the console's origin.

Chromium logs "Failed to load resource" as a console error for every 4xx or 5xx answer: a test that provokes one names
the URL it expects (`Lab.clean`); every other console error, uncaught error or CSP violation fails the test. A screenshot
of each size and theme is written under `DSA_SHOTS` when it is set (the test's tmp_path otherwise); none is committed."""
from __future__ import annotations

import contextlib
import json
import math
import os
import re
import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit

import pytest

pytest.importorskip("playwright")

from playwright.sync_api import Browser, Page, Route  # noqa: E402
from playwright.sync_api import Error as PlaywrightError  # noqa: E402

from ds_agents.api.models import HomeView, PlanView, RunCard, RunDetail, WaitingItem  # noqa: E402
from ds_agents.studio.models import StudioDelta, StudioSnapshot  # noqa: E402
from tests.ui.conftest import VIEW, Console  # noqa: E402

pytestmark = pytest.mark.ui

GOLDEN = Path(__file__).resolve().parents[2] / "contracts" / "golden"
RUN = "run_01JAAAAAAAAAAAAAAAAAAAAAAA"                         # the goldens' run, tag A
GATE = "gate_01JAAAAAAAAAAAAAAAAAAAAAAA"                       # its plan gate (t2_ab_test, checkpoint 0)
EPOCH = "0a1b2c3d"
PHONE, SMALL, WIDE = (390, 664), (360, 640), (1280, 800)        # CONSOLE_DESIGN.md section 5.1's WebView sizes; 5.2's
STUDIO, STUDIO_STREAM, HOME, HOME_STREAM = "/api/studio", "/api/studio/stream", "/api/home", "/api/stream"
OWN = ("common", "home", "runs", "run")                       # the view modules served as they are
VIEW_URL = re.compile(r"^http://127\.0\.0\.1:[0-9]+/static/views/([^/?#]+)\.js$")
JS = "text/javascript; charset=utf-8"
FAILED = "Failed to load resource"
T0 = 1_800_000_000                                            # the page's wall clock when a test installs Playwright's
REVIEW_FIRST = ("review", "press", "bench", "stacks", "drafting", "lobby")
HOME_LEVEL = {"intake": "lobby", "planner": "drafting", "researcher": "stacks", "data_engineer": "bench", "analyst": "bench",
              "reporter": "press", "critic": "review"}       # CONSOLE_DESIGN.md section 2
EVIL = '<img src=x onerror="window.__pwned=1">'
NOT_YET = "This panel is not available yet"
NO_SCENE = "The studio scene is not available yet"

# S3's scene as section 30.4 states it. An element is named by its first class; a value by its cursor, else its kind.
SCENE = """\
const log = (window.__scene ??= { created: 0, calls: [] });
const name = (v) => (v instanceof Element ? "." + v.classList[0]
  : v && typeof v === "object" ? v.cursor ?? v.kind ?? "object" : v);
export async function createScene(stage, options) {
  log.created += 1;
  log.calls.push(["createScene", name(stage), options.quality, options.reducedMotion, options.signal instanceof AbortSignal]);
  window.__scenePick = options.onPick;
  window.__sceneEvent = options.onEvent;
  const canvas = document.createElement("canvas");
  canvas.className = "fake-scene";
  for (const [k, v] of [["position", "absolute"], ["inset", "0"], ["width", "100%"], ["height", "100%"]]) {
    canvas.style.setProperty(k, v);
  }
  let down = null;                                   // the real scene picks on pointerup: no pick after a move of 8 px or more
  canvas.addEventListener("pointerdown", (e) => { down = { x: e.clientX, y: e.clientY }; });
  canvas.addEventListener("pointerup", (e) => {
    const moved = down === null || Math.abs(e.clientX - down.x) > 8;
    down = null;
    if (!moved && !e.target.closest("button") && window.__hit) options.onPick(window.__hit);
  });
  stage.append(canvas);
  const note = (method) => (...args) => { log.calls.push([method, ...args.map(name)]); };
  const scene = {
    tier: window.__sceneTier ?? "2d", degraded: window.__sceneDegraded ?? null,
    levels: () => { if (window.__boom) throw new Error("boom"); return window.__levels ?? []; },
    info: () => ({ contexts: 1, drawCalls: 0, triangles: 0, tier: scene.tier, frames: 0,
                   firstFrameMs: window.__firstFrame ?? null, zoom: { ...window.__zoom } }),
    attach(el) { log.calls.push(["attach", name(el)]); el.append(canvas); },
    detach() { log.calls.push(["detach"]); canvas.remove(); },
  };
  for (const method of ["setSnapshot", "applyDelta", "setTimeline", "setTime", "setRoster", "setStale", "setOcclusion",
                        "hoverLevel", "dispose"]) scene[method] = note(method);
  // the zoom contract (section 30.4 as extended): the view transform's scale is window.__zoom.scale, a test may set it
  window.__zoom ??= { scale: 1, x: 0, y: 0 };
  scene.setStop = (...a) => { log.calls.push(["setStop", ...a.map(name)]); window.__zoom = { scale: 1, x: 0, y: 0 }; };
  scene.setZoom = (s, cx, cy) => {
    if (![s, cx, cy].every(Number.isFinite)) throw new TypeError("setZoom: non-finite");
    log.calls.push(["setZoom", s, cx, cy]);
    window.__zoom.scale = Math.min(4, Math.max(1, s));
  };
  scene.panBy = (dx, dy) => { log.calls.push(["panBy", dx, dy]); };
  scene.zoom = () => ({ ...window.__zoom });
  // the level drawn at a stage point (L1's Scene API addition): window.__levelAt, a test may set it
  scene.levelAt = (x, y) => { log.calls.push(["levelAt", x, y]); return window.__levelAt ?? null; };
  return scene;
}
"""
# The two Bot API 7.7 methods conftest's stub does not have, recorded with its other calls.
SWIPES = """\
(() => {
  const sdk = window.Telegram.WebApp;
  for (const method of ["disableVerticalSwipes", "enableVerticalSwipes"]) {
    sdk[method] = () => { window.__sdk.calls.push([method]); };
  }
})();
"""


# --- fixtures from M7-8's goldens and section 3.3's models ------------------------------------------------------------------


@cache
def _checkpoints(name: str) -> tuple[dict[str, Any], ...]:
    golden = json.loads((GOLDEN / f"studio_scenario_{name}.v1.json").read_text("utf-8"))
    return tuple(point["snapshot"] for point in golden["checkpoints"])


def snapshot(name: str = "t2_ab_test", i: int = 0, **changes: Any) -> dict[str, Any]:
    """Checkpoint `i` of a scenario as the api serves it, with a cursor and the changes given."""
    data = {**json.loads(json.dumps(_checkpoints(name)[i])), "cursor": f"{EPOCH}.{10 + i}", **changes}
    return StudioSnapshot.model_validate(data).model_dump(mode="json")


def quiet(**changes: Any) -> dict[str, Any]:
    """No run in scope and every agent idle (CONSOLE_DESIGN.md section 4.3), with the changes given."""
    snap = snapshot()
    agents = [{**agent, "state": "idle", "activities": [], "flags": []} for agent in snap["agents"]]
    return snapshot(**{"runs": [], "agents": agents, "transients": [], "banners": [], **changes})


def with_states(**states: str) -> dict[str, Any]:
    """Checkpoint 0 of t2_ab_test with each agent named in the state given."""
    return snapshot(agents=[{**one, "state": states.get(one["agent"], one["state"])} for one in snapshot()["agents"]])


def asking() -> dict[str, Any]:
    """Checkpoint 0 with the planner waiting for the owner on questions: no gate behind it."""
    snap = snapshot()
    planner = presence(snap, "planner")
    planner["activities"] = [{**planner["activities"][0], "reason": "question", "gate_id": None}, *planner["activities"][1:]]
    return snapshot(agents=[planner if one["agent"] == "planner" else one for one in snap["agents"]])


def presence(snap: dict[str, Any], agent: str, **changes: Any) -> dict[str, Any]:
    return {**next(one for one in snap["agents"] if one["agent"] == agent), **changes}


def delta(n: int, at: str, **field_: Any) -> dict[str, Any]:
    (kind, value), = field_.items()
    return StudioDelta.model_validate({"cursor": f"{EPOCH}.{n}", "at": at, "kind": kind, kind: value}).model_dump(mode="json")


def card(**changes: Any) -> dict[str, Any]:
    base = {"run_id": RUN, "title": "A/B test: checkout button", "tier": "T2", "project_id": "demo-proj", "status": "running",
            "status_label": "running", "origin": "console", "data_policy": "cloud_ok", "created_at": "2026-11-18T09:00:00Z",
            "updated_at": "2026-11-18T09:00:40Z", "finished_at": None, "usd": 0.84, "reserved_usd": 0.3, "cap_usd": 3.0,
            "needs_you": 0, "eta_p50_s": 360.0, "eta_p80_s": 540.0}
    return RunCard.model_validate({**base, **changes}).model_dump(mode="json")


def item(**changes: Any) -> dict[str, Any]:
    base = {"object": "gate", "id": GATE, "run_id": RUN, "gate_kind": "plan", "title": "Plan: A/B test of the checkout button",
            "step_id": None, "opened_at": "2026-11-18T09:00:08Z", "deadline_at": None}
    return WaitingItem.model_validate({**base, **changes}).model_dump(mode="json")


def home(*, waiting: tuple = (), active: tuple = (), recent: tuple = (), today: float = 1.84, cap: float | None = 5.0,
         warn: bool = False, health: tuple = ()) -> dict[str, Any]:
    return HomeView.model_validate({
        "at": "2026-11-18T09:00:40Z", "active": list(active), "recent": list(recent), "waiting": list(waiting),
        "spend": {"today_usd": today, "cap_usd": cap, "warn": warn}, "health": list(health)}).model_dump(mode="json")


def detail(**changes: Any) -> dict[str, Any]:
    base = {"run": card(), "request_text": "Test the new checkout button", "current_revision": 1,
            "checks": {"passed": 3, "warned": 1, "failed": 0}, "steps": [], "waiting": [], "banners": [],
            "published_path": None, "last_seq": 4, "withheld": []}
    return RunDetail.model_validate({**base, **changes}).model_dump(mode="json")


def plan_view(*inputs: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """A `PlanView` whose `ir` holds only what Run reads, its `inputs` (RunInput: name, kind, sha256, alias)."""
    base = {"revision": 1, "parent_revision": None, "digest": None, "status": "approved", "reason": "intake",
            "created_at": "2026-11-18T09:00:04Z", "approved_by": "owner", "locked_at": None, "steps": [], "gate": None,
            "ir": {"inputs": list(inputs)}, "withheld": []}
    return PlanView.model_validate({**base, **changes}).model_dump(mode="json")


def levels(snap: dict[str, Any]) -> list[dict[str, Any]]:
    """The fixture's per-level counts, review first, as the engine would give them: each agent at its home level, an agent
    waiting for the owner at the lobby's counter."""
    out = {level: {"level": level, "present": 0, "waiting": 0, "blocked": 0} for level in REVIEW_FIRST}
    for agent in snap["agents"]:
        level = out["lobby" if agent["state"] == "waiting_owner" else HOME_LEVEL[agent["agent"]]]
        level["present"] += 1
        level["waiting"] += agent["state"] == "waiting_owner"
        level["blocked"] += agent["state"] == "blocked"
    return list(out.values())


def levels_script(snap: dict[str, Any]) -> str:
    return f"window.__levels = {json.dumps(levels(snap))};"


# --- the fake api -------------------------------------------------------------------------------------------------------------

Refusal = tuple[int, str, str]


def _json(route: Route, body: Any) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def _refuse(route: Route, refusal: Refusal) -> None:
    status, code, message = refusal
    route.fulfill(status=status, content_type="application/json", body=json.dumps({"error": {"code": code, "message": message}}))


def _faked(path: str) -> bool:
    return path.startswith((STUDIO, "/api/runs")) or path in (HOME, HOME_STREAM, "/api/projects")


class Api:
    """The reads Home, Runs and Run make, scripted. An override is a refusal, "hold" (never answered until the test takes
    it) or None (the fixture). A stream's plans, by path, are a body (fulfilled whole) or a refusal; with none left it is
    held."""

    def __init__(self, snap: dict[str, Any] | None = None, home_view: dict[str, Any] | None = None) -> None:
        self.snapshot = snap if snap is not None else snapshot()
        self.home = home_view if home_view is not None else home()
        self.studio: Refusal | str | None = None
        self.home_refusal: Refusal | str | None = None
        self.polls: deque[dict[str, Any]] = deque()
        self.streams: dict[str, deque[str | Refusal]] = {}
        self.pages: dict[str | None, dict[str, Any]] = {}        # GET /api/runs by its `before`
        self.runs: Refusal | str | None = None
        self.projects: dict[str, Any] = {"projects": []}
        self.details: dict[str, dict[str, Any] | Refusal | str] = {}
        self.events: dict[str, list[dict[str, Any]]] = {}
        self.plans: dict[str, dict[str, Any] | Refusal | str] = {}   # GET /api/runs/{run}/plan by run; else plan_view()
        self.held: list[Route] = []
        self.seen: list[tuple[str, dict[str, str]]] = []

    def __call__(self, route: Route) -> None:
        url = urlsplit(route.request.url)
        path, query = url.path, dict(parse_qsl(url.query, keep_blank_values=True))
        self.seen.append((path, query))
        run = re.fullmatch(r"/api/runs/([^/]+)(/events)?", path)
        planned = re.fullmatch(r"/api/runs/([^/]+)/plan", path)
        if path.endswith("/stream"):
            plans = self.streams.get(path)
            plan = plans.popleft() if plans else None
            if plan is None:
                self.held.append(route)
            elif isinstance(plan, tuple):
                _refuse(route, plan)
            else:
                route.fulfill(status=200, headers={"Content-Type": "text/event-stream; charset=utf-8"}, body=plan)
        elif path == STUDIO and "poll" in query:
            _json(route, self.polls.popleft() if self.polls else {"cursor": query.get("after", ""), "snapshot": None,
                                                                   "deltas": []})
        elif path == STUDIO:
            self._answer(route, self.studio, self.snapshot)
        elif path == HOME:
            self._answer(route, self.home_refusal, self.home)
        elif path == "/api/projects":
            _json(route, self.projects)
        elif path == "/api/runs":
            self._answer(route, self.runs, self.pages.get(query.get("before"), {"runs": [], "next_before": None}))
        elif planned:
            found = self.plans.get(planned.group(1), plan_view())
            self._answer(route, found if isinstance(found, (tuple, str)) else None, found)
        elif run and run.group(2):
            events = [one for one in self.events.get(run.group(1), []) if one["seq"] > int(query.get("after", "0"))]
            _json(route, {"events": events, "last_seq": max([one["seq"] for one in events], default=0)})
        elif run:
            found = self.details.get(run.group(1), (404, "not_found", "no such run"))
            self._answer(route, found if isinstance(found, (tuple, str)) else None, found)
        else:
            _refuse(route, (404, "not_found", f"the fake api has no {path}"))

    def _answer(self, route: Route, override: Refusal | str | None, body: Any) -> None:
        if override == "hold":
            self.held.append(route)
        elif override is not None:
            _refuse(route, override)
        else:
            _json(route, body)

    def take(self, lab: Lab, path: str) -> Route:
        """The held request to `path`, once it has come."""
        lab.until(lambda: any(urlsplit(r.request.url).path == path for r in self.held), f"a held request to {path}")
        route = next(r for r in self.held if urlsplit(r.request.url).path == path)
        self.held.remove(route)
        return route


# --- the page -----------------------------------------------------------------------------------------------------------------


@dataclass
class Lab:
    page: Page
    api: Api
    errors: list[tuple[str, str]] = field(default_factory=list)        # (text, the resource's URL)
    csp: list[str] = field(default_factory=list)
    outside: list[str] = field(default_factory=list)

    def get(self, expression: str) -> Any:
        return self.page.evaluate(f"() => {expression}")

    def until(self, check: Callable[[], Any], what: str) -> None:
        """Wait, in real time (the page's clock may be paused), for `check`."""
        end = time.monotonic() + 10
        while not check():
            if time.monotonic() > end:
                raise AssertionError(f"not reached: {what}; hash {self.hash}; api {self.api.seen[-6:]}; errors {self.errors}")
            self.page.wait_for_timeout(25)

    @property
    def hash(self) -> str:
        return self.page.evaluate("() => location.hash")

    def state(self) -> str | None:
        return self.get("document.querySelector('.lab')?.dataset.state ?? null")

    def ready(self) -> None:
        self.until(lambda: self.state() == "ready", "Home with its snapshot")

    def go(self, route: str) -> None:
        self.page.evaluate("(route) => { location.hash = '#' + route; }", route)

    def at(self, want: str) -> None:
        self.until(lambda: self.hash == want, f"the route {want}")

    def calls(self, method: str) -> list[list[Any]]:
        return [call[1:] for call in self.get("window.__scene?.calls ?? []") if call[0] == method]

    def stopped_at(self, *stop: Any) -> None:
        self.until(lambda: self.calls("setStop")[-1:] == [list(stop)], f"setStop{stop}")

    def text(self, selector: str) -> str:
        return self.page.locator(selector).first.text_content() or ""

    def texts(self, selector: str) -> list[str]:
        return [one.text_content() or "" for one in self.page.locator(selector).all()]

    def clean(self, *missing: str) -> None:
        """No CSP violation, nothing outside the origin, and no console error but a failed load of an expected URL."""
        assert self.csp == [] and self.outside == []
        assert [(text, url) for text, url in self.errors
                if not (text.startswith(FAILED) and urlsplit(url).path.endswith(missing or ("\0",)))] == []


def make_lab(chromium: Browser, console: Console, local_init_data: str) -> Iterator[Callable[..., Lab]]:
    """`lab(api, route="", size=PHONE, theme="lab-night", scene=True, sdk=None, touch=False, clock=False, init=())`: the
    console at `route`, signed in from the launch fragment (or by `sdk`, a stub's source); `init` scripts run before the
    page's; `clock` installs Playwright's clock (running) before the page loads."""
    contexts = []

    def make(api: Api, route: str = "", *, size: tuple[int, int] = PHONE, theme: str = "lab-night", scene: bool = True,
             sdk: str | None = None, touch: bool = False, clock: bool = False, init: tuple[str, ...] = ()) -> Lab:
        console.appearance.update(mode="pinned", pinned=theme)
        context = chromium.new_context(viewport={"width": size[0], "height": size[1]}, has_touch=touch, timezone_id="UTC")
        contexts.append(context)
        page = context.new_page()
        page.set_default_timeout(10_000)
        out = Lab(page, api)

        def stop(r: Route) -> None:
            out.outside.append(r.request.url)
            r.abort()

        def stand_in(r: Route) -> None:
            r.fulfill(status=200, content_type=JS, body=VIEW.replace("NAME", VIEW_URL.match(r.request.url).group(1)))

        context.route(lambda url: not url.startswith((console.local + "/", "data:", "blob:", "about:")), stop)
        context.route(lambda url: (m := VIEW_URL.match(url)) is not None and m.group(1) not in OWN, stand_in)
        page.route(f"{console.local}/static/studio/scene/scene.js", lambda r: r.fulfill(
            status=200 if scene else 404, content_type=JS, body=SCENE if scene else ""))
        page.route(lambda url: url.startswith(console.local + "/api/") and _faked(urlsplit(url).path), api)
        page.on("console", lambda m: out.errors.append((m.text, m.location.get("url", ""))) if m.type == "error" else None)
        page.on("pageerror", lambda e: out.errors.append((f"uncaught: {e}", "")))
        page.expose_function("__cspViolation", lambda what: out.csp.append(what))
        page.add_init_script("document.addEventListener('securitypolicyviolation', "
                             "(e) => window.__cspViolation(`${e.violatedDirective} ${e.blockedURI}`));")
        if sdk is not None:
            page.add_init_script(sdk)
            page.add_init_script(SWIPES)
        for script in init:
            page.add_init_script(script)
        if clock:
            page.clock.install(time=T0)
        launch = "" if sdk is not None else f"tgWebAppData={quote(local_init_data, safe='')}&tgWebAppVersion=7.0"
        joint = "" if not launch or not route else "&" if "?" in route else "?"
        page.goto(f"{console.local}/#{route}{joint}{launch}")
        return out

    try:
        yield make
    finally:
        for context in contexts:
            context.close()


@pytest.fixture
def lab(chromium: Browser, console: Console, local_init_data: str) -> Iterator[Callable[..., Lab]]:
    yield from make_lab(chromium, console, local_init_data)


def touch(page: Page, starts: list[tuple[float, float]], ends: list[tuple[float, float]], steps: int = 4) -> None:
    """One touch gesture through CDP (Playwright's touchscreen taps only): the fingers go from `starts` to `ends`."""
    cdp = page.context.new_cdp_session(page)

    def points(at: list[tuple[float, float]]) -> list[dict[str, float]]:
        return [{"x": x, "y": y, "id": i} for i, (x, y) in enumerate(at)]

    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": points(starts)})
    for k in range(1, steps + 1):
        at = [(sx + (ex - sx) * k / steps, sy + (ey - sy) * k / steps) for (sx, sy), (ex, ey) in zip(starts, ends, strict=True)]
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": points(at)})
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    cdp.detach()


def shots(tmp_path: Path) -> Path:
    folder = Path(os.environ.get("DSA_SHOTS") or tmp_path)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


# --- layout, sizes and themes -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
@pytest.mark.parametrize("size", [PHONE, SMALL, WIDE], ids=["390x664", "360x640", "1280x800"])
def test_home_at_each_size_in_each_lab_theme(lab, tmp_path, size, theme):
    """S1's acceptance: Home at the phone WebView sizes and at 1280x800 in lab-night and lab-day, over the fake scene. The
    stage is the viewport less the top bar and the KPI strip (CONSOLE_DESIGN.md section 5.1); on the phone the floor rail's
    KPI strip is one line that fits the width; the sheet's peek is 112 px and there is no floor rail; at 1280 the LEVELS rail
    (272 px) with WAITING ON YOU and the CONTEXT panel (360 px) replace the Waiting tab (5.2). The quiet line is visually
    hidden over the scene. One createScene, at the building stop. No horizontal scroll, no CSP violation, no console error."""
    snap = snapshot()
    view = lab(Api(snap, home(waiting=(item(),), active=(card(),))), size=size, theme=theme, init=(levels_script(snap),))
    view.ready()
    page = view.page
    assert view.get("document.documentElement.dataset.theme") == theme
    assert view.calls("createScene") == [[".lab-canvas", "auto", False, True]]
    view.stopped_at("building", None)
    assert view.get("document.querySelector('.quiet').classList.contains('vh')") is True
    scroll, client = view.get("[document.documentElement.scrollWidth, document.documentElement.clientWidth]")
    assert client == size[0] and scroll <= client
    stage = page.locator(".lab-stage").bounding_box()
    assert page.locator("#kpi").is_visible() and page.locator("#live").is_visible()
    targets = (page.locator("#switch a").all() + (page.locator(".tabbar [role=tab]").all() if size[0] < 980 else [])
               + page.locator(".brand").all())                     # the live clock gives way, not the brand (R10)
    assert len(targets) == (4 if size[0] >= 980 else 7)
    brand, mark = page.locator(".brand").bounding_box(), page.locator(".brand-mark").bounding_box()
    assert mark["x"] + mark["width"] <= brand["x"] + brand["width"] + 0.5                   # the mark fits in its link
    assert [box for box in (one.bounding_box() for one in targets) if box["width"] < 44 or box["height"] < 44] == []  # section 8
    if size[0] < 980:
        sheet = page.locator(".lab-panel").bounding_box()
        assert round(sheet["height"]) == 112 and round(sheet["y"] + sheet["height"]) == size[1]
        assert round(stage["height"]) == size[1] - 88 and round(stage["y"] + stage["height"]) == size[1]
        keys = ("work", "wait", "stuck", "rest", "you", "spend")
        figures = [page.locator(f"#kpi [data-kpi={key}]").bounding_box() for key in keys]
        assert len({round(box["y"]) for box in figures}) == 1                                 # one line of figures
        assert max(box["x"] + box["width"] for box in figures) <= size[0]                     # and all of it in view
        assert page.locator(".floor-rail").count() == 0                                       # no floor rail at the phone
        assert page.locator(".lab-rail").is_hidden()
        assert page.locator(".tabbar button[data-tab=waiting]").is_visible()
    else:
        assert page.locator(".floor-rail").is_hidden()
        assert round(page.locator(".lab-rail").bounding_box()["width"]) == 272
        assert round(page.locator(".lab-panel").bounding_box()["width"]) == 360
        assert round(stage["height"]) == size[1] - 48
        assert view.texts(".rail-level b") == ["REVIEW", "PRESS", "BENCH", "STACKS", "DRAFTING", "LOBBY"]
        assert page.locator(".rail-waiting a.wait-card").count() == 1
        assert page.locator(".lab-panel .tabpanel[data-tab=waiting]").is_hidden()
        assert page.locator(".lab-panel .tabpanel[data-tab=runs]").is_visible()
        assert page.locator(".lab-panel .tabpanel[data-tab=activity]").is_visible()
    page.screenshot(path=str(shots(tmp_path) / f"home-{theme}-{size[0]}x{size[1]}.png"))
    view.clean()


def test_the_phone_peek_over_an_empty_tab_is_the_tab_bar_and_one_line(lab):
    """Below 980 px the peek over the Waiting tab's "Nothing is waiting for you" is the 44 px tab bar and one line, not 112 px."""
    view = lab(Api(snapshot(), home()), size=PHONE)
    view.ready()
    sheet = view.page.locator(".lab-panel").bounding_box()
    assert view.page.get_attribute(".lab-panel", "data-empty") == "true"
    assert round(sheet["height"]) == 78 and round(sheet["y"] + sheet["height"]) == PHONE[1]
    view.clean()


# --- section 6: where every number comes from --------------------------------------------------------------------------------


@pytest.mark.parametrize(("snap", "view_", "want"), [
    (("t2_ab_test", 1), home(waiting=(item(), item(id="b_01JAAAAAAAAAAAAAAAAAAAAAAA", object="questions", gate_kind=None))),
     {"work": "2", "wait": "2", "stuck": "0", "rest": "3", "you": "2", "spend": "$1.84 / $5.00 today"}),
    (("retry_then_fail", 0), home(today=4.1, warn=True),
     {"work": "0", "wait": "0", "stuck": "1", "rest": "6", "you": "0", "spend": "$4.10 / $5.00 today"}),
    (("t2_ab_test", 0), home(waiting=(item(),), today=0.4, cap=None),
     {"work": "0", "wait": "5", "stuck": "0", "rest": "2", "you": "1", "spend": "$0.40 today"}),
    (with_states(intake="working", planner="reviewing", researcher="queued", data_engineer="paused", analyst="done",
                 reporter="idle", critic="blocked"), home(),
     {"work": "2", "wait": "2", "stuck": "1", "rest": "2", "you": "0", "spend": "$1.84 / $5.00 today"}),
], ids=["t2-1", "retry-0", "t2-0-no-cap", "the-other-five-states"])
def test_the_kpi_strip_follows_section_6(lab, snap, view_, want):
    """CONSOLE_DESIGN.md section 6: WORK, WAIT, STUCK and REST count snapshot.agents[].state (their sum is 7); YOU is the
    length of HomeView.waiting (one per open gate or batch, so not the agents at the counter); $ today is SpendView's
    today_usd over cap_usd, amber when warn. Each value names its served field in its title. The last case holds the
    states the goldens' checkpoints here do not: working, reviewing, queued, paused and done."""
    view = lab(Api(snap if isinstance(snap, dict) else snapshot(*snap), view_))
    view.ready()
    got = {key: view.text(f"#kpi [data-kpi={key}] .num") for key in want}
    assert got == want
    assert sum(int(got[key]) for key in ("work", "wait", "stuck", "rest")) == 7
    titles = {key: view.page.get_attribute(f"#kpi [data-kpi={key}]", "title") for key in want}
    assert all("snapshot.agents[].state" in titles[key] for key in ("work", "wait", "stuck", "rest"))
    assert "HomeView.waiting" in titles["you"] and "SpendView.today_usd" in titles["spend"]
    assert (view.page.get_attribute("#kpi [data-kpi=spend]", "data-warn") == "true") is view_["spend"]["warn"]
    view.clean()


def test_a_waiting_card_and_a_runs_row_link_through_route_href(lab):
    """5.1's Waiting cards name the agent (the one whose activity holds the gate), the gate kind or Questions, the run tag,
    the title and the age, and deep-link to #/run/:id/gate/:gid; the Runs tab's RunCard rows to #/run/:id. Each href is
    routeHref's (section 30.6): a batch id holding "/", "?" and "#" reaches the gate view as one parameter, unchanged."""
    batch = "b/1?x=1#y"
    api = Api(snapshot(), home(waiting=(item(), item(id=batch, object="questions", gate_kind=None, title="Which metric?")),
                               active=(card(),)))
    view = lab(api)
    view.ready()
    page = view.page
    cards = page.locator(".tabpanel[data-tab=waiting] a.wait-card")
    assert [one.get_attribute("href") for one in cards.all()] == [f"#/run/{RUN}/gate/{GATE}",
                                                                  f"#/run/{RUN}/gate/b%2F1%3Fx%3D1%23y"]
    first = cards.first.text_content()
    assert all(part in first for part in ("Planner", "plan gate", " A ", "Plan: A/B test of the checkout button"))
    assert "Questions" in cards.nth(1).text_content()
    assert view.text(".tabbar button[data-tab=waiting]") == "Waiting 2"
    page.locator(".tabbar button[data-tab=runs]").click()
    assert page.locator(".tabpanel[data-tab=runs] a.run-row").get_attribute("href") == f"#/run/{RUN}"
    page.locator(".tabbar button[data-tab=waiting]").click()
    cards.nth(1).click()
    view.until(lambda: view.get("document.querySelector('#view [data-view]')?.dataset.view") == "gate", "the gate view")
    assert json.loads(view.get("document.querySelector('#view [data-view]').dataset.params")) == {"id": RUN, "gid": batch}
    view.clean()


# --- interaction: keys, gestures, toasts --------------------------------------------------------------------------------------


def test_the_keys_move_between_stops_and_never_create_a_second_scene(lab):
    """CONSOLE_DESIGN.md section 7: 0 the building, 1 to 6 the levels from the lobby up, the arrows between agents in
    catalogue order (the focused one is named on the stage), Enter its stop, Esc back. Each stop is setStop on the one
    scene: one createScene for the whole walk (section 30.3's 6.3)."""
    view = lab(Api(), size=WIDE)
    view.ready()
    page = view.page
    for key, route, stop in [("4", "#/studio/floor/bench", ("floor", "bench")),
                             ("6", "#/studio/floor/review", ("floor", "review")),
                             ("1", "#/studio/floor/lobby", ("floor", "lobby")), ("0", "#/", ("building", None))]:
        page.keyboard.press(key)
        view.at(route)
        view.stopped_at(*stop)
    page.keyboard.press("ArrowRight")
    assert view.text(".agent-focus") == "Intake · idle"
    page.keyboard.press("ArrowRight")
    assert view.text(".agent-focus") == "Planner · waiting_owner: Gate"
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowLeft")                                       # catalogue order wraps: intake, then critic
    assert view.text(".agent-focus").startswith("Critic · ")
    page.keyboard.press("Enter")
    view.at("#/studio/agent/critic")
    view.stopped_at("agent", "critic")
    assert view.text(".agent-focus").startswith("Critic · ")
    page.keyboard.press("Escape")
    view.at("#/")
    view.stopped_at("building", None)
    assert view.get("window.__scene.created") == 1 and view.calls("dispose") == []
    assert [call[0] for call in view.calls("setStop")] == ["building", "floor", "floor", "floor", "building", "agent", "building"]
    view.clean("studio/ui/cards.js")


# a floor move's chip: its parts, its box and the stage's, and its animation's keyframes
CHIP = """() => {
  const chip = document.querySelector(".lab-stage .move-toast");
  if (!chip) return null;
  const [pip, name, arrow, badge, level] = chip.children;
  const box = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
  const [a] = chip.getAnimations();
  return { count: document.querySelectorAll(".move-toast").length, hidden: chip.getAttribute("aria-hidden"),
    pip: [pip.className, pip.style.background], name: name.textContent, arrow: arrow.dataset.glyph ?? null,
    svg: Boolean(chip.querySelector("svg")), badge: [badge.textContent, badge.style.background], level: level.textContent,
    box: box(chip), stage: box(document.querySelector(".lab-stage")),
    frames: a ? a.effect.getKeyframes().map((k) => [Math.round(k.computedOffset * 10000) / 10000, Number(k.opacity),
      k.transform]) : [],
    duration: a ? a.effect.getTiming().duration : null };
}"""


@pytest.mark.parametrize("reduced", [False, True])
def test_a_floor_move_shows_one_chip_at_a_time_above_the_sheet_and_is_not_announced(lab, reduced):
    """4.7 as the art brief's section 7 draws it: the scene's onEvent floor moves become a chip bottom-centre above the sheet
    (the bottom occlusion) with the agent's pip and name, the kit's arrow-right, the level's badge and name; 2.4 s, one at a
    time, visual only (aria-hidden, nothing in the live region nor the kit's toasts). Under reduced motion only a 140 ms fade
    in and out; otherwise a 300 ms rise."""
    view = lab(Api(), size=PHONE)
    if reduced:
        view.page.emulate_media(reduced_motion="reduce")
    view.ready()
    page = view.page
    page.evaluate("() => window.__sceneEvent({ kind: 'floor_move', agent: 'critic', from: 'review', to: 'bench' })")
    page.wait_for_timeout(400)                                               # past the rise: the box at rest
    seen = page.evaluate(CHIP)
    assert (seen["count"], seen["hidden"], seen["name"], seen["arrow"], seen["svg"], seen["level"]) == (
        1, "true", "Critic", "arrow-right", True, "BENCH"), seen
    assert seen["pip"] == ["move-pip", "var(--c7)"] and seen["badge"] == ["+3", "var(--lv-3, var(--ink))"], seen
    bottom, _ = view.calls("setOcclusion")[-1]
    (left, _, right, low), (s_left, _, s_right, s_low) = seen["box"], seen["stage"]
    assert abs((left + right) / 2 - (s_left + s_right) / 2) <= 1 and low <= s_low - bottom - 7.5, (seen, bottom)
    edge = 140 / 2400 if reduced else 300 / 2400
    rise = "none" if reduced else "translateY(8px)"
    assert seen["duration"] == 2400 and seen["frames"] == [[0, 0, rise], [round(edge, 4), 1, "none"],
                                                           [round(1 - edge, 4), 1, "none"], [1, 0, "none"]], seen
    page.evaluate("() => window.__sceneEvent({ kind: 'floor_move', agent: 'analyst', from: 'bench', to: 'stacks' })")
    seen = page.evaluate(CHIP)
    assert (seen["count"], seen["name"], seen["badge"][0], seen["level"]) == (1, "Analyst", "+2", "STACKS"), seen
    assert view.text(".announce") == "" and page.locator(".toasts .toast").count() == 0
    page.wait_for_timeout(2600)
    assert page.evaluate(CHIP) is None                                       # gone after its 2.4 s
    view.clean()


def test_the_lab_is_quiet_with_no_run_in_scope_and_every_agent_idle(lab):
    """4.3: the caption "The lab is quiet" shows only with no run in scope and every agent idle: not with busy agents,
    and not with every agent idle while a run is in scope (between two steps)."""
    view = lab(Api(quiet(), home()), size=WIDE)
    view.ready()
    assert view.page.locator(".quiet").is_visible() and view.text(".quiet") == "The lab is quiet"
    busy = lab(Api(snapshot("t2_ab_test", 1), home()), size=WIDE)
    busy.ready()
    assert busy.page.locator(".quiet").is_hidden()
    between = lab(Api(quiet(runs=snapshot()["runs"]), home()), size=WIDE)
    between.ready()
    assert between.page.locator(".quiet").is_hidden()
    view.clean()
    busy.clean()
    between.clean()


def test_the_stage_gestures_navigate_and_vertical_swipes_are_off_while_it_is_mounted(lab, telegram_stub, telegram_init_data):
    """Section 7: a tap reaches the scene's hit test, whose onPick opens that stop (a level: its floor; an agent: its stop);
    two fingers coming together go up one stop; a double tap goes to the building; at a floor stop a vertical flick of
    48 px goes to the next level (up the building for a flick up). While the stage is mounted the client's vertical swipes
    are off (Bot API 7.7, a stub SDK), and on again once it is left."""
    view = lab(Api(), sdk=telegram_stub(telegram_init_data, version="7.7"), touch=True)
    view.ready()
    page = view.page
    box = page.locator(".lab-canvas").bounding_box()
    x, y = box["x"] + box["width"] / 2 - 40, box["y"] + 180

    def swipes() -> list[str]:
        return [call[0] for call in view.get("window.__sdk.calls") if call[0].endswith("VerticalSwipes")]

    assert swipes() == ["disableVerticalSwipes"]
    page.evaluate("() => { window.__hit = { kind: 'level', id: 'bench' }; }")
    page.touchscreen.tap(x, y)
    view.at("#/studio/floor/bench")
    view.stopped_at("floor", "bench")
    page.evaluate("() => { window.__hit = null; }")
    touch(page, [(x, y + 40)], [(x, y - 40)])                              # a flick up: the level above
    view.at("#/studio/floor/press")
    view.stopped_at("floor", "press")
    touch(page, [(x, y - 40)], [(x, y + 40)])                              # a flick down: the level below
    view.at("#/studio/floor/bench")
    view.stopped_at("floor", "bench")
    touch(page, [(x, y + 10)], [(x, y + 30)])                              # 20 px: no flick, and not a tap
    page.wait_for_timeout(150)
    assert view.hash == "#/studio/floor/bench"
    touch(page, [(x - 60, y), (x + 60, y)], [(x - 15, y), (x + 15, y)])     # together: up one stop
    view.at("#/")
    view.stopped_at("building", None)
    page.evaluate("() => { window.__hit = { kind: 'agent', id: 'analyst' }; }")
    page.touchscreen.tap(x, y)
    view.at("#/studio/agent/analyst")
    view.stopped_at("agent", "analyst")
    page.evaluate("() => { window.__hit = null; }")
    touch(page, [(x - 60, y), (x + 60, y)], [(x - 15, y), (x + 15, y)])     # the agent's floor
    view.at("#/studio/floor/bench")
    view.stopped_at("floor", "bench")
    page.touchscreen.tap(x, y)
    page.touchscreen.tap(x, y)
    view.at("#/")
    view.stopped_at("building", None)
    assert view.get("window.__scene.created") == 1
    view.go("/runs")
    view.until(lambda: swipes()[-1:] == ["enableVerticalSwipes"], "vertical swipes on again")
    view.clean("studio/ui/cards.js")


# --- zoom: the view transform's Home side (the lead's zoom contract, M7 section 30.4 as extended) ----------------------------


def zoom_view(lab, route="", **options):
    view = lab(Api(), route, **options)
    view.ready()
    box = view.page.locator(".lab-canvas").bounding_box()
    return view, box


def set_scale(view, scale: float) -> None:
    view.page.evaluate("(scale) => { window.__zoom.scale = scale; }", scale)


def test_a_pinch_out_zooms_about_the_fingers_midpoint_and_a_pinch_in_at_zoom_goes_no_stop_up(lab):
    """Two fingers apart: continuous setZoom(s0 * spread / spread0, midpoint in stage px). Closing a pinch that began zoomed
    in is a zoom out, not "up one stop" (that rule is for a pinch that began at scale 1)."""
    view, box = zoom_view(lab, "/studio/floor/bench", touch=True)
    x, y = box["x"] + box["width"] / 2, box["y"] + 180
    touch(view.page, [(x - 60, y), (x + 60, y)], [(x - 120, y), (x + 120, y)])
    last = view.calls("setZoom")[-1]
    assert last[0] == pytest.approx(2, abs=0.01) and last[1] == pytest.approx(x - box["x"], abs=1)
    assert last[2] == pytest.approx(y - box["y"], abs=1)
    assert len(view.calls("setZoom")) >= 4 and view.hash == "#/studio/floor/bench"
    set_scale(view, 2)
    view.page.evaluate("() => { window.__scene.calls.length = 0; }")
    touch(view.page, [(x - 120, y), (x + 120, y)], [(x - 60, y), (x + 60, y)])
    assert view.calls("setZoom")[-1][0] == pytest.approx(1, abs=0.01)         # 2 * 120 / 240
    view.page.wait_for_timeout(150)
    assert view.hash == "#/studio/floor/bench" and view.calls("panBy") == []


def test_a_one_finger_drag_pans_only_when_zoomed_and_is_then_no_tap_no_double_tap_and_no_flick(lab):
    view, box = zoom_view(lab, "/studio/floor/bench")
    page = view.page
    x, y = box["x"] + box["width"] / 2, box["y"] + 200
    page.evaluate("() => { window.__hit = { kind: 'level', id: 'press' }; }")      # the fake picks on pointerup as S3's does
    set_scale(view, 2)
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, y - 90, steps=3)                                       # 90 px up: a flick at scale 1, and a pick (dx < 8)
    page.mouse.up()
    pans = view.calls("panBy")
    assert pans and sum(p[0] for p in pans) == pytest.approx(0) and sum(p[1] for p in pans) == pytest.approx(-90)
    page.wait_for_timeout(150)
    assert view.hash == "#/studio/floor/bench"                                # no flick, and the pointerup was not a pick
    for _ in range(2):                                                        # two short drags are not a double tap
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + 20, y, steps=2)
        page.mouse.up()
    page.wait_for_timeout(150)
    assert view.hash == "#/studio/floor/bench" and view.calls("setZoom") == []
    set_scale(view, 1)
    page.evaluate("() => { window.__scene.calls.length = 0; window.__hit = null; }")
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 30, y + 20, steps=3)
    page.mouse.up()
    assert view.calls("panBy") == []                                          # at scale 1 nothing is a pan


def test_a_mouse_drag_released_outside_the_stage_stops_panning(lab):
    view, box = zoom_view(lab, "/studio/floor/bench")
    page = view.page
    x, y = box["x"] + box["width"] / 2, box["y"] + 200
    set_scale(view, 2)
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, y - 40, steps=2)
    page.mouse.move(x, box["y"] - 20, steps=2)
    page.mouse.up()                                                           # released above the stage: no pointerup there
    page.evaluate("() => { window.__scene.calls.length = 0; }")
    page.mouse.move(x, y, steps=4)                                            # back over the stage, no button held
    assert view.calls("panBy") == []


def test_the_wheel_zooms_about_the_cursor_and_is_prevented_with_or_without_ctrl(lab):
    view, box = zoom_view(lab)
    page = view.page
    page.evaluate("() => addEventListener('wheel', (e) => { (window.__wheel ??= []).push(e.defaultPrevented); })")
    x, y = box["x"] + 100, box["y"] + 150
    page.mouse.move(x, y)
    page.mouse.wheel(0, -100)
    view.until(lambda: len(view.calls("setZoom")) == 1, "the wheel's setZoom")
    call = view.calls("setZoom")[0]
    assert call[0] == pytest.approx(math.exp(0.2), abs=1e-6) and call[1:] == [pytest.approx(100), pytest.approx(150)]
    page.keyboard.down("Control")
    page.mouse.wheel(0, 100)
    page.keyboard.up("Control")
    view.until(lambda: len(view.calls("setZoom")) == 2, "the ctrl wheel's setZoom")
    assert view.calls("setZoom")[1][0] == pytest.approx(1, abs=1e-6)          # exp(0.2) * exp(-0.2), from the scene's own scale
    view.until(lambda: len(view.get("window.__wheel")) == 2, "both wheels seen")
    assert view.get("window.__wheel") == [True, True]


@pytest.mark.parametrize("size", [PHONE, WIDE], ids=["390x664", "1280x800"])
def test_the_zoom_control_has_three_44_px_buttons_that_step_about_the_centre(lab, size):
    view, box = zoom_view(lab, size=size)
    page = view.page
    names = ["Zoom in", "Zoom out", "Reset zoom"]
    buttons = [page.get_by_role("button", name=name, exact=True) for name in names]
    boxes = [b.bounding_box() for b in buttons]
    stage = page.locator(".lab-stage").bounding_box()
    assert all(b["width"] >= 44 and b["height"] >= 44 for b in boxes), boxes
    assert page.locator(".zoom-btn svg").count() == 3                          # the kit's icons rendered
    assert all(b["x"] + b["width"] <= stage["x"] + stage["width"] + 0.5 and b["y"] >= stage["y"] for b in boxes)
    assert all(b["x"] > stage["x"] + stage["width"] / 2 and b["y"] < stage["y"] + stage["height"] / 3 for b in boxes)  # top right
    centre =[pytest.approx(box["width"] / 2), pytest.approx(box["height"] / 2)]
    buttons[0].click()
    assert view.calls("setZoom")[-1] == [1.5, *centre]
    set_scale(view, 3)
    buttons[1].click()
    assert view.calls("setZoom")[-1] == [2, *centre]
    buttons[2].click()
    assert view.calls("setZoom")[-1][0] == 1
    assert view.hash == "#/"


def test_the_keys_plus_equals_minus_zoom_about_the_centre_and_zero_goes_to_the_building_and_resets(lab):
    view, box = zoom_view(lab, "/studio/floor/bench")
    page = view.page
    centre = [pytest.approx(box["width"] / 2), pytest.approx(box["height"] / 2)]
    page.keyboard.press("Shift+Equal")                                          # "+"
    assert view.calls("setZoom")[-1] == [1.5, *centre]
    page.keyboard.press("Equal")                                                # "=" (the scene's own scale is now 1.5)
    assert view.calls("setZoom")[-1] == [2.25, *centre]
    page.keyboard.press("Minus")
    assert view.calls("setZoom")[-1] == [1.5, *centre]
    page.keyboard.press("Digit0")
    view.at("#/")
    assert view.calls("setZoom")[-1][0] == 1                                    # reset, and the stop moved to the building
    set_scale(view, 2)                                                          # at the building already: "0" still resets
    page.keyboard.press("Digit0")
    assert view.calls("setZoom")[-1][0] == 1 and view.hash == "#/"
    view.clean("studio/ui/cards.js")


def test_a_double_tap_resets_a_zoomed_view_and_otherwise_goes_to_the_building(lab):
    view, box = zoom_view(lab, "/studio/floor/bench", touch=True)
    x, y = box["x"] + box["width"] / 2 - 40, box["y"] + 180
    set_scale(view, 2.5)
    view.page.touchscreen.tap(x, y)
    view.page.touchscreen.tap(x, y)
    view.until(lambda: view.calls("setZoom") != [], "the double tap's reset")
    assert view.calls("setZoom")[-1] == [1, pytest.approx(x - box["x"], abs=1), pytest.approx(y - box["y"], abs=1)]
    view.page.wait_for_timeout(150)
    assert view.hash == "#/studio/floor/bench"
    view.page.touchscreen.tap(x, y)
    view.page.touchscreen.tap(x, y)
    view.at("#/")


@pytest.mark.parametrize("method", ["wheel", "button", "key", "pinch"])
def test_a_zoom_past_2_5_at_the_building_enters_the_floor_under_its_centre_whatever_the_method(lab, method):
    """The owner, 2026-11-20: at the building stop a zoom that would pass 2.5x (the wheel, the Zoom in button, the + key, a
    pinch spread) enters the floor stop of the level the scene draws under the zoom's centre (scene.levelAt at the cursor,
    the fingers' midpoint, the stage's centre for the button and the key): the route changes and setStop glides there; the
    lens is never set past 2.5x on the way."""
    view, box = zoom_view(lab, size=PHONE if method == "pinch" else WIDE, touch=method == "pinch")
    page = view.page
    page.evaluate("() => { window.__levelAt = 'stacks'; }")
    set_scale(view, 2)
    x, y = box["x"] + 150, box["y"] + 200
    centre = [x - box["x"], y - box["y"]]
    if method == "wheel":
        page.mouse.move(x, y)
        page.mouse.wheel(0, -200)                                             # 2 * exp(0.4) = 2.98
    elif method == "button":
        page.get_by_role("button", name="Zoom in", exact=True).click()       # 2 * 1.5 = 3
        centre = [box["width"] / 2, box["height"] / 2]
    elif method == "key":
        page.keyboard.press("Shift+Equal")
        centre = [box["width"] / 2, box["height"] / 2]
    else:
        touch(page, [(x - 60, y), (x + 60, y)], [(x - 120, y), (x + 120, y)])  # 2.5 at the first step, 3 at the second
    view.at("#/studio/floor/stacks")
    view.stopped_at("floor", "stacks")
    near = 10 if method == "pinch" else 1                                    # the midpoint as one finger's move is seen
    assert view.calls("levelAt")[0] == [pytest.approx(centre[0], abs=near), pytest.approx(centre[1], abs=near)]
    assert all(call[0] <= 2.5 for call in view.calls("setZoom")), view.calls("setZoom")
    view.clean("studio/ui/cards.js")


def test_a_zoom_out_from_past_2_5_at_the_building_stays_at_the_building(lab):
    """Only a zoom in enters a floor: from 4x (reached over the street, with no level there) a wheel out over a level that
    still ends past 2.5x zooms out and asks for no level."""
    view, box = zoom_view(lab, size=WIDE)
    page = view.page
    page.evaluate("() => { window.__levelAt = 'stacks'; }")
    set_scale(view, 4)
    page.mouse.move(box["x"] + 150, box["y"] + 200)
    page.mouse.wheel(0, 100)                                                  # 4 * exp(-0.2) = 3.27
    view.until(lambda: view.calls("setZoom") != [], "the wheel's setZoom")
    assert view.calls("setZoom")[-1][0] == pytest.approx(4 * math.exp(-0.2))
    page.wait_for_timeout(150)
    assert view.hash == "#/" and view.calls("levelAt") == []
    view.clean()


def test_with_no_level_under_its_centre_or_at_a_floor_stop_a_zoom_past_2_5_zooms(lab):
    """No level drawn under the centre (levelAt null): the building zooms on, clamped by the scene as before. At a floor
    stop a zoom never changes the stop and asks for no level."""
    view, box = zoom_view(lab, size=WIDE)
    page = view.page
    set_scale(view, 2)
    page.mouse.move(box["x"] + 20, box["y"] + 20)
    page.mouse.wheel(0, -200)
    view.until(lambda: view.calls("setZoom") != [], "the wheel's setZoom")
    assert view.calls("setZoom")[-1][0] == pytest.approx(2 * math.exp(0.4)) and view.hash == "#/"
    assert len(view.calls("levelAt")) == 1
    floor_view, floor_box = zoom_view(lab, "/studio/floor/bench", size=WIDE)
    floor_view.page.evaluate("() => { window.__levelAt = 'stacks'; }")
    set_scale(floor_view, 2)
    floor_view.page.mouse.move(floor_box["x"] + 150, floor_box["y"] + 200)
    floor_view.page.mouse.wheel(0, -200)
    floor_view.until(lambda: floor_view.calls("setZoom") != [], "the wheel's setZoom")
    assert floor_view.calls("setZoom")[-1][0] == pytest.approx(2 * math.exp(0.4))
    floor_view.page.wait_for_timeout(150)
    assert floor_view.hash == "#/studio/floor/bench" and floor_view.calls("levelAt") == []
    view.clean()
    floor_view.clean("studio/ui/cards.js")


@pytest.mark.parametrize(("size", "inset"), [(PHONE, True), (SMALL, True), (WIDE, False)], ids=["390x664", "360x640", "1280x800"])
def test_the_scene_is_told_the_sheet_and_no_right_inset(lab, size, inset):
    view, _ = zoom_view(lab, size=size)
    page = view.page
    bottom, right = view.calls("setOcclusion")[-1]
    if not inset:
        assert (bottom, right) == (0, 0)
        return
    # L1 (the a11y pass's OCCLUSION_PENDING): the local page's #main-action floats over the stage above the sheet's 112 px
    # peek, so the bottom occlusion is the larger of the sheet and the band from the button's top to the stage's bottom
    # (the stage measured with the button there: the button takes 40 px of the column)
    view.until(lambda: page.locator("#main-action").count() == 1, "the local MainButton")
    stage = page.locator(".lab-stage").bounding_box()
    button = page.locator("#main-action").bounding_box()
    band = max(112, stage["y"] + stage["height"] - button["y"])
    view.until(lambda: abs(view.calls("setOcclusion")[-1][0] - band) <= 1, "the occlusion with the button")
    bottom, right = view.calls("setOcclusion")[-1]
    assert bottom > 112, (bottom, button, stage)
    assert right == 0                                                          # no floor rail to keep clear of


@pytest.mark.parametrize("route", ["/runs", f"/run/{RUN}"])
def test_the_wide_main_button_rule_is_home_only(lab, route):
    api = Api()
    api.details[RUN] = detail(waiting=[item()])                                  # the Run page's "Review gate" button
    view = lab(api, route, size=WIDE)
    page = view.page
    button = page.locator("#main-action")
    view.until(lambda: button.count() == 1, "the local MainButton")
    view.until(lambda: page.locator("#main").bounding_box() is not None, "the main column")
    box = button.bounding_box()
    assert box["x"] == pytest.approx(24, abs=1) and box["width"] == pytest.approx(1232, abs=2)  # the whole content


def test_the_zoom_row_is_clear_of_the_strips_and_hidden_without_a_scene_or_over_the_roster(lab):
    view = lab(Api(snapshot(banners=["A long banner name to wrap", "Another long banner name to wrap"])))
    view.ready()
    page = view.page
    zoom = page.locator(".zoom-ctl").bounding_box()
    for strip in page.locator(".strip").all():
        box = strip.bounding_box()
        assert box["x"] + box["width"] <= zoom["x"] + 0.5 or box["y"] + box["height"] <= zoom["y"]
    for route, scene in (("", False), ("/?view=roster", True)):
        gone = lab(Api(), route, scene=scene)
        gone.ready()
        assert not gone.page.locator(".zoom-ctl").is_visible()


@pytest.mark.parametrize("width", [360, 390, 430, 620, 979])
def test_the_wordmark_is_never_cut_and_never_overlaps_its_neighbours(lab, width):
    view, _ = zoom_view(lab, size=(width, 664))
    page = view.page
    mark = page.locator(".wordmark").bounding_box()
    if mark["width"] > 2:                                                        # else it is clipped to a pixel: the mark alone
        brand = page.locator(".brand").bounding_box()
        assert mark["x"] + mark["width"] <= brand["x"] + brand["width"] + 0.5
        for neighbour in ("#live", ".bar-tools"):
            box = page.locator(neighbour).bounding_box()
            if box and box["width"] > 2:
                assert mark["x"] + mark["width"] <= box["x"] + 0.5, (neighbour, mark, box)
    else:
        assert width < 620
    assert page.locator(".brand").get_attribute("href") == "#/"
    assert page.locator(".brand-mark").get_attribute("alt") == "Intellix"
    brand, mark = page.locator(".brand").bounding_box(), page.locator(".brand-mark").bounding_box()
    assert mark["x"] + mark["width"] <= brand["x"] + brand["width"] + 0.5
    assert view.get("document.documentElement.scrollWidth") <= width


@pytest.mark.parametrize("size", [WIDE, (980, 700)], ids=["1280x800", "980x700"])
def test_the_main_button_sits_in_the_stage_column_never_under_a_rail_or_panel(lab, size):
    view = lab(Api(home_view=home(waiting=(item(),))), size=size)
    view.ready()
    page = view.page
    button = page.locator("#main-action")
    view.until(lambda: button.count() == 1, "the local MainButton")
    box, rail, panel = button.bounding_box(), page.locator(".lab-rail").bounding_box(), page.locator(".lab-panel").bounding_box()
    assert box["x"] >= rail["x"] + rail["width"] and box["x"] + box["width"] <= panel["x"]


def test_on_the_phone_the_main_button_stays_above_the_sheet(lab):
    view = lab(Api(home_view=home(waiting=(item(),))))
    view.ready()
    button = view.page.locator("#main-action")
    view.until(lambda: button.count() == 1, "the local MainButton")
    assert button.bounding_box()["y"] + button.bounding_box()["height"] <= view.page.locator(".lab-panel").bounding_box()["y"]


# --- MainButton (CONSOLE_DESIGN.md section 5.3) ------------------------------------------------------------------------------


@pytest.mark.parametrize(("snap", "waiting", "route", "text", "lands"), [
    (0, (item(),), "", "Review plan gate · A", f"#/run/{RUN}/gate/{GATE}"),
    (0, (item(id="b_01JAAAAAAAAAAAAAAAAAAAAAAA", object="questions", gate_kind=None),), "", "Answer questions · A",
     f"#/run/{RUN}/gate/b_01JAAAAAAAAAAAAAAAAAAAAAAA"),
    (3, (), "", "Open run · A", f"#/run/{RUN}"),                          # a delivery in this session
    (1, (), "", "New request", "#/new"),
    (0, (item(),), "/studio/floor/bench", "Review plan gate · A", f"#/run/{RUN}/gate/{GATE}"),
    (0, (), "/studio/agent/planner", "Review gate", f"#/run/{RUN}/gate/{GATE}"),     # the agent waits on its gate
    (1, (), "/studio/agent/analyst", "New request", "#/new"),               # else as Home
    (0, (item(), item(id="b_01JAAAAAAAAAAAAAAAAAAAAAAA", object="questions", gate_kind=None,
                      opened_at="2026-11-18T09:00:30Z")), "", "Review plan gate · A", f"#/run/{RUN}/gate/{GATE}"),  # the oldest
    (3, (item(),), "", "Review plan gate · A", f"#/run/{RUN}/gate/{GATE}"),     # a waiting item before a delivery
    (asking(), (), "/studio/agent/planner", "New request", "#/new"),       # waiting on questions: no gate, as Home
], ids=["gate", "questions", "delivered", "new", "floor", "agent-gate", "agent-else", "oldest", "gate-before-delivery",
        "agent-questions"])
def test_the_main_button_follows_section_5_3(lab, snap, waiting, route, text, lands):
    """The oldest waiting item's gate; else, after a delivery in this session, its run; else New request. At the agent
    stop "Review gate" when the agent waits for the owner on a gate, else as Home. On the local page it is the one page
    button (section 6.1); its tap navigates and approves nothing (AGENT_STUDIO.md:31)."""
    api = Api(snap if isinstance(snap, dict) else snapshot("t2_ab_test", snap), home(waiting=waiting))
    api.details[RUN] = detail()
    view = lab(api, route)
    view.ready()
    button = view.page.locator("#main-action")
    view.until(lambda: button.count() == 1 and button.text_content() == text, f"the MainButton {text}")
    button.click()
    view.at(lands)
    view.clean("studio/ui/cards.js")


# --- the named states ---------------------------------------------------------------------------------------------------------


def test_without_the_scene_the_stage_names_it_and_the_kpis_sheet_and_library_work(lab):
    """Section 30.3's 6.5: when ../scene/scene.js cannot be imported the stage shows "The studio scene is not available
    yet" with a link to ?view=list; the KPI strip, the sheet (its tabs and detents) and the Library work."""
    view = lab(Api(snapshot(), home(waiting=(item(),), active=(card(),))), scene=False)
    view.ready()
    page = view.page
    state = page.locator(".stage-state")
    assert NO_SCENE in state.text_content()
    assert state.locator("a").get_attribute("href") == "#/?view=list"
    assert view.text("#kpi [data-kpi=wait] .num") == "5" and view.text("#kpi [data-kpi=you] .num") == "1"
    assert page.locator(".tabpanel[data-tab=waiting] a.wait-card").count() == 1
    page.locator(".tabbar button[data-tab=activity]").click()
    sheet = page.locator(".lab-panel")
    assert sheet.get_attribute("data-tab") == "activity" and sheet.get_attribute("data-detent") == "half"
    assert page.locator(".tabpanel[data-tab=activity]").is_visible()
    page.locator(".sheet-handle").click()
    assert sheet.get_attribute("data-detent") == "full"
    page.locator(".sheet-handle").click()
    assert sheet.get_attribute("data-detent") == "peek" and round(sheet.bounding_box()["height"]) == 78   # Activity is empty
    assert view.get("document.getElementById('studio-foot')") is None                  # no scene: nothing reported
    page.locator("#library-button").click()
    page.locator("#library a[data-route=runs]").click()
    view.at("#/runs")
    view.until(lambda: page.locator(".runs-page").count() == 1, "the Runs screen")
    view.clean("studio/scene/scene.js")


def test_a_hostile_title_or_note_creates_no_element(lab):
    """Section 1.4: every text of the snapshot and of HomeView reaches the page through textContent."""
    snap = snapshot("t2_ab_test", 3)
    snap["banners"] = [EVIL]
    snap["runs"][0]["title"] = EVIL
    snap["transients"][0]["label"] = EVIL
    planner = presence(snap, "planner")
    planner["activities"] = [{**planner["activities"][0], "title": EVIL, "note": EVIL}] if planner["activities"] else [
        {"run_id": RUN, "run_tag": "A", "step_id": None, "title": EVIL, "state": "working", "since": snap["at"], "note": EVIL}]
    planner["state"] = planner["activities"][0]["state"]
    snap["agents"] = [planner if one["agent"] == "planner" else one for one in snap["agents"]]
    health = ({"name": "api", "state": "down", "age_s": 3.0, "detail": EVIL},)
    view = lab(Api(StudioSnapshot.model_validate(snap).model_dump(mode="json"),
                   home(waiting=(item(title=EVIL),), active=(card(title=EVIL),), health=health)), "/studio/agent/planner",
               size=WIDE)
    view.ready()
    assert view.get("document.querySelectorAll('#view img, #kpi img').length") == 0
    assert view.get("window.__pwned ?? null") is None
    shown = view.page.locator("#view").text_content()
    assert shown.count(EVIL) >= 5                       # the strip, the focus line, the waiting card, the run row, health
    view.clean("studio/ui/cards.js")


def test_home_loading_then_ready(lab):
    """Loading: until the studio's first read answers, Home is painted (the stage mounted, the sheet from HomeView) with
    data-state "loading" and no agent counts; then the snapshot fills it."""
    api = Api(snapshot(), home(waiting=(item(),)))
    api.studio = "hold"
    view = lab(api)
    view.until(lambda: view.state() == "loading" and view.calls("setStop") == [["building", None]], "Home loading")
    assert view.page.locator("#kpi [data-kpi=work]").count() == 0
    view.until(lambda: view.text("#kpi [data-kpi=you] .num") == "1", "HomeView's YOU")
    api.take(view, STUDIO).fulfill(status=200, content_type="application/json", body=json.dumps(api.snapshot))
    view.ready()
    assert view.text("#kpi [data-kpi=wait] .num") == "5"
    view.clean()


def test_home_empty(lab):
    """Empty: nothing waiting, no run, nothing moved: each panel says so, the lab is quiet, the MainButton is New request."""
    view = lab(Api(quiet(), home()), size=WIDE)
    view.ready()
    assert view.text(".rail-waiting") == "Nothing is waiting for you"
    assert "No active runs" in view.text(".tabpanel[data-tab=runs]")
    assert "Nothing has moved since you opened" in view.text(".tabpanel[data-tab=activity]")
    assert view.page.locator(".quiet").is_visible() and view.text("#main-action") == "New request"
    assert view.text("#kpi [data-kpi=rest] .num") == "7"
    view.clean()


def test_home_degraded_names_every_degradation_as_a_strip(lab):
    """4.8: a stale stream (here: refused once, then reconnecting) turns the live dot amber and shows "Live view paused,
    reconnecting · last update <snapshot.at>"; each snapshot.banners name and the scene's .degraded is a named strip."""
    api = Api(snapshot("noetrix_degraded", 1), home())
    api.streams[STUDIO_STREAM] = deque([(503, "unavailable", "the studio stream is down")])
    view = lab(api, size=WIDE, init=("window.__sceneDegraded = 'studio_webgl_unavailable';",))
    view.ready()
    names = "() => [...document.querySelectorAll('.lab-strips .strip')].map((s) => s.dataset.name)"
    view.until(lambda: view.page.evaluate(names) == ["reconnecting", "no_vault_evidence", "studio_webgl_unavailable"],
               "the three strips")
    assert view.texts(".lab-strips .strip")[0] == "Live view paused, reconnecting · last update 09:00:21"
    assert view.page.get_attribute("#live", "data-state") == "stale"
    view.until(lambda: [True] in view.calls("setStale"), "setStale(true)")
    view.clean(STUDIO_STREAM)


def test_home_error_shows_each_failed_read_with_a_retry(lab):
    """Error: a refused studio read is the stage's problem panel, a refused Home read the sheet's; each has "Try again",
    and the rest of Home keeps working meanwhile."""
    api = Api(snapshot(), home(waiting=(item(),)))
    api.studio = (500, "internal", "the studio hit an error")
    view = lab(api, size=WIDE)
    view.until(lambda: view.state() == "error", "the studio's error")
    panel = view.page.locator(".stage-state [data-panel=problem]")
    assert panel.get_attribute("data-code") == "internal" and "the studio hit an error" in panel.text_content()
    assert view.page.locator(".rail-waiting a.wait-card").count() == 1                     # HomeView still shows
    api.studio = None
    panel.get_by_role("button", name="Try again").click()
    view.ready()
    assert view.page.locator(".stage-state [data-panel=problem]").count() == 0
    view.clean(STUDIO)
    broken = Api(snapshot(), home(waiting=(item(),)))
    broken.home_refusal = (500, "internal", "home hit an error")
    other = lab(broken, size=WIDE)
    other.ready()
    other.until(lambda: other.page.locator(".rail-waiting [data-panel=problem]").count() == 1, "Home's error")
    broken.home_refusal = None
    other.page.locator(".rail-waiting [data-panel=problem]").get_by_role("button", name="Try again").click()
    other.until(lambda: other.page.locator(".rail-waiting a.wait-card").count() == 1, "Home again")
    other.clean(HOME)


@pytest.mark.parametrize("mode", ["list", "roster"])
def test_a_refused_studio_read_is_a_retry_on_top_of_the_list_and_the_roster(lab, mode):
    """A3: the List's and the Roster's box (.lab-mode) covers the stage, and the stage's problem panel for a refused studio
    read must stay above it: its "Try again" is the top element at its centre, and the retry loads."""
    api = Api(snapshot(), home())
    api.studio = (503, "unavailable", "the studio is starting")
    view = lab(api, f"/?view={mode}", size=WIDE)
    again = view.page.locator(".stage-state [data-panel=problem]").get_by_role("button", name="Try again")
    view.until(lambda: again.count() == 1, "the problem panel")
    top = """(b) => { const r = b.getBoundingClientRect();
      return b.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)); }"""
    assert again.evaluate(top)
    api.studio = None
    again.click()
    view.ready()
    assert view.page.locator(".stage-state [data-panel=problem]").count() == 0
    view.clean(STUDIO)


@pytest.mark.parametrize("mode", ["list", "roster"])
def test_each_degradation_strip_is_read_once_under_the_list_and_the_roster(lab, mode):
    """AR2: the List and the Roster carry their own strips, so Home's covered ones (and the scene, the rail) are inert: each
    name occurs once in the page's accessibility tree."""
    api = Api(snapshot("noetrix_degraded", 1), home())
    api.streams[STUDIO_STREAM] = deque([(503, "unavailable", "the studio stream is down")])
    view = lab(api, f"/?view={mode}", size=WIDE, init=("window.__sceneDegraded = 'studio_webgl_unavailable';",))
    view.until(lambda: view.page.locator(".lab-mode .strip").count() == 3, "the mode's three strips")
    tree = view.page.locator("body").aria_snapshot()
    for name in ("Live view paused", "Degraded: no_vault_evidence", "Degraded: studio_webgl_unavailable"):
        assert tree.count(name) == 1, name
    view.clean(STUDIO_STREAM)


def test_home_expired_shows_one_expired_panel(lab):
    """Expired: a 401 on the studio's read calls expired() once (api.js); the shell's expired panel replaces Home."""
    api = Api()
    api.studio = (401, "expired", "The session has ended.")
    view = lab(api)
    view.until(lambda: view.page.locator("[data-panel=expired]").count() == 1, "the expired panel")
    assert "The session has ended." in view.text("[data-panel=expired]")
    assert view.page.locator(".lab").count() == 0
    view.clean(STUDIO)


def test_home_withheld_shows_the_title_where_a_note_is_withheld(lab):
    """Withheld: under local_only Activity.note is None (section 4), so the stage names the title instead (4.7)."""
    snap = snapshot("t2_ab_test", 1)
    analyst = presence(snap, "analyst")
    title = analyst["activities"][0]["title"]
    noted = [{**analyst["activities"][0], "note": "fold 3 of 5"}]
    with_note = snapshot("t2_ab_test", 1, agents=[presence(snap, one["agent"], activities=noted) if one["agent"] == "analyst"
                                                  else one for one in snap["agents"]])
    view = lab(Api(with_note, home()), "/studio/agent/analyst", size=WIDE)
    view.ready()
    assert view.text(".agent-focus") == "Analyst · thinking: fold 3 of 5"
    withheld = lab(Api(snap, home()), "/studio/agent/analyst", size=WIDE)
    withheld.ready()
    assert withheld.text(".agent-focus") == f"Analyst · thinking: {title}"
    view.clean("studio/ui/cards.js")
    withheld.clean("studio/ui/cards.js")


# --- the floor and agent stops, the Roster and the List ----------------------------------------------------------------------


def test_a_levels_rail_row_hovers_its_level_in_the_scene_while_pointed_or_focused(lab):
    """AGENT_STUDIO.md section 17: a LEVELS row calls scene.hoverLevel(level) on pointerenter and focus, hoverLevel(null) on
    pointerleave and blur (the scene lifts the floors above it)."""
    snap = snapshot()
    view = lab(Api(snap, home()), "", size=WIDE, init=(levels_script(snap),))
    view.ready()
    page = view.page
    page.hover(".rail-level[data-level=bench]")
    page.mouse.move(640, 5)
    page.focus(".rail-level[data-level=stacks]")
    page.evaluate("() => document.activeElement.blur()")
    view.until(lambda: len(view.calls("hoverLevel")) >= 4, "four hoverLevel calls")
    assert view.calls("hoverLevel") == [["bench"], [None], ["stacks"], [None]]
    view.clean()


def test_the_floor_and_agent_stops_and_s4s_panels(lab):
    """The floor stop's header says "<present> here" from scene.levels(), whose waiting and blocked counts badge the rail;
    at the floor and agent stops S4's card (../studio/ui/cards.js), and with ?view=roster and ?view=list S4's Roster and
    List, show "This panel is not available yet" when their module cannot be loaded (routed to a 404 here). An unknown
    level or agent is the not_found panel."""
    snap = snapshot()
    view = lab(Api(snap, home()), "", init=(levels_script(snap),))
    view.ready()
    page = view.page
    page.route(re.compile(r".*/static/studio/ui/(cards|roster|list)\.js$"), lambda r: r.fulfill(status=404, body=""))
    view.go("/studio/floor/bench")
    view.stopped_at("floor", "bench")
    view.until(lambda: view.text(".stop-head .here") == "2 here", "2 here")
    assert page.get_attribute(".rail-level[data-level=bench]", "aria-current") == "page"
    assert view.text(".rail-level[data-level=lobby] .badge.wait") == "1"                 # planner at the counter
    assert page.locator(".rail-level .badge.block").count() == 0
    view.until(lambda: view.text(".stop-card") == NOT_YET, "the floor card's named state")
    view.go("/studio/agent/analyst")
    view.stopped_at("agent", "analyst")
    view.until(lambda: view.text(".stop-card") == NOT_YET, "the agent card's named state")
    assert "Analyst" in view.text(".stop-head")
    for mode in ("roster", "list"):
        view.go(f"/?view={mode}")
        view.until(lambda: view.text(".lab-mode") == NOT_YET, f"the {mode}'s named state")
        assert page.locator(".lab").get_attribute("data-mode") == mode
    stops = len(view.calls("setStop"))
    panel = page.locator("#view [data-panel=problem]")
    for kind, name in [("level", "attic"), ("agent", "ghost"), ("level", "toString"), ("agent", "constructor"),
                       ("agent", "__proto__"), ("level", "hasOwnProperty")]:   # an Object.prototype name is no stop either
        view.go(f"/studio/{'floor' if kind == 'level' else 'agent'}/{name}")
        said = f"The studio has no {kind} {name}"
        view.until(lambda said=said: panel.count() == 1 and said in (panel.text_content() or ""), name)
        assert panel.get_attribute("data-code") == "not_found"
    assert len(view.calls("setStop")) == stops                                 # no stop was set for any of them
    view.go("/runs")
    view.until(lambda: page.locator(".runs-page").count() == 1, "the Runs screen")
    page.keyboard.press("1")                                                   # Home's keys left with Home
    page.wait_for_timeout(200)
    assert view.hash == "#/runs"
    assert view.get("window.__scene.created") == 1
    view.clean("studio/ui/cards.js", "studio/ui/roster.js", "studio/ui/list.js")


# --- the aria-live region and the footer -------------------------------------------------------------------------------------

# Each announcement with the page's own instant (a poll may answer while the clock runs), whichever element the region is.
SAID = """() => {
  window.__said = [];
  new MutationObserver((records) => {
    for (const record of records) {
      const el = record.target.nodeType === 1 ? record.target : record.target.parentElement;
      if (el?.classList.contains("announce") && el.textContent) window.__said.push([performance.now(), el.textContent]);
    }
  }).observe(document.body, { childList: true, characterData: true, subtree: true });
}"""


def delivered(at: str) -> dict[str, Any]:
    return {"id": "900:0", "kind": "delivery", "run_id": RUN, "source": "reporter", "target": "owner",
            "artifact_kinds": ["report.md"], "label": "art://demo-proj/run_01JAAAAAAAAAAAAAAAAAAAAAAA/report.write/report",
            "at": at, "duration_ms": 2400}


def test_the_live_region_announces_waiting_blocked_and_delivered_at_most_once_every_5_s(lab, telegram_stub, telegram_init_data):
    """CONSOLE_DESIGN.md section 8 and AGENT_STUDIO.md section 10: the polite region says only that an agent starts waiting
    for the owner, that one is blocked, that a run is delivered; at most one every 5 s. Here on iOS, so the studio polls
    (stream.js) and section 5.5's live_polling:ios strip names it."""
    snap = snapshot("t2_ab_test", 1)
    view = lab(Api(snap, home()), sdk=telegram_stub(telegram_init_data), clock=True, size=WIDE,
               init=("window.Telegram.WebApp.platform = 'ios';",))
    view.ready()
    page = view.page
    page.clock.pause_at(view.get("Date.now()") / 1000 + 1)
    assert "live_polling:ios" in view.page.evaluate(
        "() => [...document.querySelectorAll('.lab-strips .strip')].map((s) => s.dataset.name)")
    region = page.locator(".announce")
    assert region.get_attribute("aria-live") == "polite" and region.get_attribute("role") == "status"
    # the only live region on Home: none around it (the shell's #view), none else in it (Activity and the cards repaint)
    assert view.get("document.querySelector('.lab').parentElement.closest('[aria-live]')") is None
    assert view.get("[...document.querySelectorAll('.lab [aria-live]')].map((e) => e.className)") == ["announce"]
    assert view.get("document.querySelector('.lab').hasAttribute('aria-live')") is False   # nor .lab itself (B1)
    at = "2026-11-18T09:00:45Z"
    view.api.polls.append({"cursor": f"{EPOCH}.23", "snapshot": None, "deltas": [
        delta(20, at, presence=presence(snap, "analyst", state="blocked")),
        delta(21, at, presence=presence(snap, "critic", state="waiting_owner")),
        delta(22, at, transient=delivered(at))]})
    page.evaluate(SAID)
    page.clock.run_for(2000)
    view.until(lambda: not view.api.polls and view.text(".announce") == "Analyst is blocked", "the first announcement")
    page.clock.run_for(12_000)
    said = view.get("window.__said")
    assert [text for _, text in said] == ["Analyst is blocked", "Critic is waiting for you", "Run A delivered"]
    assert [round(b[0] - a[0]) for a, b in zip(said, said[1:], strict=False)] == [5000, 5000]
    assert view.text("#kpi [data-kpi=stuck] .num") == "1"
    view.clean()


def test_the_announcements_keep_their_queue_and_spacing_across_a_stop_change(lab, telegram_stub, telegram_init_data):
    """Section 8's queue and 5 s spacing are the page's, not one mount's: a stop change (Home mounts again) neither drops
    an announcement still waiting its turn nor says the next one sooner."""
    snap = snapshot("t2_ab_test", 1)
    view = lab(Api(snap, home()), sdk=telegram_stub(telegram_init_data), clock=True, size=WIDE,
               init=("window.Telegram.WebApp.platform = 'ios';",))
    view.ready()
    page = view.page
    page.clock.pause_at(view.get("Date.now()") / 1000 + 1)
    page.evaluate(SAID)
    at = "2026-11-18T09:00:45Z"
    view.api.polls.append({"cursor": f"{EPOCH}.22", "snapshot": None, "deltas": [
        delta(20, at, presence=presence(snap, "analyst", state="blocked")),
        delta(21, at, presence=presence(snap, "critic", state="waiting_owner"))]})
    page.clock.run_for(2000)
    view.until(lambda: not view.api.polls and view.text(".announce") == "Analyst is blocked", "the first announcement")
    page.keyboard.press("4")                                               # the critic's turn is still to come
    view.at("#/studio/floor/bench")
    view.stopped_at("floor", "bench")
    view.api.polls.append({"cursor": f"{EPOCH}.24", "snapshot": None, "deltas": [
        delta(23, "2026-11-18T09:00:47Z", transient=delivered("2026-11-18T09:00:47Z"))]})
    page.clock.run_for(2000)
    view.until(lambda: not view.api.polls, "the second poll")
    page.clock.run_for(12_000)
    said = view.get("window.__said")
    assert [text for _, text in said] == ["Analyst is blocked", "Critic is waiting for you", "Run A delivered"]
    assert [round(b[0] - a[0]) for a, b in zip(said, said[1:], strict=False)] == [5000, 5000]
    view.clean("studio/ui/cards.js")


def test_a_401_ends_the_session_nothing_is_sent_after_it_and_its_streams_close(lab):
    """R7-3 and section 6.2: a 401 ends the studio session at once, not 120 s after the stage's release. A read that
    answers after the expired panel opens nothing (Home's would open /api/stream), and a stream already open closes."""
    api = Api(snapshot(), home())
    api.studio = "hold"
    api.home_refusal = "hold"
    view = lab(api)
    sent: list[str] = []
    view.page.on("request", lambda r: sent.append(urlsplit(r.url).path) if "/api/" in r.url else None)
    studio, late = api.take(view, STUDIO), api.take(view, HOME)
    _refuse(studio, (401, "expired", "The session has ended."))
    view.until(lambda: view.page.locator("[data-panel=expired]").count() == 1, "the expired panel")
    after = len(sent)
    with contextlib.suppress(PlaywrightError):                     # the page dropped that read: nothing may be left to answer
        _json(late, api.home)
    view.page.wait_for_timeout(1000)
    assert sent[after:] == []
    view.clean(STUDIO)

    other_api = Api(snapshot(), home())
    other_api.home_refusal = "hold"
    other = lab(other_api)
    other.ready()
    closed: list[str] = []
    other.page.on("requestfailed", lambda r: closed.append(urlsplit(r.url).path))
    other.until(lambda: any(urlsplit(r.request.url).path == STUDIO_STREAM for r in other_api.held), "the open studio stream")
    _refuse(other_api.take(other, HOME), (401, "expired", "The session has ended."))
    other.until(lambda: other.page.locator("[data-panel=expired]").count() == 1, "the expired panel")
    other.until(lambda: STUDIO_STREAM in closed, "the studio stream closed")
    other.clean(HOME)

    # the reverse: Home answers 401 while the studio read is still on its way; answered later, it opens no stream
    held_api = Api(snapshot(), home())
    held_api.studio = "hold"
    held_api.home_refusal = "hold"
    reverse = lab(held_api)
    seen: list[str] = []
    reverse.page.on("request", lambda r: seen.append(urlsplit(r.url).path) if "/api/" in r.url else None)
    late_studio, home_read = held_api.take(reverse, STUDIO), held_api.take(reverse, HOME)
    _refuse(home_read, (401, "expired", "The session has ended."))
    reverse.until(lambda: reverse.page.locator("[data-panel=expired]").count() == 1, "the expired panel")
    sent_before = len(seen)
    with contextlib.suppress(PlaywrightError):
        _json(late_studio, held_api.snapshot)
    reverse.page.wait_for_timeout(1000)
    assert seen[sent_before:] == []
    reverse.clean(HOME)


# The numbers shown with no served field named: an element of the kinds that show one whose own text holds a digit, with
# no title on it or above it (CONSOLE_DESIGN.md section 6). The floor rail's ticks are level labels, not served numbers.
UNTITLED = """() => {
  const own = (e) => [...e.childNodes].filter((n) => n.nodeType === 3).map((n) => n.data).join("");
  return [...document.querySelectorAll("#view .num, #view time, #view .meta, #view [role=tab], #view dd, #kpi .num, #clock")]
    .filter((e) => /[0-9]/.test(own(e)) && !e.closest("[title]") && !e.closest(".floor-tick")).map((e) => own(e));
}"""


def test_every_number_on_home_names_its_served_field(lab):
    """CONSOLE_DESIGN.md section 6: every number shown names its served field, in its title or its nearest titled
    ancestor's: the KPI strip, the clock, the stop's age, a waiting card's age and deadline, the Waiting tab's count, the
    Activity times, a run row's tier, needs-you count and ETA band, and its meter. The floor rail's ticks are labels."""
    snap = snapshot("t2_ab_test", 1)
    view = lab(Api(snap, home(waiting=(item(deadline_at="2026-11-18T10:00:00Z"),), active=(card(needs_you=1),))),
               "/studio/agent/analyst", init=(levels_script(snap),))
    view.ready()
    page = view.page
    view.until(lambda: page.locator(".tabpanel[data-tab=waiting] a.wait-card").count() == 1
               and page.locator(".tabpanel[data-tab=activity] .act-row").count() == 1
               and page.locator(".tabpanel[data-tab=runs] a.run-row").count() == 1, "the sheet's three panes")
    assert page.evaluate(UNTITLED) == []
    assert "WaitingItem.deadline_at" in page.get_attribute(".wait-card time", "title")
    assert "RunCard.needs_you" in page.get_attribute(".run-row .run-m .num", "title")
    assert "RunCard.eta_p50_s" in page.get_attribute(".run-row .run-m .num", "title")
    assert page.get_attribute(".act-row time", "title") == "Transient.at"
    view.clean("studio/ui/cards.js")


def test_the_footer_names_the_scenes_tier_its_engine_and_its_first_3d_frame(lab):
    """Section 30.3's 6.1: the footer adds "studio <tier> · engine <wasm|none>" once the scene reports it, and
    "· 3d <ms>" after its first 3D frame (info().firstFrameMs)."""
    view = lab(Api(), size=WIDE, init=("window.__sceneTier = 'medium'; window.__firstFrame = 812.4;",))
    view.ready()
    view.until(lambda: view.text("#studio-foot") == " · studio medium · engine wasm · 3d 812", "the footer")
    flat = lab(Api(), size=WIDE, init=("window.__sceneTier = '2d'; window.__sceneDegraded = 'studio_engine_unavailable';",))
    flat.ready()
    flat.until(lambda: flat.text("#studio-foot") == " · studio 2d · engine none", "the 2d footer")
    assert "studio_engine_unavailable" in flat.page.evaluate(
        "() => [...document.querySelectorAll('.lab-strips .strip')].map((s) => s.dataset.name)")
    view.clean()
    flat.clean()


def test_the_scene_keeps_the_live_clock_a_live_mount_sends_set_time_null_never_a_number(lab):
    """R1, section 30.4: setTime(null) is live, a number is replay time. Home (a live mount) sends
    setTime(null) once and never passes setTime a number, whatever frames come (the order of a mount with a snapshot is
    tests/ui/test_stream_studio.py's)."""
    view = lab(Api(snapshot(), home()), size=WIDE)
    view.ready()
    view.until(lambda: view.calls("setTime") != [], "setTime")
    view.page.wait_for_timeout(300)                                         # animation frames, in real time
    assert view.calls("setTime") == [[None]]
    view.clean()


def test_a_scene_that_throws_while_mounting_leaves_no_key_handler_behind(lab):
    """AR1: a throw from S3's scene on a remount (here levels(), in the first paint) shows the client panel and leaks
    nothing: on #/runs the digit keys do not jump to a floor."""
    view = lab(Api(snapshot(), home()), "/studio/floor/bench", size=WIDE)
    view.ready()
    view.until(lambda: view.get("window.__scene?.created ?? 0") == 1, "the scene")
    view.page.evaluate("() => { window.__boom = true; }")
    view.go("/studio/floor/stacks")
    view.until(lambda: view.page.locator("#view [data-panel=problem]").count() == 1, "the client panel")
    view.page.evaluate("() => { window.__boom = false; }")
    view.go("/runs")
    view.until(lambda: view.page.locator(".runs-page").count() == 1, "Runs")
    view.page.keyboard.press("1")
    view.page.wait_for_timeout(400)
    assert view.hash == "#/runs"
    assert [text for text, _ in view.errors if "boom" not in text and not text.startswith(FAILED)] == [], view.errors
    assert any("boom" in text for text, _ in view.errors)


def test_the_second_announcement_is_never_sooner_than_5_s_after_a_stop_change(lab, telegram_stub, telegram_init_data):
    """B2 (R11): the 5 s spacing is the page's, also when nothing is queued at the stop change: a remount that reset it
    would say the next announcement at once."""
    snap = snapshot("t2_ab_test", 1)
    view = lab(Api(snap, home()), sdk=telegram_stub(telegram_init_data), clock=True, size=WIDE,
               init=("window.Telegram.WebApp.platform = 'ios';",))
    view.ready()
    page = view.page
    page.clock.pause_at(view.get("Date.now()") / 1000 + 1)
    page.evaluate(SAID)
    at = "2026-11-18T09:00:45Z"
    view.api.polls.append({"cursor": f"{EPOCH}.20", "snapshot": None, "deltas": [
        delta(20, at, presence=presence(snap, "analyst", state="blocked"))]})
    page.clock.run_for(2000)
    view.until(lambda: not view.api.polls and view.text(".announce") == "Analyst is blocked", "the first announcement")
    page.keyboard.press("4")                                               # the stop changes with nothing queued
    view.at("#/studio/floor/bench")
    view.stopped_at("floor", "bench")
    view.api.polls.append({"cursor": f"{EPOCH}.21", "snapshot": None, "deltas": [
        delta(21, "2026-11-18T09:00:47Z", presence=presence(snap, "critic", state="waiting_owner"))]})
    page.clock.run_for(2000)
    view.until(lambda: not view.api.polls, "the second poll")
    page.clock.run_for(12_000)
    said = view.get("window.__said")
    assert [text for _, text in said] == ["Analyst is blocked", "Critic is waiting for you"]
    assert said[1][0] - said[0][0] >= 5000
    view.clean("studio/ui/cards.js")


def test_an_announcement_that_became_false_while_the_owner_was_away_is_not_said(lab, telegram_stub, telegram_init_data):
    """BR1: the critic is queued, the owner leaves Home, the critic goes idle, the owner returns: nothing more is said."""
    snap = snapshot("t2_ab_test", 1)
    view = lab(Api(snap, home()), sdk=telegram_stub(telegram_init_data), clock=True, size=WIDE,
               init=("window.Telegram.WebApp.platform = 'ios';",))
    view.ready()
    page = view.page
    page.clock.pause_at(view.get("Date.now()") / 1000 + 1)
    page.evaluate(SAID)
    at = "2026-11-18T09:00:45Z"
    view.api.polls.append({"cursor": f"{EPOCH}.21", "snapshot": None, "deltas": [
        delta(20, at, presence=presence(snap, "analyst", state="blocked")),
        delta(21, at, presence=presence(snap, "critic", state="waiting_owner"))]})
    page.clock.run_for(2000)
    view.until(lambda: not view.api.polls and view.text(".announce") == "Analyst is blocked", "the first announcement")
    view.go("/runs")                                                       # the critic's turn is still to come
    view.until(lambda: view.page.locator(".runs-page").count() == 1, "Runs")
    view.api.polls.append({"cursor": f"{EPOCH}.22", "snapshot": None, "deltas": [
        delta(22, "2026-11-18T09:00:47Z", presence=presence(snap, "critic", state="idle"))]})
    page.clock.run_for(2000)
    view.until(lambda: not view.api.polls, "the poll while away")
    page.clock.run_for(8000)
    view.go("/")
    view.ready()
    page.clock.run_for(12_000)
    assert [text for _, text in view.get("window.__said")] == ["Analyst is blocked"]
    view.clean("/api/runs")


def test_a_refused_home_read_is_painted_once_not_announced_every_minute(lab):
    """BR2: the failed read's panel is a role=alert; the Waiting pane's key holds the error only, so two minutes of the
    clock add no new alert inside .lab."""
    api = Api(snapshot(), home())
    api.home_refusal = (500, "internal", "home hit an error")
    view = lab(api, clock=True, size=WIDE)
    view.until(lambda: view.page.locator(".rail-waiting [data-panel=problem]").count() == 1, "Home's error")
    page = view.page
    page.clock.pause_at(view.get("Date.now()") / 1000 + 1)
    page.evaluate("""() => {
      window.__alerts = 0;
      new MutationObserver((records) => {
        for (const r of records) for (const n of r.addedNodes) {
          if (n.nodeType === 1 && (n.matches("[role=alert]") || n.querySelector("[role=alert]"))) window.__alerts += 1;
        }
      }).observe(document.querySelector(".lab"), { childList: true, subtree: true });
    }""")
    page.clock.run_for(120_000)
    assert view.get("window.__alerts") == 0
    view.clean(HOME)
