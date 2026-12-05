"""The console's shell in a real browser (docs/contracts/M7.md section 13, M7-4's Playwright list; sections 6.1 to 6.3,
6.4, 6.6, 14.1; C3-4, C4-2, R4-1, R4-2, R6-2; Revision 12's lab shell, section 30.3's 6.1, 6.3 and 6.4, and
docs/CONSOLE_DESIGN.md sections 3 and 5).

Each test runs the real static files and the real CSP against the app over fakes (tests/ui/conftest.py). Section 6.3's
view modules are other packages'; the shell is driven with conftest's stand-in views, so "every built route" is every
route of the table here. Nothing reaches the network: `shell.offline()` holds each test to it.

The browser itself logs "Failed to load resource" as a console error for a request that failed or was answered 4xx. A
test that provokes one (a missing view's 404, a 401, an aborted request) expects exactly those lines; every other test
expects none.
"""
from __future__ import annotations

import json
from datetime import timedelta
from urllib.parse import quote

import pytest

pytest.importorskip("playwright")

from playwright.sync_api import Page  # noqa: E402

from ds_agents.api import auth, server  # noqa: E402
from tests.api import support  # noqa: E402
from tests.ui.conftest import SDK_URL, VIEW, VIEW_MODULES, Console, Shell  # noqa: E402

pytestmark = pytest.mark.ui

# Section 6.3's table: (the hash's route, views/<module>.js, the parameters mount() gets, the query it gets)
ROUTES = [
    ("/", "home", {}, ""),
    ("/new?text=hello&project=demo", "new", {}, "text=hello&project=demo"),
    ("/runs", "runs", {}, ""),
    ("/run/r1?tab=overview", "run", {"id": "r1"}, "tab=overview"),
    ("/run/r1/step/s1?tab=notebook&cell=2", "step", {"id": "r1", "sid": "s1"}, "tab=notebook&cell=2"),
    ("/run/r1/gate/g1", "gate", {"id": "r1", "gid": "g1"}, ""),
    ("/artifact/art%3A%2F%2Fruns%2Fr1%2Fa.csv", "artifact", {"ref": "art://runs/r1/a.csv"}, ""),
    ("/artifact/runs/r1/a.csv", "artifact", {"ref": "runs/r1/a.csv"}, ""),
    ("/evidence/ev-1", "evidence", {"ref": "ev-1"}, ""),
    ("/projects", "projects", {}, ""),
    ("/project/demo", "projects", {"slug": "demo"}, ""),
    ("/cookbooks", "cookbooks", {}, ""),
    ("/cookbook/c1", "cookbooks", {"id": "c1"}, ""),
    ("/engines", "engines", {}, ""),
    ("/ops", "ops", {}, ""),
    ("/settings", "settings", {}, ""),
    ("/studio?view=roster", "home", {}, "view=roster"),                     # Home is the studio (section 30.3's 6.3)
    ("/studio/floor/bench", "home", {"level": "bench"}, ""),
    ("/studio/agent/planner", "home", {"agent": "planner"}, ""),
    ("/recipes", "recipes", {}, ""),
    ("/recipes/rc1", "recipes", {"id": "rc1"}, ""),
    ("/upload?project=demo", "upload", {}, "project=demo"),
]
FAILED_LOAD = "Failed to load resource"
EXPIRED_LOCAL = "Session expired - run `dsa console open` again"            # section 2.5
EXPIRED_EDGE = "Session expired - reopen from the menu button"
AHEAD = int(support.NOW.timestamp()) + 3600                                 # dated ahead of the database clock: a 401
NOT_BUSY = "() => !document.getElementById('view').hasAttribute('aria-busy')"
WIDTHS = "() => [document.documentElement.scrollWidth, document.body.scrollWidth, document.documentElement.clientWidth]"

# a view with a primary action; the test changes `enabled` through window.__main
MAIN_VIEW = """import { h, setMainButton } from "./common.js";
export async function mount(el) {
  const box = h("section", "sec", "view new");
  box.dataset.view = "new";
  el.append(box);
  window.__clicks = 0;
  window.__main = (enabled) => setMainButton({ text: "Start", onClick() { window.__clicks += 1; }, enabled });
  window.__main(false);
}
"""
# mount() waits for the test, so a newer route arrives while it is still loading
SLOW_VIEW = """\
import { h } from "./common.js";
export async function mount(el, { signal }) {
  const state = window.__slow = { aborted: false, painted: false, cleaned: false };
  signal.addEventListener("abort", () => { state.aborted = true; });
  await new Promise((release) => { window.__release = release; });
  const box = h("section", "sec", "stale");
  box.dataset.view = "runs";
  el.append(box);
  state.painted = true;
  return () => { state.cleaned = true; };
}
"""


def fragment(init_data: str, route: str = "") -> str:
    """A launch fragment: the route, then the launch parameters as Telegram and `dsa console open` append them."""
    joint = "" if not route else "&" if "?" in route else "?"
    return f"{route}{joint}tgWebAppData={quote(init_data, safe='')}&tgWebAppVersion=7.0&tgWebAppPlatform=tdesktop"


def shows(page: Page, name: str, params: dict | None = None, query: str | None = None) -> None:
    """Wait until the view `name` is the one mounted (with these parameters and this query) and the shell is idle."""
    wanted = [name, None if params is None else json.dumps(params, separators=(",", ":")), query]
    page.wait_for_function(
        """([name, params, query]) => {
          const boxes = document.querySelectorAll("#view [data-view]");
          const box = boxes[0];
          return boxes.length === 1 && box.dataset.view === name && (params === null || box.dataset.params === params)
            && (query === null || box.dataset.query === query) && !document.getElementById("view").hasAttribute("aria-busy");
        }""", arg=wanted)


def go(page: Page, route: str) -> None:
    page.evaluate("(route) => { location.hash = '#' + route; }", route)


def open_local(shell: Shell, console: Console, init_data: str, route: str = "") -> None:
    shell.page.goto(f"{console.local}/#{fragment(init_data, route)}")


def until(page: Page, what) -> None:
    for _ in range(100):
        if what():
            return
        page.wait_for_timeout(50)
    raise AssertionError("the page never did what the test waits for")


def path_of(page: Page, base: str) -> str:
    assert page.url.startswith(base)
    return page.url[len(base):]


# --- every route: the CSP, the console, 360 px -------------------------------------------------------------------------


def test_the_table_names_every_module_of_section_6_3():
    assert {name for _, name, _, _ in ROUTES} == set(VIEW_MODULES)


def test_every_route_shows_its_view_with_no_csp_violation_and_no_console_error(shell, console, local_init_data):
    page = shell.page
    open_local(shell, console, local_init_data)
    for route, name, params, query in ROUTES:
        go(page, route)
        shows(page, name, params, query)
        assert path_of(page, console.local) == "/#" + route
    go(page, "/nowhere")                                                    # no such screen is a panel too, never an error
    page.wait_for_selector('[data-panel="problem"][data-code="not_found"]')
    assert shell.csp == []
    assert shell.errors == []
    assert shell.outside == []


def test_the_violation_log_sees_what_the_csp_refuses(shell, console, local_init_data):
    """The control of the test above: an inline script is refused by the real CSP, and both logs hold it."""
    page = shell.page
    open_local(shell, console, local_init_data)
    shows(page, "home")
    page.evaluate("""() => {
      const script = document.createElement("script");
      script.textContent = "window.__inline = 1;";
      document.head.append(script);
    }""")
    until(page, lambda: shell.csp)
    assert shell.csp[0].startswith("script-src")
    assert page.evaluate("window.__inline") is None
    assert len(shell.errors) == 1 and "Content Security Policy" in shell.errors[0]


def test_no_horizontal_scroll_at_360_px(shell, console, views, local_init_data):
    page = shell.page
    del views["ops"]
    views["new"] = MAIN_VIEW                                                # with the page's own button
    page.set_viewport_size({"width": 360, "height": 740})
    open_local(shell, console, local_init_data)
    for route, name, params, query in ROUTES:
        if name == "ops":
            continue
        go(page, route)
        shows(page, name, *((params, query) if name != "new" else ()))
        scroll, body, client = page.evaluate(WIDTHS)
        assert client == 360 and scroll <= client and body <= client, (route, scroll, body, client)
    go(page, "/ops")                                                        # the problem panel
    page.wait_for_selector('[data-panel="problem"][data-code="unavailable"]')
    scroll, body, client = page.evaluate(WIDTHS)
    assert scroll <= client and body <= client, ("problem panel", scroll, body, client)
    page.evaluate("import('/static/auth.js').then((a) => a.expired('x'.repeat(40) + ' ' + 'word '.repeat(60)))")
    page.wait_for_selector('[data-panel="expired"]')                        # the expired panel
    scroll, body, client = page.evaluate(WIDTHS)
    assert scroll <= client and body <= client, ("expired panel", scroll, body, client)


# --- deep links (section 6.3) ------------------------------------------------------------------------------------------


def test_the_query_r_lands_on_its_route(shell, console, local_init_data):
    """The gateway's deep link: `console_url + "/?r=" + quote(route, safe="")`, the launch parameters in the fragment."""
    page = shell.page
    page.goto(f"{console.local}/?r={quote('/run/abc?tab=plan', safe='')}#{fragment(local_init_data)}")
    shows(page, "run", {"id": "abc"}, "tab=plan")
    assert path_of(page, console.local) == "/#/run/abc?tab=plan"
    assert shell.errors == [] and shell.csp == []


def test_the_alias_runs_id_lands_on_run_id(shell, console, telegram_stub, telegram_init_data):
    """M2a's link (M7-D11). The stub holds the initData, so the hash is the link's alone."""
    page = shell.page
    page.add_init_script(telegram_stub(telegram_init_data))
    page.goto(f"{console.local}/#/runs/abc?tab=cost")
    shows(page, "run", {"id": "abc"}, "tab=cost")
    assert path_of(page, console.local) == "/#/run/abc?tab=cost"
    assert shell.errors == [] and shell.csp == []


@pytest.mark.parametrize(("route", "lands", "name", "params", "query"), [
    ("/run/abc", "/#/run/abc", "run", {"id": "abc"}, ""),                   # ...?tgWebAppData
    ("/run/abc?tab=plan", "/#/run/abc?tab=plan", "run", {"id": "abc"}, "tab=plan"),  # ...&tgWebAppData
    ("/runs/abc", "/#/run/abc", "run", {"id": "abc"}, ""),                  # the alias under ?tgWebAppData
    ("", "/#/", "home", {}, ""),                                            # a hash that starts with tgWebApp
], ids=["question-mark", "ampersand", "alias", "bare"])
def test_a_hash_with_launch_parameters_lands_on_its_route(shell, console, local_init_data, route, lands, name, params,
                                                                query):
    page = shell.page
    open_local(shell, console, local_init_data, route)
    shows(page, name, params, query)
    assert path_of(page, console.local) == lands
    assert "tgWebApp" not in page.url
    assert shell.errors == [] and shell.csp == []


# --- a view that is not there, a view that is late ---------------------------------------------------------------------


def test_a_missing_view_shows_the_not_available_yet_panel(shell, console, views, local_init_data):
    page = shell.page
    del views["settings"]
    open_local(shell, console, local_init_data, "/settings")
    panel = page.locator('#view [data-panel="problem"]')
    panel.wait_for()
    assert panel.get_attribute("data-code") == "unavailable"
    assert "This screen is not available yet" in panel.text_content()
    assert page.evaluate(NOT_BUSY)
    # the browser's own lines: the module's 404, and the 404 of the shell asking whether the file is there
    assert shell.errors and all(FAILED_LOAD in line and "404" in line for line in shell.errors)
    assert shell.csp == []
    views["settings"] = VIEW.replace("NAME", "settings")                    # the package arrives: the panel's retry mounts it
    panel.get_by_role("button", name="Try again").click()
    shows(page, "settings")
    go(page, "/")                                                           # and the shell still routes
    shows(page, "home")


def test_a_stale_route_is_discarded(shell, console, views, local_init_data):
    page = shell.page
    views["runs"] = SLOW_VIEW
    open_local(shell, console, local_init_data, "/runs")
    page.wait_for_function("() => typeof window.__release === 'function'")  # mount() of #/runs is waiting
    go(page, "/")
    shows(page, "home")
    assert page.evaluate("window.__slow.aborted") is True                   # its signal was aborted when the route changed
    page.evaluate("window.__release()")
    page.wait_for_function("() => window.__slow.cleaned")                   # it finished late: its cleanup ran at once
    shows(page, "home")
    assert page.locator('[data-view="runs"]').count() == 0                  # and what it painted is on no page

    # The same while the module itself is still loading: the answer arrives after a newer route.
    held = []
    page.route("**/static/views/ops.js", lambda route: held.append(route))      # asked for, not answered yet
    go(page, "/ops")
    until(page, lambda: held)
    go(page, "/new")
    shows(page, "new")
    held[0].fulfill(status=200, content_type="text/javascript",
                    body="export async function mount() { window.__lateMounted = true; }")
    page.evaluate("import('/static/views/ops.js').then(() => new Promise((done) => setTimeout(done, 100)))")
    shows(page, "new")
    assert page.evaluate("window.__lateMounted") is None                    # a module that arrives late is never mounted
    assert path_of(page, console.local) == "/#/new"
    assert shell.errors == [] and shell.csp == []


# --- the Connection and the expired panels -----------------------------------------------------------------------------


def test_a_request_that_fails_shows_the_connection_panel_with_a_retry(shell, console, local_init_data):
    """CONSOLE_UX_BRIEF.md:42: a fetch failure is the explicit Connection panel, code `network` (the client's own)."""
    page = shell.page
    page.route("**/api/me", lambda route: route.abort())
    open_local(shell, console, local_init_data, "/runs")
    panel = page.locator('#view [data-panel="problem"][data-code="network"]')
    panel.wait_for()
    text = panel.text_content()
    assert "Connection" in text and "GET /api/me did not reach the console's server" in text
    assert page.inner_text("#who") == "not signed in"
    assert page.locator("[data-view]").count() == 0
    page.unroute("**/api/me")
    panel.get_by_role("button", name="Try again").click()
    shows(page, "runs")                                                     # the route the launch named
    assert shell.errors and all(FAILED_LOAD in line for line in shell.errors)
    assert shell.csp == []


def test_a_401_from_the_api_then_expired_from_the_stream_shows_one_expired_panel(shell, console, local_init_data):
    """R6-2: api.js calls expired() on its 401, then stream.js calls it on its own; the panel is painted once."""
    page = shell.page
    open_local(shell, console, local_init_data)
    shows(page, "home")
    console.db.now += timedelta(days=2)                                     # the session's 12 h are over (section 2.5)
    failed = page.evaluate("import('/static/api.js').then((m) => m.api('GET', '/api/me').catch((e) => [e.status, e.code]))")
    assert failed == [401, "expired"]
    page.evaluate("import('/static/auth.js').then((m) => m.expired('ZQX from the stream'))")      # as stream.js does
    panels = page.locator('[data-panel="expired"]')
    assert panels.count() == 1
    text = panels.text_content()
    assert EXPIRED_LOCAL in text and auth.MESSAGES["expired"] in text and "ZQX" not in text       # the first 401's message
    assert page.locator("[data-view]").count() == 0
    assert page.evaluate("import('/static/auth.js').then((m) => m.token())") is None
    go(page, "/runs")                                                       # nothing routes after it
    page.wait_for_timeout(200)
    assert panels.count() == 1 and page.locator("[data-view]").count() == 0
    assert len(shell.errors) == 1 and FAILED_LOAD in shell.errors[0] and "401" in shell.errors[0]


# --- themes (section 6.4) ----------------------------------------------------------------------------------------------


def test_ledger_dark_and_a_noetrix_theme(shell, console, local_init_data):
    page = shell.page
    noetrix = json.loads((server.STATIC_DIR / "themes-noetrix.json").read_text(encoding="utf-8"))[0]["id"]
    grounds = {}
    for theme in ("ledger", "dark", noetrix):
        console.appearance.update(mode="pinned", pinned=theme)
        if grounds:
            page.reload()
        else:
            open_local(shell, console, local_init_data)
        shows(page, "home")
        assert page.get_attribute("html", "data-theme") == theme
        grounds[theme] = page.evaluate("""() => {
          const root = getComputedStyle(document.documentElement);
          return [root.getPropertyValue("--ground").trim(), root.getPropertyValue("--ink").trim(),
                  getComputedStyle(document.body).backgroundColor];
        }""")
        assert all(grounds[theme]), theme
    assert len({tuple(v) for v in grounds.values()}) == 3 and len({v[2] for v in grounds.values()}) == 3, grounds
    assert shell.errors == [] and shell.csp == []


def test_follow_telegram_reads_the_systems_colour_scheme_on_the_local_page(shell, console, local_init_data):
    """R4-1: `prefers-color-scheme` stands in for the client's colour scheme."""
    page = shell.page
    console.appearance.update(mode="follow_telegram", pinned=None)          # the owner's choice: dark is the default (c35)
    page.emulate_media(color_scheme="dark")
    open_local(shell, console, local_init_data)
    shows(page, "home")
    assert page.get_attribute("html", "data-theme") == "lab-night"
    page.emulate_media(color_scheme="light")
    page.wait_for_function("() => document.documentElement.dataset.theme === 'lab-day'")
    assert shell.errors == [] and shell.csp == []


def test_before_the_appearance_is_read_a_light_client_gets_lab_night(shell, console, local_init_data):
    """c35, the owner's call: dark by default. Before GET /api/me answers (here it never does), on a light client, the
    page is lab-night: index.html's own attribute and app.js's default."""
    page = shell.page
    page.emulate_media(color_scheme="light")
    page.route("**/api/me", lambda route: route.abort())
    open_local(shell, console, local_init_data)
    page.locator('#view [data-panel="problem"]').wait_for()
    assert page.get_attribute("html", "data-theme") == "lab-night"


# --- the lab shell (section 30.3's 6.1, 6.3 and 6.4; CONSOLE_DESIGN.md sections 3 and 5) -------------------------------

SIZES = [(390, 664), (360, 640), (1280, 800)]           # the phone WebView sizes (CONSOLE_DESIGN.md section 5.1), and wide
GROUND = {"lab-night": "#0E1311", "lab-day": "#ECEFE9"}  # section 3.2
LIBRARY = [("New", "/new", "new"), ("Upload", "/upload", "upload"), ("Runs", "/runs", "runs"),
           ("Projects", "/projects", "projects"),
           ("Cookbooks", "/cookbooks", "cookbooks"), ("Recipes", "/recipes", "recipes"), ("Engines", "/engines", "engines"),
           ("Ops", "/ops", "ops"), ("Settings", "/settings", "settings")]
BOX = "(el) => { const r = el.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }"
ROOT_TOKEN = "(name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim()"
# Home's grid as home.js builds it (CONSOLE_DESIGN.md section 5): the left rail, the stage, the right panel (the sheet)
LAB_VIEW = """import { h } from "./common.js";
export async function mount(el, { params, query }) {
  const box = h("section", "", "");
  box.dataset.view = "home";
  box.dataset.params = JSON.stringify(params);
  box.dataset.query = query.toString();
  const lab = h("div", "lab");
  lab.append(h("aside", "lab-rail"), h("div", "lab-stage"), h("aside", "lab-panel"));
  box.append(lab);
  el.append(box);
}
"""
GRID = """() => [...document.querySelectorAll(".lab > *")].map((el) => {
  const r = el.getBoundingClientRect();
  return [getComputedStyle(el).display, getComputedStyle(el).position, Math.round(r.width), Math.round(r.height)];
})"""
STAGE_HEIGHT = "(h) => Math.round(document.querySelector('.lab-stage').getBoundingClientRect().height) === h"


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
@pytest.mark.parametrize(("width", "height"), SIZES, ids=[f"{w}x{h}" for w, h in SIZES])
def test_the_lab_shell_in_each_theme_at_each_size(shell, console, local_init_data, theme, width, height):
    """6.1: the top bar (the mark in an img, the wordmark, the view switch, the Library button, the Settings link), #view and
    the footer #who; the kit's rail and breadcrumbs are gone; 6.4's two themes; nothing scrolls sideways."""
    page = shell.page
    page.set_viewport_size({"width": width, "height": height})
    console.appearance.update(mode="pinned", pinned=theme)
    open_local(shell, console, local_init_data)
    shows(page, "home")
    assert page.get_attribute("html", "data-theme") == theme
    assert page.evaluate(ROOT_TOKEN, "--ground").upper() == GROUND[theme]
    mark = page.locator("header.topbar img.brand-mark")
    assert mark.is_visible() and mark.get_attribute("alt") == "Intellix"
    assert mark.get_attribute("src") == "/static/brand/mark.svg"
    assert mark.evaluate("(img) => img.complete && img.naturalWidth") > 0               # the file loaded under the CSP
    assert page.locator("header.topbar .wordmark").inner_text() == "INTELLIX"
    for selector in ("#switch", "#library-button", "#settings-link"):
        assert page.locator(f"header.topbar {selector}").is_visible(), selector
    assert page.locator("#library").is_hidden() and page.get_attribute("#library-button", "aria-expanded") == "false"
    assert page.locator(".rail, #nav, #crumbs, .crumbs, .mark-word").count() == 0       # the kit's rail and breadcrumbs go
    assert page.locator("#view").count() == 1 and page.inner_text("#who") == "Intellix 0.0.0-test, local session"
    assert page.locator("header.topbar").evaluate(BOX)[3] == 48                          # the KPI strip is empty: one row
    scroll, body, client = page.evaluate(WIDTHS)
    assert client == width and scroll <= client and body <= client, (scroll, body, client)
    fonts = [url for _, url in shell.requests if url.endswith(".woff2")]
    assert fonts and not [url for url in fonts if "fraunces" in url]                    # no lab rule names --serif (3.3)
    shell.offline()
    assert shell.errors == [] and shell.csp == []


@pytest.mark.parametrize(("width", "height"), [(390, 664), (1280, 800)], ids=["phone", "wide"])
def test_the_library_reaches_every_secondary_route(shell, console, local_init_data, width, height):
    """6.1: the Library's links, a sheet on the phone and a menu on wide screens, with 44 px targets."""
    page = shell.page
    page.set_viewport_size({"width": width, "height": height})
    open_local(shell, console, local_init_data)
    shows(page, "home")
    button, library = page.locator("#library-button"), page.locator("#library")
    for label, route, name in LIBRARY:
        button.click()
        assert library.is_visible() and button.get_attribute("aria-expanded") == "true"
        assert library.locator("a").all_text_contents() == [entry[0] for entry in LIBRARY]
        left, top, wide, high = library.evaluate(BOX)
        if width < 980:                                                     # a sheet: the whole width, on the bottom edge
            assert (left, wide, round(top + high)) == (0, width, height), (left, top, wide, high)
        else:                                                               # a menu under the top bar, at its right
            assert top >= 48 and left + wide <= width and wide <= 320, (left, top, wide, high)
        assert min(link.evaluate(BOX)[3] for link in library.locator("a").all()) >= 44
        scroll, body, client = page.evaluate(WIDTHS)
        assert scroll <= client and body <= client
        library.get_by_role("link", name=label, exact=True).click()
        shows(page, name, {}, "")
        assert path_of(page, console.local) == "/#" + route
        assert library.is_hidden() and button.get_attribute("aria-expanded") == "false"
        assert library.locator(f'a[href="#{route}"]').get_attribute("aria-current") == "page"
        assert page.text_content("#title") == label
    button.click()                                                          # Esc closes it, and the focus goes back
    assert page.evaluate("document.activeElement.getAttribute('href')") == "#/new"
    page.keyboard.press("Escape")
    assert library.is_hidden() and page.evaluate("document.activeElement.id") == "library-button"
    button.click()                                                          # so does a tap outside it, and the button
    page.mouse.click(5, 140)
    assert library.is_hidden() and button.get_attribute("aria-expanded") == "false"
    button.click()
    button.click()
    assert library.is_hidden()
    assert shell.errors == [] and shell.csp == []


def test_the_top_bar_names_the_route_and_switches_the_studio_view(shell, console, local_init_data):
    """6.3: the top bar's title per route replaces the breadcrumbs; the view switch (?view=) shows on the building."""
    page = shell.page
    open_local(shell, console, local_init_data)
    shows(page, "home")
    switch = page.locator("#switch")
    for route, name, params, query, title, current in [
            ("/?view=list", "home", {}, "view=list", "", "list"),
            ("/", "home", {}, "", "", "section"),
            ("/studio?view=roster", "home", {}, "view=roster", "", "roster"),
            ("/studio/floor/bench", "home", {"level": "bench"}, "", "", None),
            ("/studio/agent/planner", "home", {"agent": "planner"}, "", "", None),
            ("/runs", "runs", {}, "", "Runs", None),
            ("/run/r1", "run", {"id": "r1"}, "", "Runs", None),
            ("/upload", "upload", {}, "", "Upload", None),
            ("/settings", "settings", {}, "", "Settings", None)]:
        go(page, route)
        shows(page, name, params, query)
        assert page.text_content("#title") == title, route
        assert switch.is_visible() is (current is not None), route
        marked = switch.locator("[aria-current]")
        assert [a.get_attribute("data-mode") for a in marked.all()] == ([current] if current else []), route
    go(page, "/")
    shows(page, "home", {}, "")
    switch.get_by_role("link", name="Roster").click()
    shows(page, "home", {}, "view=roster")
    assert path_of(page, console.local) == "/#/?view=roster"
    go(page, "/nowhere")
    page.wait_for_selector('[data-panel="problem"][data-code="not_found"]')
    assert page.text_content("#title") == "" and switch.is_hidden()
    assert shell.errors == [] and shell.csp == []


def test_the_stage_fills_the_viewport_less_the_top_bar_and_the_kpi_strip(shell, console, views, local_init_data):
    """CONSOLE_DESIGN.md section 5.1 without the SDK: innerHeight less 48 and 40 px; below 980 px one column with the sheet
    on the bottom edge; at 980 px or more the 272 px rail, the stage and the 360 px panel (the KPI strip in the bar)."""
    page = shell.page
    views["home"] = LAB_VIEW
    page.set_viewport_size({"width": 390, "height": 664})
    open_local(shell, console, local_init_data)
    shows(page, "home")
    rail, stage, panel = page.evaluate(GRID)
    assert rail[0] == "none" and stage[2:] == [390, 664 - 48 - 40] and panel[1:3] == ["fixed", 390]
    assert round(sum(page.locator(".lab-panel").evaluate(BOX)[1::2])) == 664                 # on the bottom edge
    page.set_viewport_size({"width": 360, "height": 640})
    page.wait_for_function(STAGE_HEIGHT, arg=640 - 48 - 40)
    page.set_viewport_size({"width": 1280, "height": 800})
    page.wait_for_function(STAGE_HEIGHT, arg=800 - 48)
    rail, stage, panel = page.evaluate(GRID)
    assert (rail[0], rail[2], stage[2], panel[1], panel[2]) == ("block", 272, 1280 - 272 - 360, "static", 360)
    sky = page.locator(".lab-stage").evaluate("(el) => getComputedStyle(el).backgroundImage")
    assert sky.startswith("linear-gradient")                                           # the sky behind the canvas (3.2)
    assert shell.errors == [] and shell.csp == []


def test_with_the_sdk_the_stage_follows_the_viewports_stable_height(shell, console, views, telegram_stub,
                                                                       telegram_init_data):
    page = shell.page
    views["home"] = LAB_VIEW
    page.set_viewport_size({"width": 390, "height": 664})
    page.add_init_script(telegram_stub(telegram_init_data))
    page.add_init_script("window.Telegram.WebApp.viewportStableHeight = 600;")
    page.goto(f"{console.local}/#/")
    shows(page, "home")
    page.wait_for_function(STAGE_HEIGHT, arg=600 - 48 - 40)
    assert "onEvent viewportChanged" in page.evaluate(SDK_CALLS)
    page.evaluate("() => { window.Telegram.WebApp.viewportStableHeight = 500; window.__sdk.fire('viewportChanged'); }")
    page.wait_for_function(STAGE_HEIGHT, arg=500 - 48 - 40)
    assert shell.errors == [] and shell.csp == []


IDENTITY = """() => {
  const view = document.getElementById("view");
  const add = (className, text, status) => {
    const el = document.createElement("span");
    el.className = className;
    el.textContent = text;
    if (status) el.dataset.s = status;
    view.append(el);
    return el;
  };
  const style = (el, pseudo) => getComputedStyle(el, pseudo);
  const font = (el) => [style(el).fontFamily.split(",")[0], style(el).fontVariantNumeric];
  const word = style(document.querySelector(".wordmark"));
  const callout = add("lab-callout", "fold 3 of 5");
  const badge = add("status status-badge", "Blocked", "serious");
  return {
    word: [word.fontFamily.split(",")[0], word.fontWeight, word.textTransform,
           Math.round(parseFloat(word.letterSpacing) / parseFloat(word.fontSize) * 100)],
    numbers: [font(add("elev", "+03 BENCH")), font(add("dim-label", "A 7/10")), font(add("num", "1.84")),
              font(document.getElementById("clock"))],
    callout: [style(callout).borderRadius, style(callout).borderTopStyle, style(callout, "::after").content],
    badge: [style(badge).color, style(badge).borderTopColor, style(badge, "::before").backgroundColor],
  };
}"""


def test_the_lab_identity_type_callouts_and_badges(shell, console, local_init_data):
    """CONSOLE_DESIGN.md sections 3.1 to 3.3: the wordmark in Plex Sans Condensed 600, upper case, --track-kicker; every
    number in Plex Mono with tabular figures; a callout is a rectangle with a leader line; a status badge has its colour
    on its icon and edge and its label in --ink (lab-day's serious is 4.01:1, under 4.5 for text)."""
    page = shell.page
    console.appearance.update(mode="pinned", pinned="lab-day")
    open_local(shell, console, local_init_data)
    shows(page, "home")
    got = page.evaluate(IDENTITY)
    assert got["word"] == ['"IBM Plex Sans Condensed"', "600", "uppercase", 16]
    assert got["numbers"] == [['"IBM Plex Mono"', "tabular-nums"]] * 4
    assert got["callout"] == ["0px", "solid", '""']
    assert got["badge"] == ["rgb(23, 32, 28)", "rgb(180, 83, 42)", "rgb(180, 83, 42)"]   # --ink; --status-serious
    assert shell.errors == [] and shell.csp == []


# --- the SDK (C3-4) and the local page's stand-ins (R4-1) --------------------------------------------------------------


def test_the_local_page_asks_telegram_nothing_and_signs_in_again_after_a_reload(shell, console, local_init_data):
    page = shell.page
    open_local(shell, console, local_init_data, "/runs")
    shows(page, "runs")
    assert page.evaluate("window.Telegram") is None
    assert "local session" in page.inner_text("#who")
    page.reload()                                                           # the fragment is gone: sessionStorage signs in
    shows(page, "runs")
    assert path_of(page, console.local) == "/#/runs"
    assert "local session" in page.inner_text("#who")
    assert shell.sessions == [f"tma {local_init_data}"] * 2
    assert len(console.db.sessions) == 2
    stored = page.evaluate("JSON.stringify([Object.entries(sessionStorage), Object.entries(localStorage)])")
    token = page.evaluate("import('/static/auth.js').then((m) => m.token())")
    assert token and token not in stored and local_init_data in stored      # the initData is kept, the token never
    assert not [url for _, url in shell.requests if token in url or "tgWebAppData" in url]     # neither is in a URL sent
    assert not [url for _, url in shell.requests if local_init_data in url or quote(local_init_data, safe="") in url]
    assert not [line for line in shell.lines if token in line or local_init_data in line]      # nor in the console
    assert shell.outside == [] and not [url for _, url in shell.requests if "telegram" in url]         # Playwright's request log
    assert shell.errors == [] and shell.csp == []


def test_a_views_main_button_is_one_page_button_that_follows_enabled(shell, console, views, local_init_data):
    page = shell.page
    views["new"] = MAIN_VIEW
    open_local(shell, console, local_init_data, "/new")
    shows(page, "new")
    button = page.locator("#main-action")
    assert button.count() == 1 and page.locator(".main-action").count() == 1
    assert button.inner_text() == "Start" and button.is_disabled()
    button.click(force=True)
    assert page.evaluate("window.__clicks") == 0
    page.evaluate("window.__main(true)")
    assert button.count() == 1 and button.is_enabled()
    button.click()                                                          # a real click: visible and not covered
    assert page.evaluate("window.__clicks") == 1
    go(page, "/")                                                           # the action leaves with its view
    shows(page, "home")
    assert button.count() == 0
    assert shell.errors == [] and shell.csp == []


def test_settings_is_reachable_from_the_top_bar(shell, console, local_init_data):
    page = shell.page
    open_local(shell, console, local_init_data)
    shows(page, "home")
    link = page.locator("header.topbar #settings-link")
    assert link.is_visible()
    link.click()
    shows(page, "settings")
    assert path_of(page, console.local) == "/#/settings"
    page.go_back()                                                          # the browser's back button for BackButton
    shows(page, "home")
    assert shell.errors == [] and shell.csp == []


def test_the_local_expired_panel_says_to_run_dsa_console_open_again_over_the_401s_message(shell, console):
    """R4-1 and C4-2: the fixed text, and under it the message of the 401 that ended the session."""
    page = shell.page
    open_local(shell, console, support.sign_init_data(support.local_fields(auth_date=AHEAD)))
    panel = page.locator('[data-panel="expired"]')
    panel.wait_for()
    assert panel.count() == 1
    assert panel.locator("h1").text_content() == "Session" + EXPIRED_LOCAL
    assert panel.locator("p").all_text_contents() == [auth.CLOCK_AHEAD_MESSAGE]       # under it, the 401's message
    assert page.inner_text("#who") == "not signed in"
    assert len(shell.errors) == 1 and FAILED_LOAD in shell.errors[0] and "401" in shell.errors[0]
    assert shell.outside == []


def test_with_the_sdk_the_client_holds_the_buttons_and_the_page_renders_none(shell, console, views, telegram_stub,
                                                                                    telegram_init_data):
    """The stub on 127.0.0.1: MainButton, BackButton, SettingsButton, the colour scheme and the header colours."""
    page = shell.page
    views["new"] = MAIN_VIEW
    console.appearance.update(mode="follow_telegram", pinned=None)          # dark is the default; this test follows the client
    page.add_init_script(telegram_stub(telegram_init_data, color_scheme="dark"))
    page.goto(f"{console.local}/#/new")
    shows(page, "new")
    calls = "() => window.__sdk.calls.map((c) => c.join(' '))"
    assert shell.sessions == [f"tma {telegram_init_data}"]                  # the SDK's initData, not the fragment's
    assert "local session" not in page.inner_text("#who")
    did = page.evaluate(calls)
    assert did[:3] == ["ready", "expand", "onEvent themeChanged"]
    # MainButton: the client's, disabled as the view asked; the page holds no button of its own (CONSOLE_UX_BRIEF.md:104)
    assert page.locator("#main-action").count() == 0 and page.locator(".main-action").count() == 0
    assert [c for c in did if c.startswith("MainButton")] == ["MainButton.setText Start", "MainButton.onClick",
                                                              "MainButton.disable", "MainButton.show"]
    page.evaluate("window.__main(true)")
    page.evaluate("window.__sdk.click('MainButton')")
    assert page.evaluate("window.__clicks") == 1
    assert (page.evaluate(calls))[-3:] == ["MainButton.onClick", "MainButton.enable", "MainButton.show"]
    # follow_telegram: the client's colour scheme, its themeChanged, and the header and background from --ground (6.9)
    assert page.get_attribute("html", "data-theme") == "lab-night"
    ground = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--ground').trim()")
    assert ground.upper() == GROUND["lab-night"]
    assert f"setHeaderColor {ground}" in did and f"setBackgroundColor {ground}" in did
    page.evaluate("window.__sdk.fire('themeChanged', 'light')")
    assert page.get_attribute("html", "data-theme") == "lab-day"
    day = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--ground').trim()")
    assert day.upper() == GROUND["lab-day"]
    assert (page.evaluate(calls))[-2:] == [f"setHeaderColor {day}", f"setBackgroundColor {day}"]
    # SettingsButton opens #/settings and replaces the top bar's link; BackButton shows on every route but #/
    assert "SettingsButton.show" in did and page.locator("#settings-link").is_hidden()
    assert "BackButton.show" in did
    page.evaluate("window.__sdk.click('SettingsButton')")
    shows(page, "settings")
    assert "MainButton.hide" in page.evaluate(calls)                        # the action left with its view
    page.evaluate("window.__sdk.click('BackButton')")                       # history.back()
    shows(page, "new")
    go(page, "/")
    shows(page, "home")
    assert (page.evaluate(calls))[-1] == "BackButton.hide"
    assert shell.outside == [] and shell.errors == [] and shell.csp == []


# --- the SDK off the local page (R4-2) ---------------------------------------------------------------------------------


def test_off_the_local_page_the_sdk_loads_first_and_its_init_data_signs_in(shell, console, telegram_stub,
                                                                                 telegram_init_data):
    page = shell.page
    launch = fragment(telegram_init_data, "/runs/abc?tab=plan")
    shell.serve_sdk(telegram_stub())                                        # its initData is the fragment's, read at its load
    page.goto(f"{console.edge}/#{launch}")
    shows(page, "run", {"id": "abc"}, "tab=plan")
    urls = [url for _, url in shell.requests]
    first_api = min(i for i, url in enumerate(urls) if "/api/" in url)
    assert urls.count(SDK_URL) == 1 and urls.index(SDK_URL) < first_api     # before any /api/ request
    assert page.evaluate("window.__sdk.hashAtLoad") == "#" + launch         # nothing had changed `location` yet
    assert shell.sessions == [f"tma {telegram_init_data}"]                  # POST /api/session carried that initData
    assert path_of(page, console.edge) == "/#/run/abc?tab=plan"
    assert page.inner_text("#who") == "Intellix 0.0.0-test"                # not a local session: is_local is false here
    assert page.evaluate("sessionStorage.length") == 0                      # with the SDK the page keeps no initData
    assert shell.outside == [SDK_URL] and shell.routed == [SDK_URL]
    shell.offline()
    assert shell.errors == [] and shell.csp == []


def test_off_the_local_page_a_failed_sdk_load_shows_the_network_panel_and_its_retry_signs_in(
        shell, console, telegram_stub, telegram_init_data):
    page = shell.page
    launch = fragment(telegram_init_data, "/runs")
    shell.serve_sdk(None)                                                   # aborted
    page.goto(f"{console.edge}/#{launch}")
    panel = page.locator('#view [data-panel="problem"][data-code="network"]')
    panel.wait_for()
    assert "Connection" in panel.text_content()
    assert not [url for _, url in shell.requests if "/api/" in url]         # no sign-in without the SDK
    assert page.evaluate("location.hash") == "#" + launch                   # the launch fragment is still whole
    assert page.evaluate("window.Telegram") is None
    shell.serve_sdk(telegram_stub())
    panel.get_by_role("button", name="Try again").click()
    shows(page, "runs")
    assert page.evaluate("window.__sdk.hashAtLoad") == "#" + launch
    assert shell.sessions == [f"tma {telegram_init_data}"]
    assert shell.outside == [SDK_URL, SDK_URL] and shell.routed == [SDK_URL, SDK_URL]
    shell.offline()
    assert shell.errors and all(FAILED_LOAD in line for line in shell.errors)
    assert shell.csp == []


def test_off_the_local_page_the_expired_panel_says_to_reopen_from_the_menu_button(shell, console, telegram_stub):
    """Section 2.5's other text, with the 401's message under it (C4-2)."""
    page = shell.page
    shell.serve_sdk(telegram_stub(support.sign_init_data(support.init_fields(auth_date=AHEAD))))
    page.goto(f"{console.edge}/")
    panel = page.locator('[data-panel="expired"]')
    panel.wait_for()
    assert panel.locator("h1").text_content() == "Session" + EXPIRED_EDGE
    assert panel.locator("p").all_text_contents() == [auth.CLOCK_AHEAD_MESSAGE]
    shell.offline()


# --- the review round: what the shell's modules promise each view (sections 6.1 and 6.2) --------------------------------

# a tall view that counts its mounts
TALL_VIEW = """import { h } from "./common.js";
export async function mount(el) {
  window.__mounts = (window.__mounts || 0) + 1;
  const box = h("section", "sec", "view NAME");
  box.dataset.view = "NAME";
  for (let i = 0; i < 200; i += 1) box.append(h("p", "", `line ${i}`));
  el.append(box);
}
"""
# mount() waits for the test (as for a module it imports, section 6.5), then sets the screen's action with its signal
LATE_ACTION_VIEW = """import { h, setMainButton } from "./common.js";
export async function mount(el, { signal }) {
  await new Promise((release) => { window.__release = release; });
  setMainButton({ text: "Approve plan", onClick() { window.__approved = true; }, signal });
  const box = h("section", "sec", "view gate");
  box.dataset.view = "gate";
  el.append(box);
  window.__late = true;
}
"""
# a view whose request the api refuses
REFUSED_VIEW = """import { api } from "../api.js";
export async function mount(el, { signal }) {
  window.__mounts = (window.__mounts || 0) + 1;
  await api("GET", "/api/probe", { signal });
}
"""
COMMON = "import('/static/views/common.js')"
SDK_CALLS = "() => window.__sdk.calls.map((c) => c.join(' '))"


def test_a_new_route_starts_at_the_top_and_a_refresh_keeps_the_place(shell, console, views, local_init_data):
    page = shell.page
    views["runs"] = TALL_VIEW.replace("NAME", "runs")
    views["cookbooks"] = TALL_VIEW.replace("NAME", "cookbooks")
    page.set_viewport_size({"width": 360, "height": 300})                   # shorter than the loading skeleton
    open_local(shell, console, local_init_data, "/runs")
    shows(page, "runs")
    page.evaluate("window.scrollTo(0, 2000)")
    assert page.evaluate("window.scrollY") == 2000
    page.locator("#refresh").evaluate("(button) => button.click()")         # the top bar's Refresh mounts the view again
    page.wait_for_function("() => window.__mounts === 2")
    shows(page, "runs")
    assert page.evaluate("window.scrollY") > 0                              # the same route again: not sent to the top
    page.evaluate("window.scrollTo(0, 2000)")
    go(page, "/cookbooks")
    shows(page, "cookbooks")
    assert page.evaluate("window.scrollY") == 0                             # a new route starts at the top
    assert shell.errors == [] and shell.csp == []


def test_a_main_button_is_enabled_unless_the_view_says_otherwise(shell, console, views, local_init_data):
    """Section 6.2's default: `enabled = true`."""
    page = shell.page
    views["new"] = MAIN_VIEW
    open_local(shell, console, local_init_data, "/new")
    shows(page, "new")
    page.evaluate("window.__main()")                                        # no `enabled` at all
    button = page.locator("#main-action")
    assert button.count() == 1 and button.is_enabled()
    button.click()
    assert page.evaluate("window.__clicks") == 1


def test_a_discarded_views_main_button_is_never_shown(shell, console, views, local_init_data):
    """A view that was left sets no action: the gate's "Approve plan" never lands on Home (section 6.1's discarded view)."""
    page = shell.page
    views["gate"] = LATE_ACTION_VIEW
    open_local(shell, console, local_init_data, "/run/r1/gate/g1")
    page.wait_for_function("() => typeof window.__release === 'function'")
    go(page, "/")
    shows(page, "home")
    page.evaluate("window.__release()")
    page.wait_for_function("() => window.__late === true")                  # the late view ran to its end
    shows(page, "home")
    assert page.locator("#main-action").count() == 0 and page.evaluate("window.__approved") is None
    # A view that is still shown keeps its action, and the action leaves when the view's signal is aborted.
    state = page.evaluate(COMMON + """.then((m) => {
      const count = () => document.querySelectorAll("#main-action").length;
      const text = () => document.getElementById("main-action")?.textContent;
      const first = new AbortController();
      const out = [];
      m.setMainButton({ text: "First", onClick() {}, signal: first.signal });
      out.push([count(), text()]);
      first.abort();
      out.push([count(), text()]);
      const second = new AbortController();
      m.setMainButton({ text: "Second", onClick() {}, signal: second.signal });
      m.setMainButton({ text: "Third", onClick() {} });                     // a newer action replaces it
      second.abort();                                                       // and is not the older signal's to remove
      out.push([count(), text()]);
      m.clearMainButton();
      out.push([count(), text()]);
      return out;
    })""")
    assert state == [[1, "First"], [0, None], [1, "Third"], [0, None]]
    assert shell.errors == [] and shell.csp == []


def test_with_the_sdk_a_discarded_view_never_reaches_the_clients_main_button(shell, console, views, telegram_stub,
                                                                              telegram_init_data):
    page = shell.page
    views["gate"] = LATE_ACTION_VIEW
    page.add_init_script(telegram_stub(telegram_init_data))
    page.goto(f"{console.local}/#/run/r1/gate/g1")
    page.wait_for_function("() => typeof window.__release === 'function'")
    go(page, "/")
    shows(page, "home")
    page.evaluate("window.__release()")
    page.wait_for_function("() => window.__late === true")
    assert not [c for c in page.evaluate(SDK_CALLS) if c.startswith("MainButton")]
    assert shell.errors == [] and shell.csp == []


def test_a_view_that_is_there_and_does_not_load_is_an_error_not_a_missing_screen(shell, console, views, local_init_data):
    """Only a module whose file answers 404 is "not available yet"; a built one that fails is shown and thrown."""
    page = shell.page
    views["ops"] = "const settings = null;\nsettings.theme;\nexport async function mount() {}\n"
    views["engines"] = "export const notMount = 1;\n"
    open_local(shell, console, local_init_data, "/ops")
    panel = page.locator('#view [data-panel="problem"]')
    panel.wait_for()
    assert panel.get_attribute("data-code") == "client"
    text = panel.text_content()
    assert "views/ops.js failed to load" in text and "This screen is not available yet" not in text
    assert page.evaluate(NOT_BUSY)
    until(page, lambda: [line for line in shell.errors if line.startswith("uncaught: ")])     # in the console, too
    seen = len(shell.errors)
    go(page, "/engines")
    page.wait_for_function("() => (document.querySelector('#view [data-panel]')?.textContent || '').includes('engines')")
    assert panel.get_attribute("data-code") == "client" and "views/engines.js exports no mount" in panel.text_content()
    until(page, lambda: len(shell.errors) > seen)
    assert "exports no mount" in shell.errors[-1]
    page.route("**/static/views/cookbooks.js", lambda route: route.fulfill(status=502, body="bad gateway"))
    go(page, "/cookbooks")                                                  # there, and answered 502: the network panel
    page.wait_for_selector('#view [data-panel="problem"][data-code="network"]')
    assert "GET /static/views/cookbooks.js did not reach the console's server (502)" in panel.text_content()
    page.unroute("**/static/views/cookbooks.js")
    page.route("**/static/views/recipes.js", lambda route: route.abort())  # the file cannot be asked for at all
    go(page, "/recipes")
    page.wait_for_selector('#view [data-panel="problem"][data-code="network"]')
    assert "GET /static/views/recipes.js did not reach the console's server" in panel.text_content()
    page.unroute("**/static/views/recipes.js")
    panel.get_by_role("button", name="Try again").click()                   # each of these panels has a retry
    shows(page, "recipes")
    assert shell.csp == []


def test_a_views_api_error_shows_its_panel_with_a_retry(shell, console, views, local_init_data):
    page = shell.page
    views["runs"] = REFUSED_VIEW
    body = json.dumps({"error": {"code": "conflict", "message": "ZQ this gate was already decided"}})
    page.route("**/api/probe", lambda route: route.fulfill(status=409, content_type="application/json", body=body))
    open_local(shell, console, local_init_data, "/runs")
    panel = page.locator('#view [data-panel="problem"][data-code="conflict"]')
    panel.wait_for()
    text = panel.text_content()
    assert "Conflict" in text and "ZQ this gate was already decided" in text and "conflict, HTTP 409" in text
    assert page.evaluate(NOT_BUSY)
    panel.get_by_role("button", name="Try again").click()
    page.wait_for_function("() => window.__mounts === 2")
    assert [line for line in shell.errors if FAILED_LOAD not in line] == []  # the api's refusal is no uncaught error
    assert shell.csp == []


def test_the_api_client_sends_the_bearer_the_key_and_the_json_body(shell, console, local_init_data):
    """Section 6.2 on 127.0.0.1 (a secure context, so `crypto.randomUUID` is there)."""
    page = shell.page
    open_local(shell, console, local_init_data)
    shows(page, "home")
    sent: list[dict] = []
    held = []

    def answer(route):
        sent.append({**route.request.headers, "method": route.request.method, "body": route.request.post_data})
        route.fulfill(status=200, content_type="application/json", body='{"ok": true}')

    page.route("**/api/probe", answer)
    page.route("**/api/slow", lambda route: held.append(route))             # asked for, never answered
    token = page.evaluate("import('/static/auth.js').then((m) => m.token())")
    out = page.evaluate("""() => import('/static/api.js').then(async (m) => {
      const keys = [m.newKey(), m.newKey()];
      const posted = await m.api("POST", "/api/probe", { body: { a: 1, b: ["x"] }, key: keys[0] });
      await m.api("GET", "/api/probe", { key: keys[1] });
      const hung = new Promise((done) => setTimeout(() => done("no timeout"), 4000));
      const late = m.api("GET", "/api/slow", { timeoutMs: 300 }).catch((e) => [e.name, e.status, e.code, e.message]);
      const slow = await Promise.race([hung, late]);
      const left = new AbortController();
      const gone = m.api("GET", "/api/slow", { signal: left.signal }).catch((e) => e.name);
      left.abort();
      let outside;
      try { await m.api("GET", "/static/app.js"); } catch (e) { outside = e.name; }
      return { keys, posted, slow, gone: await gone, outside };
    })""")
    first, second = out["keys"]
    assert first != second and all(len(key) == 32 and set(key) <= set("0123456789abcdef") for key in out["keys"])
    assert out["posted"] == {"ok": True}
    post, get = sent
    assert post["method"] == "POST" and post["authorization"] == f"Bearer {token}" and post["idempotency-key"] == first
    assert post["content-type"] == "application/json" and json.loads(post["body"]) == {"a": 1, "b": ["x"]}
    assert get["method"] == "GET" and get["authorization"] == f"Bearer {token}" and "idempotency-key" not in get
    assert out["slow"] == ["ApiError", 0, "network", "GET /api/slow got no answer within 0 s"]     # the client's own code
    assert out["gone"] == "AbortError"                                      # the caller left: nothing failed
    assert out["outside"] == "TypeError"                                    # not an /api/ path: refused, never fetched
    assert len([url for _, url in shell.requests if url.endswith("/static/app.js")]) == 1          # the page's own load
    assert page.locator("[data-panel]").count() == 0                        # none of this ended the session
    assert shell.csp == []


def test_the_toast_and_the_formats(shell, console, local_init_data):
    page = shell.page
    open_local(shell, console, local_init_data)
    shows(page, "home")
    page.evaluate(COMMON + ".then((m) => { m.toast('Saved 3 rows'); m.toast('It broke', 'trap'); })")
    toasts = page.locator(".toasts .toast")
    assert toasts.count() == 2
    assert [t.locator("p").text_content() for t in toasts.all()] == ["Saved 3 rows", "It broke"]
    assert [t.get_attribute("role") for t in toasts.all()] == ["status", "alert"]
    assert [t.get_attribute("data-kind") for t in toasts.all()] == ["info", "trap"]
    toasts.first.get_by_role("button", name="Dismiss notification").evaluate("(button) => button.click()")
    assert toasts.count() == 1
    formats = page.evaluate(COMMON + """.then((m) => {
      let kind;
      try { m.skeleton(document.createElement("div"), "nope"); } catch (e) { kind = e.name; }
      return [m.fmtUsd(0.84), m.fmtUsd(0.004), m.fmtUsd(0), m.fmtUsd(null), m.fmtDuration(12), m.fmtDuration(185),
              m.fmtDuration(3720), m.fmtDuration(undefined), m.fmtTime(null), m.fmtTime("not a time"), kind];
    })""")
    assert formats == ["$0.84", "<$0.01", "$0.00", "n/a", "12 s", "3 min 05 s", "1 h 02 min", "n/a", "n/a", "not a time",
                       "RangeError"]
    assert "2026" in page.evaluate(COMMON + ".then((m) => m.fmtTime('2026-11-18T10:00:00Z'))")
    assert shell.errors == [] and shell.csp == []


@pytest.mark.parametrize(("version", "back", "colours"), [("6.0", False, False), ("6.5", True, False), ("6.9", True, True)])
def test_an_older_client_gets_only_what_its_version_has(shell, console, telegram_stub, telegram_init_data, version, back,
                                                        colours):
    """BackButton is 6.1's, the header and background colours 6.9's, SettingsButton 7.0's; below 7.0 the link stays."""
    page = shell.page
    page.add_init_script(telegram_stub(telegram_init_data, version=version))
    page.goto(f"{console.local}/#/runs")
    shows(page, "runs")
    did = page.evaluate(SDK_CALLS)
    assert ("BackButton.show" in did) is back and bool([c for c in did if c.startswith("BackButton")]) is back
    assert bool([c for c in did if c.startswith(("setHeaderColor", "setBackgroundColor"))]) is colours
    assert not [c for c in did if c.startswith("SettingsButton")]
    assert page.locator("#settings-link").is_visible()
    assert shell.errors == [] and shell.csp == []


def test_the_back_button_with_no_history_lands_on_home(shell, console, telegram_stub, telegram_init_data):
    page = shell.page
    page.add_init_script(telegram_stub(telegram_init_data))
    page.goto(f"{console.local}/#/runs")
    shows(page, "runs")
    # the client opened the console on this route: nothing to go back to (Playwright's own page starts with an entry)
    page.evaluate("Object.defineProperty(history, 'length', { get: () => 1 })")
    assert page.evaluate("history.length") == 1
    page.evaluate("window.__sdk.click('BackButton')")
    shows(page, "home")
    assert path_of(page, console.local) == "/#/"
    assert shell.errors == [] and shell.csp == []


# --- the review round: sign-in on the local page, and what the URL may not do -------------------------------------------


def test_the_local_page_without_a_sign_in_says_to_run_dsa_console_open(shell, console, telegram_stub):
    """A bookmark or a new tab on 127.0.0.1: the bot's menu button opens another page, so the local text shows."""
    page = shell.page
    page.goto(console.local + "/")
    panel = page.locator('#view [data-panel="problem"][data-code="missing_field"]')
    panel.wait_for()
    text = panel.text_content()
    assert "Run `dsa console open` on this PC" in text and "menu button" not in text
    assert auth.MESSAGES["missing_field"] in text
    assert panel.get_by_role("button").count() == 0                         # trying again cannot sign in
    assert shell.sessions == ["tma"] and shell.outside == []
    # Off the local page the same refusal keeps Telegram's instruction and its retry.
    shell.serve_sdk(telegram_stub(""))
    page.goto(console.edge + "/")
    panel.wait_for()
    assert "Open the console from the bot's menu button" in panel.text_content()
    assert panel.get_by_role("button", name="Try again").count() == 1
    shell.offline()


def test_a_fragment_the_server_refuses_never_replaces_the_stored_init_data(shell, console, local_init_data):
    """A link to `#tgWebAppData=<anything>` cannot end a working tab's reload sign-in."""
    page = shell.page
    open_local(shell, console, local_init_data, "/runs")
    shows(page, "runs")
    page.goto("about:blank")
    page.goto(f"{console.local}/#/run/1?tgWebAppData=attacker-garbage")     # a full load: the page boots on this fragment
    panel = page.locator('#view [data-panel="problem"]')
    panel.wait_for()
    assert panel.get_attribute("data-code") in ("hash_mismatch", "missing_field")
    assert page.evaluate("Object.values(sessionStorage)") == [local_init_data]
    page.goto("about:blank")
    page.goto(console.local + "/")                                          # no fragment: the stored initData signs in
    shows(page, "home")
    assert shell.sessions == [f"tma {local_init_data}", "tma attacker-garbage", f"tma {local_init_data}"]
    assert len(console.db.sessions) == 2
    assert shell.outside == [] and shell.csp == []


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example/x", "javascript:alert(1)",
                                    "/static/vendor/x.js", "/../../api/me"])
def test_a_value_of_the_url_never_navigates_the_page_or_picks_a_module(shell, console, local_init_data, target):
    """`?r=` and the hash name a route of the table or nothing: the page stays on its own origin."""
    page = shell.page
    for url in (f"{console.local}/?r={quote(target, safe='')}#{fragment(local_init_data)}",
                f"{console.local}/#{fragment(local_init_data, target)}"):
        page.goto("about:blank")
        page.goto(url)
        panel = page.locator('#view [data-panel="problem"][data-code="not_found"]')
        panel.wait_for()
        assert page.url == f"{console.local}/#{target}"
        assert page.locator("[data-view]").count() == 0
    assert not [u for _, u in shell.requests if "/static/views/" in u and not u.endswith("/common.js")]     # no module asked
    assert shell.outside == [] and shell.errors == [] and shell.csp == []


def test_a_head_check_that_never_answers_ends_in_the_network_panel(shell, console, views, local_init_data):
    """The 15 s limit of the existence check: a HEAD the server never answers is status 0, not a spinner for good."""
    page = shell.page
    views["recipes"] = "const settings = null;\nsettings.theme;\nexport async function mount() {}\n"
    open_local(shell, console, local_init_data, "")
    shows(page, "home")
    page.clock.install()
    heads: list[str] = []
    page.route("**/static/views/recipes.js", lambda route: heads.append(route.request.url) if route.request.method == "HEAD"
               else route.fallback())                                      # a HEAD is held, never answered
    go(page, "/recipes")
    until(page, lambda: heads)                                              # the check has started: its timer is set
    page.clock.fast_forward(16000)
    page.wait_for_selector('#view [data-panel="problem"][data-code="network"]')
    assert "GET /static/views/recipes.js did not reach the console's server" in page.inner_text("#view")
    assert page.evaluate(NOT_BUSY)
