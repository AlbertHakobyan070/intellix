"""AGENT_STUDIO.md section 12's "axe is clean", by axe-core 4.14.0 itself (tests/ui/vendor; tests/ui/conftest.py's
`load_axe` and `axe`): WCAG 2.0, 2.1 and 2.2 A and AA and axe's best practices, over the console's page as it is served.

The matrix: Home at the building, floor (bench) and agent (analyst) stops, the List and the Roster, Runs, Run's default tab
and Run's studio tab (the replay), each at the phone (390 x 844) and the desktop (1280 x 800), in every theme a view can be
in: lab-night and lab-day (lab.css, Appearance's defaults), the kit's ledger and dark and the ten Noetrix themes
(docs/contracts/M7.md section 6.4; CONSOLE_DESIGN.md section 3.2: selectable in Settings). The page is tests/ui/
test_home.py's harness over fakes with the real static files and CSP, reloaded onto S3's real `studio/scene/scene.js`
(the CSP header of that load is server.CSP, byte-equal), and the theme is changed in place as Settings does (`dsa:appearance`).
In lab-night and lab-day every rule of the tags runs; in the other twelve only the colour rules, since a theme changes
custom properties alone, so the same DOM can answer differently only there (`COLOUR_RULES`). The error states are a second
matrix over the same page (`STATES`): views/common.js's problem panel under a page's h1 and filling the view, and app.js's
expired panel.

Zero violations is the rule. Some are pinned, for the lead's ruling (a new one fails, a fixed one must leave):
- `SCENE_PENDING`: a node of S3's markup under `[data-studio]` (the scene's labels and chips), which the studio's art
  pass rewrites in parallel; per view and size, equal to what axe finds there;
- `OCCLUSION_PENDING`: a scene node that only the console's own markup covers (section 30.4's occlusion), not the scene's;
- `THEME_PENDING`: color-contrast outside the lab themes whose text colour is one of the theme's own tokens named there,
  on one of that theme's surfaces (--ground, --panel or --panel-2; --accent, for --on-fill), nowhere else;
  `test_each_pending_theme_token_is_under_4_5_to_1` holds each entry to its CSS;
- `OFF_SURFACE`: such a pending token on a background that is not a surface, by its node, per view and size.
axe's "incomplete" results on the console's markup are pinned in the lab themes (`INCOMPLETE`, per view and size): a
regression axe can only call "incomplete" (aria-hidden-focus on Home at the phone, where axe takes the full-height stage
for a modal) changes them. No aria-hidden-focus is incomplete anywhere. The scene's incomplete results are printed (-s).
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

import pytest

pytest.importorskip("playwright")

from ds_agents.api import server  # noqa: E402
from tests.ui import test_home as harness  # noqa: E402
from tests.ui import test_studio_ui as ui  # noqa: E402
from tests.ui.conftest import axe, load_axe  # noqa: E402

pytestmark = pytest.mark.ui

RUN, OTHER = harness.RUN, "run_01JBBBBBBBBBBBBBBBBBBBBBBB"
STATIC = server.STATIC_DIR
LAB = ("lab-night", "lab-day")
THEMES = (*LAB, "ledger", "dark", *(t["id"] for t in json.loads((STATIC / "themes-noetrix.json").read_text("utf-8"))))
COLOUR_RULES = ("color-contrast", "link-in-text-block")
SIZES = {"phone": (390, 844), "desktop": (1280, 800)}
# each view: its route, and what shows once it is painted (a selector and its least count)
VIEWS = {"building": ("/", ".lab[data-state=ready]", 1), "floor": ("/studio/floor/bench", ".stop-card [data-card=floor]", 1),
         "agent": ("/studio/agent/analyst", ".stop-card [data-card=agent]", 1),
         "list": ("/?view=list", ".lab-mode [data-list=agents] tbody tr", 7),
         "roster": ("/?view=roster", ".lab-mode .roster-tile", 8), "runs": ("/runs", ".runs-page .runlist a.run-row", 2),
         "run": (f"/run/{RUN}", ".run-body .run-facts", 1),
         "replay": (f"/run/{OTHER}?tab=studio", ".run-body [data-replay] [data-tick]", 1)}
# each error state, reached from Runs: its route, and its panel
STATES = {"problem": (f"/run/{OTHER}?tab=studio", ".run-body [data-panel=problem]"),       # the timeline refused (503)
          "missing": ("/nowhere", "#view > div > [data-panel=problem]"),                    # no screen: the panel is the page
          "expired": (f"/run/{OTHER}", "#view > [data-panel=expired]")}                     # the run's read answers 401
# S3's markup (studio/scene/scene.js), for the art pass:
# - label-content-name-mismatch, the six level marks: the name ("BENCH, level +3: 2 here, ...") does not hold the visible
#   text ("▽ +3 BENCH") in order; it should start with it ("+3 BENCH: 2 here, 0 waiting for you, 0 blocked");
# - label-content-name-mismatch, an agent's tag: its name and state chips are adjacent spans, so axe reads its visible text
#   as "Analystworking"; a space between the chips (a text node) gives "Analyst working", which its name holds;
# - target-size at the phone: the kernels and outbox chips at the floor stop, and the ledger chip in the replay, lie under
#   other chips or buttons of the scene.
MARKS = {("label-content-name-mismatch", f'button[data-level="{level}"]')
         for level in ("lobby", "drafting", "stacks", "bench", "press", "review")}
TAG = {("label-content-name-mismatch", 'button[data-agent="analyst"]')}


def small(*buttons: str) -> set[tuple[str, str]]:
    return {("target-size", f"button[{one}]") for one in buttons}


SCENE_PENDING = {
    ("building", "phone"): MARKS, ("building", "desktop"): MARKS,
    ("floor", "phone"): MARKS | TAG | small('data-station="kernels"', 'data-station="outbox"'), ("floor", "desktop"): MARKS | TAG,
    ("agent", "phone"): TAG, ("agent", "desktop"): TAG,
    ("run", "phone"): MARKS, ("run", "desktop"): MARKS, ("replay", "phone"): MARKS | small('data-station="ledger"'),
    ("replay", "desktop"): MARKS,
    # Run's studio tab with no timeline: the scene's marks (at the phone the lobby's is display:none in that framing)
    ("problem", "phone"): MARKS - {("label-content-name-mismatch", 'button[data-level="lobby"]')}, ("problem", "desktop"): MARKS}
# Not the scene's to fix, for the lead's ruling: at the agent stop on the phone the intake tag lies under the local page's
# #main-action (views/common.js, the console's markup; axe's related nodes are #main-action alone). Section 30.4 defines
# setOcclusion as the sheet's height only, so the scene is not told of that button: either home.js counts #main-action in
# the occlusion (a contract change) or the scene keeps its tags out of that band.
OCCLUSION_PENDING = {("agent", "phone"): small('data-agent="intake"')}
# For the lead's ruling: the kit's ledger and dark (tokens.css, hash-locked) and the Noetrix themes (themes-noetrix.css,
# generated) keep --ink-faint for non-text (the kit's .meta, .tw th and caption, .label and .kpi-k set text in it); --accent
# is the kit's link colour and --on-fill the text of its filled buttons (.btn-a, the pressed speed); --trap the kicker of
# the problem and expired panels (the kit's .callout head, --kc); tokyo-night's --ink-dim.
FAINT, LINK, FILL, TRAP = "ink-faint", "accent", "on-fill", "trap"
SURFACES = ("ground", "panel", "panel-2")
THEME_PENDING: dict[str, set[str]] = {
    "ledger": {FAINT, LINK, FILL}, "dark": {FAINT, TRAP}, "tokyo-night": {FAINT, "ink-dim"},
    "nordic-slate-frosted-glass": {FAINT, LINK, FILL}, "atelier-cream-indigo": {FAINT, LINK, FILL},
    "matcha-dragon-fruit": {FAINT, LINK, FILL, TRAP}, "retro-futuristic": {FAINT, LINK, FILL},
    "matcha-dragon-fruit-dark": {FAINT}, "obsidian-electric-iris": {FAINT, FILL}, "warm-espresso-smoked-coppe": {FAINT, TRAP},
    "high-voltage": {FAINT, TRAP}, "midnight-sorbet": {FAINT}}
# A pending token off the surfaces, (theme, rule, target) per view and size, for the same ruling: the current rail row's
# elevation, tokyo-night's --ink-dim on its --accent-soft over --panel (app.css's .rail-level[aria-current]), 3.46:1. A
# lifted --ink-dim need not clear it, so it stays named here.
OFF_SURFACE = {("floor", "desktop"): {
    ("tokyo-night", "color-contrast", 'a[href$="#/studio/floor/bench"][aria-current="page"][data-level="bench"] > .elev')}}
# The console's incomplete results in lab-night and lab-day, per view (or state) and size, {rule: nodes}; none elsewhere.
# color-contrast: the phone's sheet handle "⌃" (Home), the current floor tick's one digit (the floor, phone) and Runs'
# three <select> filters (their arrow is a background gradient). label-content-name-mismatch ("unable to determine"): the
# back link "‹" (the floor and the agent), the sheet handle (Home, phone) and the "R" review tick (the stops, phone).
INCOMPLETE = {
    ("building", "phone"): Counter({"color-contrast": 1, "label-content-name-mismatch": 2}),
    ("floor", "phone"): Counter({"color-contrast": 2, "label-content-name-mismatch": 3}),
    ("floor", "desktop"): Counter({"label-content-name-mismatch": 1}),
    ("agent", "phone"): Counter({"color-contrast": 1, "label-content-name-mismatch": 3}),
    ("agent", "desktop"): Counter({"label-content-name-mismatch": 1}),
    ("list", "phone"): Counter({"color-contrast": 1, "label-content-name-mismatch": 1}),
    ("roster", "phone"): Counter({"color-contrast": 1, "label-content-name-mismatch": 1}),
    ("runs", "phone"): Counter({"color-contrast": 3}), ("runs", "desktop"): Counter({"color-contrast": 3})}
# the scene's labels at rest: their positions unchanged over 100 ms
STILL = """async () => {
  const at = () => [...document.querySelectorAll('[data-studio] button')].map((b) => b.style.transform + b.style.display).join();
  for (let last = null, n = 0; n < 50; n += 1) {
    await new Promise((r) => setTimeout(r, 100));
    if (at() === last) return true;
    last = at();
  }
  return false;
}"""


@pytest.fixture
def lab(chromium, console, local_init_data):
    yield from harness.make_lab(chromium, console, local_init_data)


def every_view() -> harness.Api:
    """busy_analyst()'s studio with a gate waiting and a run active; two runs listed: RUN waiting at its plan gate (with a
    banner and a withheld field), OTHER completed, whose replay is t2_ab_test's timeline."""
    waiting = {"status": "awaiting_gate", "status_label": "waiting for your approval", "needs_you": 1}
    api = harness.Api(ui.busy_analyst(), harness.home(waiting=(harness.item(),), active=(harness.card(),)))
    done = harness.card(run_id=OTHER, title="Churn model", status="completed", status_label="completed", data_policy="local_only")
    api.pages[None] = {"runs": [harness.card(**waiting), done], "next_before": None}
    api.details[RUN] = harness.detail(run=harness.card(**waiting), waiting=[harness.item()], banners=["gate_card_no_chat"],
                                      withheld=["steps[*].outputs[*].sha256"])
    api.details[OTHER] = harness.detail(run=done)
    return api


def at_real_scene(lab, console, route: str, size: tuple[int, int]):
    """`route` over every_view(), reloaded onto S3's real scene at the chosen quality "high" (no auto step-down, so the
    labels lie out the same under load); axe loaded. The reload's CSP header is the console's own."""
    console.appearance.update(studio_quality="high")
    view = lab(every_view(), route, size=size)
    page = view.page
    timeline = {**ui.t2_timeline(), "run_id": OTHER}
    page.route(ui.TIMELINE, lambda r: harness._json(r, timeline))
    view.until(lambda: page.locator(".lab, .runs-page, .run-page").count() == 1, "the view")
    page.unroute(f"{console.local}{ui.SCENE_JS}")
    served = page.reload()
    assert served.headers["content-security-policy"] == server.CSP
    load_axe(page, console.local)
    return view


def sort_out(result: dict[str, Any], theme: str) -> tuple[list[Any], set[tuple[str, str]]]:
    """(the console's violations, the scene's (rule, target)), past THEME_PENDING's tokens on their theme's surfaces."""
    console, scene = [], set()
    for v in result["violations"]:
        for n in v["nodes"]:
            if (v["id"] == "color-contrast" and theme not in LAB and n["fg"] in THEME_PENDING.get(theme, set())
                    and n["bg"] in (("accent",) if n["fg"] == FILL else SURFACES)):
                continue
            if n["scene"]:
                scene.add((v["id"], n["target"]))
            else:
                console.append((v["id"], n))
    return console, scene


def console_incomplete(result: dict[str, Any]) -> Counter[str]:
    return Counter({v["id"]: n for v in result["incomplete"] if (n := sum(not one["scene"] for one in v["nodes"]))})


def axe_in_every_theme(view, console, key: tuple[str, str]) -> None:
    """axe over the page as it stands, in each theme: axe ran and saw text (color-contrast passed somewhere), nothing of the
    console's violates but OFF_SURFACE's, what violates on the scene's markup is SCENE_PENDING's and OCCLUSION_PENDING's,
    the console's incomplete results in the lab themes are INCOMPLETE's, and no aria-hidden-focus is incomplete. Every
    theme's incomplete rules are printed (-s)."""
    page = view.page
    found, detail, scene, mine_incomplete, printed = set(), [], set(), {}, {}
    for theme in THEMES:
        page.evaluate("(a) => window.dispatchEvent(new CustomEvent('dsa:appearance', { detail: a }))",
                      {**console.appearance, "mode": "pinned", "pinned": theme})
        view.until(lambda theme=theme: view.get("document.documentElement.dataset.theme") == theme, theme)
        result = axe(page, None if theme in LAB else COLOUR_RULES)
        assert "color-contrast" in result["passes"], (theme, result["passes"])     # axe ran, and saw the page's text
        mine, theirs = sort_out(result, theme)
        found |= {(theme, rule, n["target"]) for rule, n in mine}
        detail += [(theme, rule, n) for rule, n in mine]
        scene |= theirs
        assert "aria-hidden-focus" not in {v["id"] for v in result["incomplete"]}, theme
        if theme in LAB:
            mine_incomplete[theme] = console_incomplete(result)
        printed[theme] = {v["id"]: len(v["nodes"]) for v in result["incomplete"]}
    print(json.dumps({"at": key, "console": mine_incomplete, "incomplete": printed}))
    assert found == OFF_SURFACE.get(key, set()), detail
    assert scene == SCENE_PENDING.get(key, set()) | OCCLUSION_PENDING.get(key, set())
    assert mine_incomplete == dict.fromkeys(LAB, INCOMPLETE.get(key, Counter())), mine_incomplete


def at_view(lab, console, name: str, size: str):
    """VIEWS[name] at SIZES[size] by at_real_scene(), painted, with the real scene's labels at rest where there is a scene."""
    route, painted, least = VIEWS[name]
    view = at_real_scene(lab, console, route, SIZES[size])
    page = view.page
    view.until(lambda: page.locator(painted).count() >= least, f"the {name} view")
    if name != "runs":
        view.until(lambda: view.get("document.querySelectorAll('[data-studio] button[aria-label]').length") >= 7,
                   "the real scene's labels")
        assert view.get("window.__scene ?? null") is None
        assert page.evaluate(STILL), "the scene's labels never came to rest"
    return view


@pytest.mark.parametrize("size", sorted(SIZES))
@pytest.mark.parametrize("name", list(VIEWS))
def test_every_view_at_each_size_in_every_theme_is_axe_clean(lab, console, name, size):
    """Each view of the matrix by at_view(), in each theme, as axe_in_every_theme() holds it."""
    view = at_view(lab, console, name, size)
    axe_in_every_theme(view, console, (name, size))
    view.clean()


@pytest.mark.parametrize("size", sorted(SIZES))
@pytest.mark.parametrize("state", list(STATES))
def test_the_problem_and_expired_panels_at_each_size_in_every_theme_are_axe_clean(lab, console, state, size):
    """Each error state, reached from Runs over the same reloaded page: the problem panel in Run's studio tab (under the
    page's h1), the problem panel of a route with no screen (the page), the expired panel (the page); in each theme, as
    axe_in_every_theme() holds it."""
    view = at_view(lab, console, "runs", size)
    page = view.page
    route, panel = STATES[state]
    if state == "problem":
        page.route(ui.TIMELINE, lambda r: harness._refuse(r, (503, "unavailable", "the timeline is not ready")))
    if state == "expired":
        view.api.details[OTHER] = (401, "expired", "The session has ended.")
    view.go(route)
    view.until(lambda: page.locator(panel).count() == 1, f"the {state} panel")
    if state == "problem":                                       # Run's studio tab: the real scene, its six marks at rest
        view.until(lambda: page.locator("[data-studio] button[data-level]").count() == 6, "the scene's marks")
        assert page.evaluate(STILL), "the scene's labels never came to rest"
    axe_in_every_theme(view, console, (state, size))
    view.clean(*{"problem": ("/studio/timeline",), "missing": (), "expired": (f"/api/runs/{OTHER}",)}[state])


# --- the control: real axe names known faults ----------------------------------------------------------------------------

# One fault per rule, appended to the page's main landmark: axe must name each, so a clean answer is not a vacuous one.
BROKEN = """() => {
  const box = document.createElement('div');
  const faint = document.createElement('p');
  faint.textContent = 'faint';
  faint.style.setProperty('color', '#777');
  faint.style.setProperty('background-color', '#888');
  const unnamed = document.createElement('button');
  for (const k of ['width', 'height']) unnamed.style.setProperty(k, '44px');
  const list = document.createElement('ul');
  list.append(document.createElement('div'));
  const hidden = document.createElement('div');
  hidden.setAttribute('aria-hidden', 'true');
  hidden.append(document.createElement('button'));
  hidden.firstChild.textContent = 'hidden';
  const tabs = document.createElement('div');
  tabs.setAttribute('role', 'tablist');
  tabs.append(document.createElement('button'));
  tabs.firstChild.textContent = 'not a tab';
  box.append(faint, unnamed, list, hidden, tabs);
  document.getElementById('main').append(box);
}"""
BROKEN_RULES = Counter({"aria-hidden-focus": 1, "aria-required-children": 1, "button-name": 1, "color-contrast": 1, "list": 1})
# Home at the phone: axe takes the full-height stage for an open modal, and can only call aria-hidden-focus "incomplete"
HIDDEN = Counter({"aria-hidden-focus": 1})


def failing(result: dict[str, Any]) -> Counter[str]:
    """Each violated rule with its node count (axe's selectors for the nodes change as nodes are added, the counts don't)."""
    return Counter({v["id"]: len(v["nodes"]) for v in result["violations"]})


@pytest.mark.parametrize(("name", "violated", "incomplete"),
                         [("runs", BROKEN_RULES, Counter()), ("building", BROKEN_RULES - HIDDEN, HIDDEN)])
def test_axe_names_each_known_fault_and_nothing_else(lab, console, name, violated, incomplete):
    """At the phone in lab-night, five faults appended to the page are each reported by the axe the matrix runs, and
    nothing else changes: on Runs all five as violations; on Home's building aria-hidden-focus as one more incomplete node
    of the console's, which the matrix's INCOMPLETE pin would catch."""
    view = at_view(lab, console, name, "phone")
    page = view.page
    first = axe(page)
    page.evaluate(BROKEN)
    then = axe(page)
    before, after = failing(first), failing(then)
    assert (after - before, before - after) == (violated, Counter()), (before, after)
    before, after = console_incomplete(first), console_incomplete(then)
    assert (after - before, before - after) == (incomplete, Counter()), (before, after)
    view.clean()


# --- the pending theme tokens are what their CSS says ----------------------------------------------------------------------

def _block(css: str, theme: str) -> dict[str, str]:
    m = re.search(r':root\[data-theme="' + theme + r'"\][^{]*\{([^}]*)\}', css)
    assert m, f"no block for {theme}"
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9A-Fa-f]{6})\s*;", m.group(1)))


def _contrast(a: str, b: str) -> float:
    def lum(colour: str) -> float:
        r, g, b = ((c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
                   for c in (int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_a_pending_token_passes_on_its_themes_surfaces_and_nowhere_else():
    """sort_out() lets a THEME_PENDING token's color-contrast through on one of its theme's surfaces (--accent, for
    --on-fill) and reports it on any other background, a token its theme does not pin, and every lab theme."""
    def result(fg: str, bg: str) -> dict[str, Any]:
        return {"violations": [{"id": "color-contrast", "nodes": [{"target": "p", "scene": False, "fg": fg, "bg": bg}]}]}

    for fg, bg, theme in ((FAINT, "panel", "dark"), (FAINT, "ground", "tokyo-night"), (FILL, "accent", "ledger")):
        assert sort_out(result(fg, bg), theme) == ([], set()), (fg, bg, theme)
    for fg, bg, theme in ((FAINT, "ink-dim", "dark"), ("ink-dim", "#2e2a2d", "tokyo-night"), (FILL, "panel", "ledger"),
                          (LINK, "ground", "dark"), (FAINT, "panel", "lab-night")):
        assert len(sort_out(result(fg, bg), theme)[0]) == 1, (fg, bg, theme)


@pytest.mark.parametrize("theme", sorted(THEME_PENDING))
def test_each_pending_theme_token_is_under_4_5_to_1(theme):
    """Each THEME_PENDING entry is its theme's own value: --on-fill under 4.5:1 on --accent, any other token under 4.5:1 on
    one of --ground, --panel and --panel-2. A theme whose token is lifted must leave the set."""
    (kit,) = STATIC.glob("vendor/arsenal@*/tokens/tokens.css")
    css = kit.read_text("utf-8") + (STATIC / "themes-noetrix.css").read_text("utf-8")
    block = _block(css, theme)
    worst = {token: (_contrast(block[token], block["accent"]) if token == FILL
                     else min(_contrast(block[token], block[s]) for s in SURFACES))
             for token in THEME_PENDING[theme]}
    assert all(ratio < 4.5 for ratio in worst.values()), worst
