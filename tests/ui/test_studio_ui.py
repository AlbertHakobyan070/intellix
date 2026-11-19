"""S4's studio views in a real browser: the floor and agent cards (`studio/ui/cards.js`), the List (`studio/ui/list.js`)
and the Roster (`studio/ui/roster.js`) on the real Home, and replay (`studio/ui/replay.js`) on the real Run page
(docs/contracts/M7.md section 30.3's 6.5, section 30.4's scene API, section 30.5's S4 acceptance and section 30.11; docs/
CONSOLE_DESIGN.md sections 2, 3.2, 3.4, 4.7, 5.1, 6, 7, 8 and 11; AGENT_STUDIO.md sections 4, 8, 10 and 12).

The Roster's tests serve `ROSTER_SCENE`, the harness's fake scene with setRoster recording its tiles as given; its tier is
`window.__sceneTier`. They start on #/runs (no scene) and then go to the Roster, so the route set after the page loaded is
the one the scene's first import meets. The one-context Roster test and the five-instant replay test run S3's real scene
at the chosen quality "high" (no auto step-down), as the accessibility test does; the 2D-fallback Roster test runs it with
every WebGL context refused. A timeline is M7-8's t2_ab_test
checkpoints as section 9.3 serves one: the first keyframe holds the whole room, each later one what changed.

The harness is tests/ui/test_home.py's (`make_lab`, `Api`, the fixtures): the console over fakes with the real static files
and the real CSP, the studio and Home reads scripted through `page.route` from M7-8's scenario checkpoints (each fixture
validated by its model), S1's `views/home.js`, `runs.js` and `run.js` as they are, and S3's scene the fake that records its
calls, but in the accessibility test, which reloads the page onto the real `studio/scene/scene.js`. A studio stream is held
until a test fulfils it with its frames; on iOS (the stub SDK's platform) the studio polls every 2 s, which the List test
drives with Playwright's clock.

Single-run scope (`#/run/:id`'s studio tab) is where `Activity.run_tag` is the run's title (projector.py:1006) while the
dag_board rows keep the letter (:958): `single_run` builds that snapshot from a checkpoint, and the agent card is mounted
on the page's own studio session there, since S1's Run tab shows the replay and no card.

axe-core is not in the repository nor in the environment (no download is allowed), so `AXE` checks by hand the axe rules a
page script can decide: image-alt, button-name, link-name, label, duplicate-id, aria-valid-attr, aria-valid-attr-value (for
the attributes the console uses), aria-roles, aria-required-children and -parent (tablist, tab, list items), aria-hidden-focus,
nested-interactive, list, listitem, definition-list, scrollable-region-focusable, html-has-lang, document-title and
color-contrast (WCAG's ratio over the element's own opaque backgrounds; text over a gradient or an image is axe's
"incomplete" and is skipped)."""
from __future__ import annotations

import json
import re
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest

pytest.importorskip("playwright")

from ds_agents.studio.models import StudioSnapshot, StudioTimeline  # noqa: E402
from tests.ui import test_home as harness  # noqa: E402
from tests.ui.test_studio_scene import COUNT  # noqa: E402

pytestmark = pytest.mark.ui

Api, home, snapshot, presence, delta = harness.Api, harness.home, harness.snapshot, harness.presence, harness.delta
RUN, GATE, EPOCH, WIDE, PHONE = harness.RUN, harness.GATE, harness.EPOCH, harness.WIDE, harness.PHONE
STUDIO, STUDIO_STREAM, EVIL, UNTITLED = harness.STUDIO, harness.STUDIO_STREAM, harness.EVIL, harness.UNTITLED
OTHER = "run_01JBBBBBBBBBBBBBBBBBBBBBBB"
SCENARIOS = ("l3_gate_outbox", "noetrix_degraded", "quota_pause_resume", "retry_then_fail", "t0_question", "t1_step",
             "t2_ab_test", "two_concurrent_runs")
# CONSOLE_DESIGN.md section 2: each level's home agents and stations (the ledger is the spine, on no level)
FLOORS = {"lobby": (("intake",), ("door", "owner")), "drafting": (("planner",), ("dag_board",)),
          "stacks": (("researcher",), ("vault", "window")), "bench": (("data_engineer", "analyst"), ("kernels",)),
          "press": (("reporter",), ("outbox",)), "review": (("critic",), ("clock",))}


@pytest.fixture
def lab(chromium, console, local_init_data):
    yield from harness.make_lab(chromium, console, local_init_data)


# --- fixtures and what each view must show --------------------------------------------------------------------------------


def name(agent: str) -> str:
    return agent[0].upper() + agent[1:].replace("_", " ")


def served(snap: dict[str, Any]) -> dict[str, Any]:
    return StudioSnapshot.model_validate(snap).model_dump(mode="json")


def with_agent(snap: dict[str, Any], agent: str, **changes: Any) -> dict[str, Any]:
    """`snap` with `agent`'s presence changed, validated as the api serves it."""
    return served({**snap, "agents": [presence(snap, agent, **changes) if one["agent"] == agent else one
                                      for one in snap["agents"]]})


def with_first(snap: dict[str, Any], agent: str, **changes: Any) -> dict[str, Any]:
    """`snap` with `agent`'s first activity (the one its state comes from) changed."""
    acts = presence(snap, agent)["activities"]
    return with_agent(snap, agent, activities=[{**acts[0], **changes}, *acts[1:]])


def single_run(snap: dict[str, Any]) -> dict[str, Any]:
    """`snap` as single-run scope serves it (projector.py:1006): the scope's run_id set, every Activity.run_tag and
    ArtifactChip.run_tag the run's title; RunChip.tag and the board rows keep the letter (:958, :1036)."""
    title = {run["run_id"]: run["title"] for run in snap["runs"]}
    agents = [{**p, "activities": [{**a, "run_tag": title[a["run_id"]]} for a in p["activities"]],
               "desk": [{**chip, "run_tag": title[RUN]} for chip in p["desk"]]} for p in snap["agents"]]
    return served({**snap, "scope": {"run_id": RUN, "project": None}, "agents": agents})


def doing(p: dict[str, Any]) -> tuple[str, str]:
    """The run tag and the note, else the title (None under local_only), of the activity the state comes from."""
    act = p["activities"][0] if p["activities"] else None
    return (act["run_tag"], act["note"] if act["note"] is not None else act["title"]) if act else ("", "")


def list_rows(snap: dict[str, Any]) -> tuple[list[list[str]], list[list[str]]]:
    agents = [[name(p["agent"]), p["state"], *doing(p)] for p in snap["agents"]]
    stations = [[s["station"], s["state"], s["label"]] for s in snap["stations"]]
    return agents, stations


def floor_rows(snap: dict[str, Any], level: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    agents, stations = FLOORS[level]
    by_station = {s["station"]: s for s in snap["stations"]}
    return ([dict(zip(("name", "state", "tag", "doing"), (name(a), presence(snap, a)["state"], *doing(presence(snap, a))),
                      strict=True)) for a in agents],
            [{"name": s, "state": by_station[s]["state"], "label": by_station[s]["label"]} for s in stations])


def sse(*frames: dict[str, Any]) -> str:
    return "".join(f"id: {d['cursor']}\nevent: {d['kind']}\ndata: {json.dumps(d, separators=(',', ':'))}\n\n" for d in frames)


def push(view, *frames: dict[str, Any]) -> None:
    """Fulfil the held studio stream with `frames`; it then reconnects and is held again."""
    view.api.take(view, STUDIO_STREAM).fulfill(status=200, headers={"Content-Type": "text/event-stream; charset=utf-8"},
                                                body=sse(*frames))


ROWS = "(sel) => [...document.querySelectorAll(sel)].map((tr) => [...tr.cells].map((c) => c.textContent))"
FIELDS = """(sel) => [...document.querySelectorAll(sel)].map((row) =>
  Object.fromEntries([...row.querySelectorAll('[data-f]')].map((e) => [e.dataset.f, e.textContent])))"""
HREFS = "(sel) => [...document.querySelectorAll(sel)].map((a) => [a.dataset.kind ?? a.textContent, a.getAttribute('href')])"
PEGS = """(sel) => [...document.querySelectorAll(sel + ' [data-step]')].map((p) =>
  [p.dataset.step, p.dataset.state, p.hasAttribute('data-current')])"""
# CONSOLE_DESIGN.md section 8: every link and button of S4's panels is a touch target of at least 44 px
SMALL_TARGETS = """() => [...document.querySelectorAll('.stop-card a, .stop-card button, .lab-mode a, .lab-mode button')]
  .filter((e) => { const r = e.getBoundingClientRect(); return r.width < 44 || r.height < 44; }).map((e) => e.textContent)"""
# CONSOLE_DESIGN.md section 3.2: a status badge's label is --ink; its colour is only on the icon and the edge
BADGE_INK = """() => {
  const probe = document.createElement('i');
  probe.style.setProperty('color', 'var(--ink)');
  document.body.append(probe);
  const ink = getComputedStyle(probe).color;
  probe.remove();
  return [...document.querySelectorAll('.stop-card .status-badge, .lab-mode .status-badge')]
    .filter((b) => getComputedStyle(b).color !== ink).map((b) => b.textContent);
}"""
# AGENT_STUDIO.md:136-138 and CONSOLE_DESIGN.md sections 3.2 and 3.4: a status colour on waiting_owner (warning), blocked
# (critical) and done (good) only, every other state in ink (the kit's "idle"); the state's icon where section 3.4 has one
ICONED = ("waiting_owner", "blocked", "paused", "thinking", "queued", "done")
TONES = {"waiting_owner": "warning", "blocked": "critical", "done": "good"}
BADGES = "(sel) => [...document.querySelectorAll(sel)].map((b) => [b.textContent, b.dataset.s, b.querySelector('svg') !== null])"


def badges(states: list[str]) -> list[list[Any]]:
    return [[state, TONES.get(state, "idle"), state in ICONED] for state in states]


# CONSOLE_DESIGN.md section 3.2 ("Status colours only on badges, always with an icon and a label"): a station's busy and
# idle are ink, its attention, degraded and down a status colour with an icon
STATION_TONES = {"attention": "warning", "degraded": "serious", "down": "critical"}


def station_badges(states: list[str]) -> list[list[Any]]:
    return [[state, STATION_TONES.get(state, "idle"), state in STATION_TONES] for state in states]


def with_station(snap: dict[str, Any], station: str, state: str) -> dict[str, Any]:
    return served({**snap, "stations": [{**s, "state": state} if s["station"] == station else s for s in snap["stations"]]})


def card_ready(view, kind: str) -> None:
    view.until(lambda: view.page.locator(f".stop-card [data-card={kind}]").count() == 1, f"the {kind} card")


# --- the List ------------------------------------------------------------------------------------------------------------


def test_the_list_equals_the_snapshot_on_every_checkpoint(lab, telegram_stub, telegram_init_data):
    """AGENT_STUDIO.md section 12 and CONSOLE_DESIGN.md section 8: ?view=list is one row per agent (its name, state, the run
    tag and the note or title of the activity its state comes from) and one per station (its id, state and label), equal to
    the snapshot at each of M7-8's checkpoints, then after a delta; DOM text only (no canvas, no svg, no image). On iOS the
    studio polls (stream.js), so each checkpoint reaches the session as a poll's snapshot."""
    golden = sorted(p.name.removeprefix("studio_scenario_").removesuffix(".v1.json")
                    for p in harness.GOLDEN.glob("studio_scenario_*.v1.json"))
    assert golden == sorted(SCENARIOS)                                         # every scenario of M7-8's goldens
    first = snapshot(SCENARIOS[0], 0)
    view = lab(Api(first, home()), "/?view=list", sdk=telegram_stub(telegram_init_data), clock=True, size=WIDE,
               init=("window.Telegram.WebApp.platform = 'ios';",))
    view.ready()
    page = view.page
    page.clock.pause_at(view.get("Date.now()") / 1000 + 1)

    def shown() -> tuple[list[list[str]], list[list[str]]]:
        return (page.evaluate(ROWS, ".lab-mode [data-list=agents] tbody tr"),
                page.evaluate(ROWS, ".lab-mode [data-list=stations] tbody tr"))

    view.until(lambda: shown() == list_rows(first), "the List of the first checkpoint")
    n = 100
    for scenario in SCENARIOS:
        for i in range(len(harness._checkpoints(scenario))):
            snap = snapshot(scenario, i)
            n += 1
            view.api.polls.append({"cursor": f"{EPOCH}.{n}", "snapshot": snap, "deltas": []})
            page.clock.run_for(2000)
            view.until(lambda snap=snap: not view.api.polls and shown() == list_rows(snap), f"the List of {scenario}[{i}]")
    last = busy_analyst()                                     # no checkpoint has a note: the note, not the title, shows
    n += 1
    view.api.polls.append({"cursor": f"{EPOCH}.{n}", "snapshot": last, "deltas": []})
    page.clock.run_for(2000)
    view.until(lambda: not view.api.polls and shown() == list_rows(last), "the List of a noted activity")
    assert shown()[0][4][3] == "fold 3 of 5"
    moved = presence(last, "critic", state="blocked")
    view.api.polls.append({"cursor": f"{EPOCH}.{n + 2}", "snapshot": None,
                           "deltas": [delta(n + 1, "2026-11-18T09:00:13Z", presence=moved)]})
    page.clock.run_for(2000)
    view.until(lambda: shown()[0][6] == ["Critic", "blocked", *doing(moved)], "the List after a presence delta")
    states = [row[1] for row in shown()[0]]
    assert "blocked" in states and "working" in states
    assert page.evaluate(BADGES, ".lab-mode [data-list=agents] .status-badge") == badges(states)
    assert view.get("document.querySelectorAll('.lab-mode canvas, .lab-mode img').length") == 0
    assert view.get("[...document.querySelectorAll('.lab-mode svg')].every((s) => s.closest('.status-badge'))")
    links = page.evaluate(HREFS, ".lab-mode [data-list=agents] a")
    assert links == [[name(p["agent"]), f"#/studio/agent/{p['agent']}"] for p in last["agents"]]
    assert page.evaluate(SMALL_TARGETS) == [] and page.evaluate(BADGE_INK) == []
    assert page.evaluate(UNTITLED) == []
    view.clean()


# --- the floor card -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("scenario", "i", "level"), [("t2_ab_test", 1, "bench"), ("l3_gate_outbox", 0, "lobby")])
def test_the_floor_card_shows_its_levels_agents_and_stations_and_follows_the_session(lab, scenario, i, level):
    """CONSOLE_DESIGN.md section 5.1's floor stop: the level's agents (section 2's home desks) with their state icon and
    label, run tag and note or title, then its stations' labels and states; each agent links to its stop. A delta repaints
    it. Every number names its served field (section 6)."""
    snap = snapshot(scenario, i)
    view = lab(Api(snap, home()), f"/studio/floor/{level}", size=WIDE)
    view.ready()
    card_ready(view, "floor")
    page = view.page
    agents, stations = floor_rows(snap, level)
    assert page.evaluate(FIELDS, ".stop-card [data-part=agents] > li") == agents
    assert page.evaluate(FIELDS, ".stop-card [data-part=stations] > li") == stations
    assert page.evaluate(HREFS, ".stop-card [data-part=agents] a") == [[name(a), f"#/studio/agent/{a}"] for a in FLOORS[level][0]]
    icons = page.evaluate("() => [...document.querySelectorAll('.stop-card [data-part=agents] [data-f=state]')]"
                          ".map((b) => b.querySelector('svg')?.parentElement === b)")
    want = [presence(snap, a)["state"] in ("waiting_owner", "blocked", "paused", "thinking", "queued", "done")
            for a in FLOORS[level][0]]
    assert icons == want                                            # section 3.4's state icons, on the states that have one
    assert page.evaluate(BADGES, ".stop-card [data-part=agents] [data-f=state]") == badges([a["state"] for a in agents])
    assert page.evaluate(UNTITLED) == [] and page.evaluate(SMALL_TARGETS) == [] and page.evaluate(BADGE_INK) == []
    who = FLOORS[level][0][0]
    push(view, delta(30, "2026-11-18T09:00:50Z", presence=presence(snap, who, state="blocked")))
    view.until(lambda: page.evaluate(FIELDS, ".stop-card [data-part=agents] > li")[0]["state"] == "blocked", "the delta")
    view.clean()


STATION_STATES = ["idle", "busy", "attention", "degraded", "down"]


@pytest.mark.parametrize("where", ["floor", "list"])
def test_a_station_badge_is_ink_when_idle_or_busy_and_a_status_colour_with_an_icon_otherwise(lab, where):
    """CONSOLE_DESIGN.md section 3.2: on the floor card and in the List, a station's state badge is ink when busy or idle;
    attention, degraded and down carry their colour on the badge together with an icon, the label always shown."""
    snap = snapshot("t2_ab_test", 1)
    at = [s["station"] for s in snap["stations"]].index("kernels") + 1
    route, sel = (("/studio/floor/bench", ".stop-card [data-part=stations] [data-f=state]") if where == "floor"
                  else ("/?view=list", f".lab-mode [data-list=stations] tbody tr:nth-child({at}) .status-badge"))
    view = lab(Api(with_station(snap, "kernels", "idle"), home()), route, size=WIDE)
    view.ready()
    page = view.page

    def kernels() -> list[list[Any]]:
        return [b for b in page.evaluate(BADGES, sel) if b[0] in STATION_STATES]

    view.until(lambda: [b for b in kernels() if b[0] == "idle"] == station_badges(["idle"]), "the idle kernels")
    for n, state in enumerate(STATION_STATES[1:], start=40):
        later = with_station(snap, "kernels", state)
        push(view, delta(n, "2026-11-18T09:00:50Z", station=next(s for s in later["stations"] if s["station"] == "kernels")))
        view.until(lambda state=state: [b for b in kernels() if b[0] == state] == station_badges([state]), f"{state} kernels")
    assert page.evaluate(BADGE_INK) == []
    view.clean()


# --- the agent card -------------------------------------------------------------------------------------------------------


def busy_analyst() -> dict[str, Any]:
    """two_concurrent_runs' second checkpoint: the analyst working in run A (sandbox.exec) and thinking in B, a
    check_warned flag; with a model, a note, an ETA band and a second attempt on its first activity, and a desk chip."""
    snap = with_first(snapshot("two_concurrent_runs", 1), "analyst", model="claude-sonnet-5-5", note="fold 3 of 5", attempt=2,
                      eta_p50_s=360.0, eta_p80_s=540.0)
    return with_agent(snap, "analyst", desk=presence(snapshot("two_concurrent_runs", 2), "analyst")["desk"])


def test_the_agent_card_shows_state_activities_flags_desk_and_step_strips(lab):
    """CONSOLE_DESIGN.md sections 5.1 and 6's agent card: state and since; every activity with its title, run tag, desk,
    tool, model, note, attempt and ETA band, and the step strip of its run (the dag_board row whose tag is the RunChip.tag of
    its run_id, its step highlighted, done / all); the flags; the desk chips (to #/artifact/<alias> by routeHref); Open step
    and Show floor. Nothing approves (section 11): there is no Open gate without a gate."""
    snap = busy_analyst()
    view = lab(Api(snap, home()), "/studio/agent/analyst", size=WIDE)
    view.ready()
    card_ready(view, "agent")
    page = view.page
    assert page.evaluate(FIELDS, ".stop-card [data-part=head]") == [{"state": "working", "since": "since 09:00:06"}]
    assert page.evaluate(BADGES, ".stop-card [data-f=state]") == badges(["working", "working", "thinking"])
    acts = page.evaluate(FIELDS, ".stop-card [data-part=activities] > li")
    assert [{k: v for k, v in act.items() if k != "strip"} for act in acts] == [
        {"tag": "A", "title": "Describe the table", "state": "working", "desk": "analyst.stats", "tool": "sandbox.exec",
         "model": "claude-sonnet-5-5", "attempt": "try 2", "note": "fold 3 of 5", "eta": "~6–9 min", "board": "A",
         "step": "stats.describe", "done": "0/1"},
        {"tag": "B", "title": "Describe the table", "state": "thinking", "desk": "analyst.stats", "attempt": "try 1",
         "board": "B", "step": "stats.describe", "done": "0/1"}]
    assert page.evaluate(PEGS, ".stop-card [data-part=activities] > li:nth-child(1)") == [["stats.describe", "running", True]]
    assert page.evaluate(FIELDS, ".stop-card [data-part=flags] > li") == [{"flag": "check_warned · stats.sample_size"}]
    alias = presence(snap, "analyst")["desk"][0]["alias"]
    chip = f"#/artifact/{alias.replace(':', '%3A').replace('/', '%2F')}"
    assert page.evaluate(HREFS, ".stop-card [data-part=desk] a") == [["result · result.json", chip]]
    assert page.evaluate(HREFS, ".stop-card [data-part=actions] a") == [
        ["step", f"#/run/{RUN}/step/stats.describe"], ["floor", "#/studio/floor/bench"]]
    assert page.evaluate(UNTITLED) == [] and page.evaluate(SMALL_TARGETS) == [] and page.evaluate(BADGE_INK) == []
    push(view, delta(30, "2026-11-18T09:00:12Z", presence=presence(snap, "analyst", state="blocked")))
    view.until(lambda: page.evaluate(FIELDS, ".stop-card [data-part=head]")[0]["state"] == "blocked", "the delta")
    page.locator(".stop-card [data-part=desk] a").click()                     # the artifact view gets the alias unchanged
    view.until(lambda: view.get("document.querySelector('[data-view=artifact]')?.dataset.params ?? null") is not None,
               "the artifact view")
    assert json.loads(view.get("document.querySelector('[data-view=artifact]').dataset.params")) == {"ref": alias}
    assert unquote(view.hash.removeprefix("#/artifact/")) == alias
    view.clean()


def test_the_agent_card_of_an_agent_waiting_for_the_owner_opens_its_gate(lab):
    """t2_ab_test's plan gate: the planner in waiting_owner with a gate_id gets Open gate (#/run/:id/gate/:gid by
    routeHref), which deep-links and approves nothing; its activities have no step, so no strip and no Open step."""
    snap = snapshot("t2_ab_test", 0)
    view = lab(Api(snap, home()), "/studio/agent/planner", size=WIDE)
    view.ready()
    card_ready(view, "agent")
    page = view.page
    assert page.evaluate(FIELDS, ".stop-card [data-part=head]") == [{"state": "waiting_owner", "since": "since 09:00:08"}]
    assert page.evaluate(FIELDS, ".stop-card [data-part=activities] > li") == [
        {"tag": "A", "title": "Gate", "state": "waiting_owner", "attempt": "try 1"},
        {"tag": "A", "title": "Drafting the plan", "state": "done", "attempt": "try 1"}]
    assert page.locator(".stop-card [data-part=flags] li, .stop-card [data-part=desk] a").count() == 0
    assert page.evaluate(HREFS, ".stop-card [data-part=actions] a") == [
        ["gate", f"#/run/{RUN}/gate/{GATE}"], ["floor", "#/studio/floor/drafting"]]
    assert page.locator(".stop-card button").count() == 0                    # links only: the card decides nothing
    page.locator(".stop-card [data-kind=gate]").click()
    view.until(lambda: view.get("document.querySelector('[data-view=gate]')?.dataset.params ?? null") is not None, "the gate")
    assert json.loads(view.get("document.querySelector('[data-view=gate]').dataset.params")) == {"id": RUN, "gid": GATE}
    view.clean()


def test_the_step_strip_in_single_run_scope_joins_the_board_on_the_runs_tag(lab):
    """CONSOLE_DESIGN.md section 6: on #/run/:id's studio tab the session's scope is that run, where Activity.run_tag is the
    run's title (projector.py:1006) and the board rows keep the letter (:958). The card shows the title as the activity's
    tag and still finds its strip, through the RunChip.tag of the activity's run_id, with its step highlighted."""
    snap = single_run(snapshot("t2_ab_test", 2))
    api = Api(snap, home())
    api.details[RUN] = harness.detail()
    view = lab(api, f"/run/{RUN}?tab=studio", size=WIDE)
    page = view.page
    view.until(lambda: page.locator(".run-body").count() == 1, "the Run page")
    page.evaluate("""async (run) => {
      const { studioSession } = await import("/static/studio/ui/session.js");
      const { mountAgentCard } = await import("/static/studio/ui/cards.js");
      const session = studioSession();
      await session.open({ run_id: run, project: null });
      const box = document.createElement("div");
      box.className = "stop-card";
      document.querySelector(".run-body").append(box);
      window.__card = mountAgentCard(box, { agent: "critic", session, signal: new AbortController().signal });
    }""", RUN)
    assert (STUDIO, {"run": RUN}) in api.seen
    card_ready(view, "agent")
    acts = page.evaluate(FIELDS, ".stop-card [data-part=activities] > li")
    assert [(a["tag"], a["title"], a.get("board"), a.get("step"), a.get("done")) for a in acts] == [
        ("A/B test: checkout button", "Review the results", "A", "critic.results", "2/4")]
    assert page.evaluate(PEGS, ".stop-card [data-part=activities] > li") == [
        ["data.load", "done", False], ["stats.test", "done", False], ["critic.results", "running", True],
        ["report.write", "pending", False]]
    page.evaluate("() => window.__card()")
    view.clean()


# --- text, local_only and markup ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("note", [None, "fold 3 of 5"], ids=["local_only", "cloud_ok"])
def test_without_a_note_the_title_shows_as_under_local_only(lab, note):
    """Activity.note is None under local_only (studio/models.py:45; section 4): the floor card and the List show the title
    where the note would be (CONSOLE_DESIGN.md section 4.7); the agent card shows the title always, the note when set."""
    snap = with_first(snapshot("t2_ab_test", 1), "analyst", note=note)
    view = lab(Api(snap, home()), "/studio/floor/bench", size=WIDE)
    view.ready()
    card_ready(view, "floor")
    page = view.page
    want = note or "Two-sample test"
    assert page.evaluate(FIELDS, ".stop-card [data-part=agents] > li")[1]["doing"] == want
    view.go("/studio/agent/analyst")
    card_ready(view, "agent")
    first = page.evaluate(FIELDS, ".stop-card [data-part=activities] > li")[0]
    assert first["title"] == "Two-sample test" and first.get("note") == note
    view.go("/?view=list")
    view.until(lambda: page.locator(".lab-mode [data-list=agents]").count() == 1, "the List")
    assert page.evaluate(ROWS, ".lab-mode [data-list=agents] tbody tr")[4] == ["Analyst", "thinking", "A", want]
    view.clean()


def test_markup_in_a_note_a_title_or_a_label_creates_no_element(lab):
    """Section 1.4: the cards and the List write every served text through textContent."""
    snap = with_first(snapshot("t2_ab_test", 1), "analyst", note=EVIL, title=EVIL)
    snap = served({**snap, "stations": [{**s, "label": EVIL} if s["station"] == "kernels" else s for s in snap["stations"]]})
    view = lab(Api(snap, home()), "/studio/floor/bench", size=WIDE)
    view.ready()
    page = view.page
    card_ready(view, "floor")
    assert view.text(".stop-card").count(EVIL) == 2                           # the analyst's note and the kernels' label
    view.go("/studio/agent/analyst")
    card_ready(view, "agent")
    assert view.text(".stop-card").count(EVIL) == 2                           # its title and its note
    view.go("/?view=list")
    view.until(lambda: page.locator(".lab-mode [data-list=agents]").count() == 1, "the List")
    assert view.text(".lab-mode").count(EVIL) == 2
    assert view.get("document.querySelectorAll('#view img').length") == 0 and view.get("window.__pwned ?? null") is None
    view.clean()


# --- focus, the cleanups, the named strips and the phone's sheet ---------------------------------------------------------

ACTIVE = "() => { const a = document.activeElement; return [a.tagName, a.getAttribute('href'), a.isConnected]; }"
# [route, a link in the view, the view's panel] over busy_analyst(), whose analyst's note is "fold 3 of 5"
VIEWS = {"agent": ("/studio/agent/analyst", ".stop-card [data-part=actions] a[data-kind=step]", ".stop-card"),
         "floor": ("/studio/floor/bench", ".stop-card [data-part=agents] a >> nth=1", ".stop-card"),
         "list": ("/?view=list", ".lab-mode [data-list=agents] a >> nth=4", ".lab-mode")}


def renoted(snap: dict[str, Any]) -> dict[str, Any]:
    """A presence delta changing only the analyst's note."""
    return delta(30, "2026-11-18T09:00:12Z", presence=presence(with_first(snap, "analyst", note="fold 4 of 5"), "analyst"))


@pytest.mark.parametrize("kind", sorted(VIEWS))
def test_a_focused_link_keeps_its_focus_when_a_delta_repaints_the_view(lab, kind):
    """CONSOLE_DESIGN.md section 8 and AGENT_STUDIO.md section 10 (the keyboard; WCAG 2.4.3): a delta that changes what a
    card or the List shows repaints it, and the link that had the focus (Open step, an agent's name) still has it."""
    route, link, panel = VIEWS[kind]
    snap = busy_analyst()
    view = lab(Api(snap, home()), route, size=WIDE)
    view.ready()
    page = view.page
    view.until(lambda: page.locator(link).count() == 1, "the link")
    page.locator(link).focus()
    before = page.evaluate(ACTIVE)
    assert before[0] == "A" and before[1].startswith("#/")
    page.evaluate("""() => { window.__focus = 0; window.__node = document.activeElement;
      for (const type of ["focusin", "focusout"]) document.addEventListener(type, () => { window.__focus += 1; }, true); }""")
    push(view, renoted(snap))
    view.until(lambda: "fold 4 of 5" in view.text(panel), "the repaint")
    assert page.evaluate(ACTIVE) == before
    assert page.evaluate("() => [window.__focus, document.activeElement === window.__node]") == [0, True]   # in place
    view.clean()


def test_a_paused_agent_is_ink_on_the_floor_card(lab):
    """AGENT_STUDIO.md:136-138: paused carries its icon but no status colour."""
    snap = with_agent(busy_analyst(), "analyst", state="paused")
    view = lab(Api(snap, home()), "/studio/floor/bench", size=WIDE)
    view.ready()
    card_ready(view, "floor")
    assert view.page.evaluate(BADGES, ".stop-card [data-part=agents] [data-f=state]")[1] == ["paused", "idle", True]
    view.clean()


@pytest.mark.parametrize("kind", sorted(VIEWS))
def test_a_card_or_list_that_was_left_is_never_repainted(lab, kind):
    """Section 30.3's 6.5: each module's cleanup ends its repaints. Once the stop is left for the building, a delta reaches
    the session (and the scene) and the old card or List stays as it was."""
    route, _, panel = VIEWS[kind]
    snap = busy_analyst()
    view = lab(Api(snap, home()), route, size=WIDE)
    view.ready()
    page = view.page
    view.until(lambda: "fold 3 of 5" in view.text(panel), "the view")
    page.evaluate("(sel) => { window.__old = document.querySelector(sel); }", panel)
    view.go("/")
    view.until(lambda: page.evaluate("() => !window.__old.isConnected") and page.locator(".lab").count() == 1, "the building")
    n = len(view.calls("applyDelta"))
    push(view, renoted(snap))
    view.until(lambda: len(view.calls("applyDelta")) > n, "the delta on the session")
    page.evaluate("() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))")
    old = page.evaluate("() => window.__old.textContent")
    assert "fold 3 of 5" in old and "fold 4 of 5" not in old
    view.clean()


STRIPS = """() => [...document.querySelectorAll('.lab-mode .strip')].filter((s) => s.checkVisibility()).map((s) => {
  const r = s.getBoundingClientRect();
  return [s.dataset.name, s.textContent, s.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2))];
})"""


@pytest.mark.parametrize("mode", ["list", "roster"])
def test_the_list_and_the_roster_name_each_degradation_on_strips_of_their_own(lab, console, mode):
    """CONSOLE_DESIGN.md section 4.8 ("snapshot.banners always render as named strips") and its stale stream: the List and
    the Roster cover Home's stage and its strips, so each names them on strips of its own, on top, as views/home.js does:
    the stale stream ("Live view paused, reconnecting · last update <snapshot.at>"), each snapshot.banners name and the
    scene's .degraded."""
    api = Api(snapshot("noetrix_degraded", 1), home())
    api.streams[STUDIO_STREAM] = deque([(503, "unavailable", "the studio stream is down")])
    view = at_roster(lab, console, api.snapshot, size=WIDE, mode=mode, api=api,
                     init=("window.__sceneDegraded = 'studio_webgl_unavailable';",))
    want = [["reconnecting", "Live view paused, reconnecting · last update 09:00:21", True],
            ["no_vault_evidence", "Degraded: no_vault_evidence", True],
            ["studio_webgl_unavailable", "Degraded: studio_webgl_unavailable", True]]
    view.until(lambda: view.page.evaluate(STRIPS) == want, "the named strips, on top")
    view.clean(STUDIO_STREAM)


@pytest.mark.parametrize("mode", ["list", "roster"])
def test_the_list_and_the_roster_name_the_polling_on_ios(lab, console, telegram_stub, telegram_init_data, mode):
    """CONSOLE_DESIGN.md section 4.8 ("polling past its first failure"): on iOS the studio polls, and each panel names it
    as views/home.js does."""
    view = at_roster(lab, console, snapshot("t2_ab_test", 1), size=WIDE, mode=mode, sdk=telegram_stub(telegram_init_data),
                     clock=True, init=("window.Telegram.WebApp.platform = 'ios';",))
    view.until(lambda: ["live_polling:ios", "Live updates: checked every 2 s on iOS", True] in view.page.evaluate(STRIPS),
               "the polling strip")
    view.clean()


# the List scrolled to its end: its last row's station, and whether the row is what shows at its centre
LAST_ROW = """() => {
  const box = document.querySelector('.lab-mode');
  box.scrollTop = box.scrollHeight;
  const rows = document.querySelectorAll('.lab-mode [data-list=stations] tbody tr');
  const row = rows[rows.length - 1];
  const r = row.getBoundingClientRect();
  return [row.cells[0].textContent, row.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2))];
}"""


@pytest.mark.parametrize("size", [PHONE, harness.SMALL], ids=["390x664", "360x640"])
def test_on_the_phone_the_lists_last_row_scrolls_clear_of_the_sheet(lab, size):
    """Below 980 px the sheet's peek covers the stage's foot: the List, scrolled to its end, shows its last row (the
    owner's counter) above the sheet, as the Roster does its last tiles."""
    snap = snapshot("t2_ab_test", 1)
    view = lab(Api(snap, home()), "/?view=list", size=size)
    view.ready()
    rows = ".lab-mode [data-list=stations] tbody tr"
    view.until(lambda: view.page.locator(rows).count() == len(snap["stations"]), "the List")
    assert view.page.evaluate(LAST_ROW) == [snap["stations"][-1]["station"], True]
    pad = "() => getComputedStyle(document.querySelector('.studio-list')).paddingBottom"
    assert view.page.evaluate(pad) != "0px"
    view.page.set_viewport_size({"width": WIDE[0], "height": WIDE[1]})
    view.until(lambda: view.page.evaluate(pad) == "0px", "the wide padding")
    view.clean()


# --- accessibility --------------------------------------------------------------------------------------------------------

AXE = r"""() => {
  const ARIA = ["aria-activedescendant", "aria-atomic", "aria-autocomplete", "aria-braillelabel", "aria-brailleroledescription",
    "aria-busy", "aria-checked", "aria-colcount", "aria-colindex", "aria-colindextext", "aria-colspan", "aria-controls",
    "aria-current", "aria-describedby", "aria-description", "aria-details", "aria-disabled", "aria-dropeffect",
    "aria-errormessage", "aria-expanded", "aria-flowto", "aria-grabbed", "aria-haspopup", "aria-hidden", "aria-invalid",
    "aria-keyshortcuts", "aria-label", "aria-labelledby", "aria-level", "aria-live", "aria-modal", "aria-multiline",
    "aria-multiselectable", "aria-orientation", "aria-owns", "aria-placeholder", "aria-posinset", "aria-pressed",
    "aria-readonly", "aria-relevant", "aria-required", "aria-roledescription", "aria-rowcount", "aria-rowindex",
    "aria-rowindextext", "aria-rowspan", "aria-selected", "aria-setsize", "aria-sort", "aria-valuemax", "aria-valuemin",
    "aria-valuenow", "aria-valuetext"];
  const VALUES = { "aria-hidden": ["true", "false"], "aria-selected": ["true", "false"],
    "aria-pressed": ["true", "false", "mixed"], "aria-expanded": ["true", "false"], "aria-live": ["off", "polite", "assertive"],
    "aria-current": ["page", "step", "location", "date", "time", "true", "false"] };
  const ROLES = ("alert alertdialog application article banner blockquote button caption cell checkbox code columnheader " +
    "combobox complementary contentinfo definition deletion dialog directory document emphasis feed figure form generic grid " +
    "gridcell group heading img insertion link list listbox listitem log main marquee math menu menubar menuitem " +
    "menuitemcheckbox menuitemradio meter navigation none note option paragraph presentation progressbar radio radiogroup " +
    "region row rowgroup rowheader scrollbar search searchbox separator slider spinbutton status strong subscript " +
    "superscript switch tab table tablist tabpanel term textbox time timer toolbar tooltip tree treegrid treeitem").split(" ");
  const FOCUSABLE = "a[href], button, input, select, textarea, [tabindex], [contenteditable]";
  const focusable = (e) => e.matches(FOCUSABLE) && !e.disabled && e.getAttribute("tabindex") !== "-1" && !e.closest("[inert]")
    && !(e.tagName === "INPUT" && e.type === "hidden");
  const shown = (e) => e.checkVisibility({ visibilityProperty: true });
  const text = (e) => [...e.childNodes].map((n) => n.nodeType === 3 ? n.data : n.nodeType !== 1
    || n.getAttribute("aria-hidden") === "true" ? "" : n.tagName === "IMG" ? n.alt || "" : text(n)).join("");
  const named = (e) => {
    const by = e.getAttribute("aria-labelledby");
    const got = by ? by.split(/\s+/).map((id) => document.getElementById(id)?.textContent ?? "").join(" ")
      : e.getAttribute("aria-label") || text(e) || e.getAttribute("title") || "";
    return got.trim() !== "";
  };
  const out = [];
  const bad = (rule, e) => out.push(`${rule}: ${e.tagName.toLowerCase()}${e.className && typeof e.className === "string"
    ? "." + e.className.trim().split(/\s+/).join(".") : ""} "${(e.textContent || "").trim().slice(0, 40)}"`);
  if (!document.documentElement.lang) out.push("html-has-lang");
  if (!document.title.trim()) out.push("document-title");
  const all = [...document.body.querySelectorAll("*")];
  const ids = all.filter((e) => e.id).map((e) => e.id);
  for (const id of new Set(ids.filter((id, i) => ids.indexOf(id) !== i))) out.push(`duplicate-id: ${id}`);
  for (const e of all.filter(shown)) {
    const tag = e.tagName.toLowerCase();
    const role = e.getAttribute("role");
    if (tag === "img" && !e.hasAttribute("alt") && role !== "presentation" && role !== "none") bad("image-alt", e);
    if (tag === "svg" && role === "img" && !named(e)) bad("svg-img-alt", e);
    if ((tag === "button" || role === "button") && !named(e)) bad("button-name", e);
    if (tag === "a" && e.hasAttribute("href") && !named(e)) bad("link-name", e);
    if (["input", "select", "textarea"].includes(tag) && e.type !== "hidden" && !(e.labels?.length || named(e))) bad("label", e);
    for (const attr of e.getAttributeNames().filter((a) => a.startsWith("aria-"))) {
      if (!ARIA.includes(attr)) bad(`aria-valid-attr ${attr}`, e);
      else if (VALUES[attr] && !VALUES[attr].includes(e.getAttribute(attr))) bad(`aria-valid-attr-value ${attr}`, e);
    }
    if (role !== null && !role.trim().split(/\s+/).every((r) => ROLES.includes(r))) bad(`aria-roles ${role}`, e);
    if ((tag === "button" || (tag === "a" && e.hasAttribute("href"))) && [...e.querySelectorAll(FOCUSABLE)].some(focusable)) {
      bad("nested-interactive", e);
    }
    if ((tag === "ul" || tag === "ol") && [...e.children].some((c) => !["LI", "SCRIPT", "TEMPLATE"].includes(c.tagName))) {
      bad("list", e);
    }
    if (tag === "li" && !e.parentElement.matches("ul, ol, menu, [role=list]")) bad("listitem", e);
    if (tag === "dl" && [...e.children].some((c) => !["DT", "DD", "DIV", "SCRIPT", "TEMPLATE"].includes(c.tagName))) {
      bad("definition-list", e);
    }
    if (role === "tablist" && [...e.children].some((c) => c.getAttribute("role") !== "tab")) bad("aria-required-children", e);
    if (role === "tab" && !e.parentElement.closest("[role=tablist]")) bad("aria-required-parent", e);
    const cs = getComputedStyle(e);
    const scrolls = /auto|scroll/.test(cs.overflowY) && e.scrollHeight > e.clientHeight
      || /auto|scroll/.test(cs.overflowX) && e.scrollWidth > e.clientWidth;
    if (scrolls && !focusable(e) && ![...e.querySelectorAll(FOCUSABLE)].some(focusable)) bad("scrollable-region-focusable", e);
  }
  for (const e of document.querySelectorAll("[aria-hidden=true]")) {
    for (const f of [e, ...e.querySelectorAll(FOCUSABLE)]) if (focusable(f) && shown(f)) bad("aria-hidden-focus", f);
  }
  // color-contrast: WCAG's ratio, the text's colour over its own backgrounds up to the first opaque one
  const rgba = (c) => {
    let m = /^rgba?\(([^)]*)\)$/.exec(c);
    if (m) { const p = m[1].split(/[\s,/]+/).filter(Boolean).map(Number); return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1]; }
    m = /^color\(srgb ([^)]*)\)$/.exec(c);
    if (m) {
      const p = m[1].split(/[\s/]+/).filter(Boolean).map(Number);
      return [p[0] * 255, p[1] * 255, p[2] * 255, p.length > 3 ? p[3] : 1];
    }
    return null;
  };
  const over = (top, under) => [0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3])).concat(1);
  const lum = (c) => {
    const [r, g, b] = c.slice(0, 3).map((v) => {
      const s = v / 255;
      return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const backdrop = (e) => {
    const layers = [];
    let opacity = 1;
    for (let n = e; n; n = n.parentElement) {
      const cs = getComputedStyle(n);
      opacity *= Number(cs.opacity);
      if (cs.backgroundImage !== "none") return null;                   // axe's "incomplete": not decided here
      const c = rgba(cs.backgroundColor);
      if (c === null) return null;
      if (c[3] > 0) layers.push(c);
      if (c[3] >= 1) break;
    }
    return [layers.reverse().reduce((under, top) => over(top, under), [255, 255, 255, 1]), opacity];
  };
  let checked = 0;
  for (const e of all.filter(shown)) {
    if (![...e.childNodes].some((n) => n.nodeType === 3 && n.data.trim())) continue;
    const box = e.getBoundingClientRect();
    if (box.width <= 1 || box.height <= 1 || e.closest(":disabled")) continue;
    const found = backdrop(e);
    const fg = rgba(getComputedStyle(e).color);
    if (!found || !fg) continue;
    checked += 1;
    const [bg, opacity] = found;
    const ink = over([fg[0], fg[1], fg[2], fg[3] * opacity], bg);
    const [hi, lo] = [lum(ink), lum(bg)].sort((a, b) => b - a);
    const ratio = (hi + 0.05) / (lo + 0.05);
    const cs = getComputedStyle(e);
    const large = parseFloat(cs.fontSize) >= 24 || (parseFloat(cs.fontSize) >= 18.66 && Number(cs.fontWeight) >= 700);
    if (ratio < (large ? 3 : 4.5)) bad(`color-contrast ${ratio.toFixed(2)}`, e);
  }
  return [out, checked];
}"""
# One fixture per rule family, appended to the page: AXE must name each, so a clean answer is not a vacuous one.
BROKEN = """() => {
  const box = document.createElement('div');
  const faint = document.createElement('p');
  faint.textContent = 'faint';
  faint.style.setProperty('color', '#777');
  faint.style.setProperty('background-color', '#888');
  const list = document.createElement('ul');
  list.append(document.createElement('div'));
  const hidden = document.createElement('div');
  hidden.setAttribute('aria-hidden', 'true');
  hidden.append(document.createElement('button'));
  hidden.firstChild.textContent = 'hidden';
  box.append(faint, document.createElement('button'), list, hidden);
  document.body.append(box);
}"""
# S1's gap, reported as a blocker: views/home.js appends the sheet's handle (a button) to its role=tablist (.tabbar), which
# axe's aria-required-children refuses (a tablist owns tabs only). Pinned exactly: the test fails when S1's fix lands, and
# this line goes with it.
S1_TABLIST = 'aria-required-children: div.tabbar "Waiting 0ActivityRuns⌃"'


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
def test_the_building_a_floor_an_agent_and_the_list_pass_the_axe_rules_checked_by_hand(lab, console, theme):
    """AGENT_STUDIO.md section 12's "axe is clean" on section 30.5's four: the building, a floor, an agent and the List,
    with S3's real scene (the page reloaded onto it) and S4's card and List, in both lab themes at the phone size.
    axe-core cannot be loaded offline: `AXE` checks its rules that a page script can decide (the module's docstring)."""
    snap = busy_analyst()
    view = lab(Api(snap, home()), "", size=PHONE, theme=theme)
    view.ready()
    page = view.page
    page.unroute(f"{console.local}/static/studio/scene/scene.js")
    page.reload()
    view.ready()
    view.until(lambda: view.get("document.querySelectorAll('[data-studio] button[aria-label]').length") >= 7,
               "the real scene's labels")
    assert view.get("window.__scene ?? null") is None
    found = {"building": page.evaluate(AXE)}
    view.go("/studio/floor/bench")
    card_ready(view, "floor")
    found["floor"] = page.evaluate(AXE)
    view.go("/studio/agent/analyst")
    card_ready(view, "agent")
    found["agent"] = page.evaluate(AXE)
    view.go("/?view=list")
    view.until(lambda: page.locator(".lab-mode [data-list=agents]").count() == 1, "the List")
    found["list"] = page.evaluate(AXE)
    assert {stop: out for stop, (out, _) in found.items()} == {stop: [S1_TABLIST] for stop in found}
    assert all(checked >= 20 for _, checked in found.values()), found       # the contrast rule saw the page's text
    page.evaluate(BROKEN)
    out, _ = page.evaluate(AXE)
    assert {line.split(":")[0].split(" ")[0] for line in out} == {
        "aria-required-children", "color-contrast", "button-name", "list", "aria-hidden-focus"}, out
    view.clean()


# --- the Roster ----------------------------------------------------------------------------------------------------------

AGENTS = ("intake", "planner", "researcher", "data_engineer", "analyst", "reporter", "critic")
SCENE_JS = "/static/studio/scene/scene.js"
# the harness's fake scene, its setRoster recording the tiles as given (the harness records an array as "object")
ROSTER_SCENE = harness.SCENE.replace(
    "  return scene;\n}", '  scene.setRoster = (tiles) => { log.calls.push(["setRoster", tiles]); };\n  return scene;\n}')
TILES = """() => [...document.querySelectorAll('.lab-mode .roster-tile')].map((t) => {
  const r = t.getBoundingClientRect();
  return [t.dataset.agent, Math.round(r.left), Math.round(r.top)];
})"""
# each agent tile's figure window in stage px: its box less the Roster's stage layer's (section 30.4's setRoster rect)
FIGURES = """() => {
  const base = document.querySelector('.lab-mode .roster-stage').getBoundingClientRect();
  return [...document.querySelectorAll('.lab-mode .roster-tile [data-figure]')].map((f) => {
    const r = f.getBoundingClientRect();
    return { agent: f.closest('.roster-tile').dataset.agent, rect: { x: Math.round(r.left - base.left),
      y: Math.round(r.top - base.top), width: Math.round(r.width), height: Math.round(r.height) } };
  });
}"""
GLYPHS = """() => [...document.querySelectorAll('.lab-mode .roster-tile [data-figure]')].map((f) => {
  const glyph = f.querySelector('[data-glyph]');
  return [glyph?.checkVisibility() ?? false, glyph?.querySelector('svg') != null,
          glyph?.querySelector('[data-dot]')?.style.getPropertyValue('background') ?? null];
})"""
SCENE_OF = "(await import('/static/studio/ui/session.js')).studioSession().scene"


def mins(seconds: float) -> int:
    return max(1, round(seconds / 60))


def tile_fields(p: dict[str, Any]) -> dict[str, str]:
    """A Roster tile (AGENT_STUDIO.md section 8): the name, the state chip, and the activity line, run tag and mini ETA
    band of activities[0], the activity the state comes from ("" where there is none)."""
    act = p["activities"][0] if p["activities"] else None
    eta = (f"~{mins(act['eta_p50_s'])}–{mins(act['eta_p80_s'])} min"
           if act and act["eta_p50_s"] is not None and act["eta_p80_s"] is not None else "")
    tag, now = doing(p)
    return {"name": name(p["agent"]), "state": p["state"], "doing": now, "tag": tag, "eta": eta}


def at_roster(lab, console, snap: dict[str, Any], *, size: tuple[int, int], tier: str = "high",
              scene: str | bool | None = ROSTER_SCENE, mode: str = "roster", init: tuple[str, ...] = (),
              api: Api | None = None, **more: Any):
    """Home at ?view=`mode` over `snap` (or `api`), reached from #/runs: scene.js answers `scene` from then on (None:
    S3's real module; False: a 404). The fake's tier is `tier`."""
    view = lab(api or Api(snap, home()), "/runs", size=size, init=(f"window.__sceneTier = {json.dumps(tier)};", *init), **more)
    view.until(lambda: view.page.locator(".runs-page").count() == 1, "the Runs screen")
    url = f"{console.local}{SCENE_JS}"
    if scene is None:
        view.page.unroute(url)
    else:
        view.page.route(url, lambda r: r.fulfill(status=200 if scene else 404, content_type=harness.JS, body=scene or ""))
    view.go(f"/?view={mode}")
    view.ready()
    return view


@pytest.mark.parametrize("size", [PHONE, harness.SMALL, WIDE], ids=["390x664", "360x640", "1280x800"])
def test_the_roster_is_eight_tiles_whose_figures_are_set_roster_rects_on_the_one_scene(lab, console, size):
    """AGENT_STUDIO.md section 8: two columns of eight tiles at every width: the seven agents in catalogue order, never
    sorted by state, then Services (each station's id, state and label). An agent's tile shows its name (a link to its
    stop), state chip, activity line, run tag and ETA band, each naming its served field. At the 3D tiers the page's one
    scene is attached under the tiles and draws each figure in its tile's window through scene.setRoster's rects in stage
    px, sent again in the frame the tiles scroll; the cleanup sends setRoster(null) and the session attaches the scene to
    the next view's stage. A presence delta repaints a tile, a station delta the Services tile. No horizontal scroll at
    360 px."""
    columns = 2
    snap = busy_analyst()
    view = at_roster(lab, console, snap, size=size)
    page = view.page
    view.until(lambda: page.locator(".lab-mode .roster-tile").count() == 8, "the Roster's eight tiles")
    tiles = page.evaluate(TILES)
    assert [agent for agent, _, _ in tiles] == [*AGENTS, "services"]
    assert len({x for _, x, _ in tiles}) == columns and len({y for _, _, y in tiles}) == 8 // columns
    assert [y for _, _, y in tiles] == sorted(y for _, _, y in tiles)             # row by row, in catalogue order
    agent_tiles = ".lab-mode .roster-tile:not([data-agent=services])"
    assert page.evaluate(FIELDS, agent_tiles) == [tile_fields(p) for p in snap["agents"]]
    assert page.evaluate(FIELDS, ".lab-mode .roster-tile[data-agent=services] li") == [
        {"name": s["station"], "state": s["state"], "label": s["label"]} for s in snap["stations"]]
    assert page.evaluate(HREFS, ".lab-mode .roster-tile a") == [[name(a), f"#/studio/agent/{a}"] for a in AGENTS]
    view.until(lambda: view.calls("attach")[-1:] == [[".roster-stage"]], "the one scene attached under the tiles")
    stage, layer = (page.locator(sel).bounding_box() for sel in (".lab-stage", ".lab-mode .roster-stage"))
    assert all(round(stage[k]) == round(layer[k]) for k in ("x", "y", "width", "height"))   # stage px are the stage's
    view.until(lambda: view.calls("setRoster")[-1:] == [[page.evaluate(FIGURES)]], "setRoster with the windows' rects")
    figures = page.evaluate(FIGURES)
    assert [one["agent"] for one in figures] == list(AGENTS)
    assert all(one["rect"]["width"] >= 44 and one["rect"]["height"] >= 44 for one in figures)
    grid = "document.querySelector('.lab-mode .roster-grid')"
    if size[0] < 980:                                                           # the phone's tiles scroll above the sheet
        assert view.get(f"{grid}.scrollHeight > {grid}.clientHeight")
        page.evaluate(f"() => new Promise((r) => {{ {grid}.scrollTop = 40; "
                      "requestAnimationFrame(() => requestAnimationFrame(r)); })")   # the scroll's own frame, no timer
        assert view.calls("setRoster")[-1:] == [[page.evaluate(FIGURES)]] != [[figures]]
    assert view.get("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    assert view.get(f"{grid}.scrollWidth <= {grid}.clientWidth")
    assert page.evaluate(UNTITLED) == [] and page.evaluate(SMALL_TARGETS) == [] and page.evaluate(BADGE_INK) == []
    assert page.evaluate(BADGES, f"{agent_tiles} [data-f=state]") == badges([p["state"] for p in snap["agents"]])
    assert page.evaluate(AXE)[0] == ([S1_TABLIST] if size[0] < 980 else [])
    push(view, delta(30, "2026-11-18T09:00:12Z", presence=presence(snap, "critic", state="blocked")))
    view.until(lambda: page.evaluate(FIELDS, ".lab-mode .roster-tile[data-agent=critic]")[0]["state"] == "blocked", "the delta")
    kernels = {**next(s for s in snap["stations"] if s["station"] == "kernels"), "state": "down", "label": "Kernels 0/4"}
    push(view, delta(31, "2026-11-18T09:00:13Z", station=kernels))
    services = ".lab-mode .roster-tile[data-agent=services] li"
    view.until(lambda: {"name": "kernels", "state": "down", "label": "Kernels 0/4"} in page.evaluate(FIELDS, services),
               "the station delta on Services")
    view.go("/")
    view.until(lambda: view.calls("setRoster")[-1:] == [[None]] and view.calls("attach")[-1:] == [[".lab-canvas"]],
               "the Roster's cleanup and the scene back on Home's stage")
    assert view.get("window.__scene.created") == 1 and view.calls("dispose") == []
    view.clean()


@pytest.mark.parametrize("tier", ["low", "2d", None], ids=["low", "2d", "no-scene"])
def test_at_the_low_and_2d_tiers_and_without_a_scene_each_tile_shows_a_2d_glyph(lab, console, tier):
    """AGENT_STUDIO.md section 8: at the low and 2d tiers, where S3 draws no figure in a tile, each window holds a 2D
    glyph: the agent's identity dot (--c1 to --c7) with section 3.4's state icon; setRoster still gets the rects (the scene
    hides its labels) and the scene's layer is hidden. A degraded scene, or none (scene.js answering 404), is named on the
    Roster as on Home's stage (section 30.3's 6.5), and the tiles work."""
    snap = snapshot("t2_ab_test", 0)
    init = ("window.__sceneDegraded = 'studio_webgl_unavailable';",) if tier == "2d" else ()
    view = at_roster(lab, console, snap, size=PHONE, tier=tier or "high", scene=ROSTER_SCENE if tier else False, init=init)
    page = view.page
    view.until(lambda: page.locator(".lab-mode .roster-tile").count() == 8, "the Roster's eight tiles")
    view.until(lambda: [shown for shown, _, _ in page.evaluate(GLYPHS)] == [True] * 7, "a glyph in every window")
    assert [(icon, dot) for _, icon, dot in page.evaluate(GLYPHS)] == [
        (p["state"] in ICONED, f"var(--c{i + 1})") for i, p in enumerate(snap["agents"])]
    assert page.evaluate(FIELDS, ".lab-mode .roster-tile:not([data-agent=services])") == [tile_fields(p) for p in snap["agents"]]
    strips = page.evaluate("() => [...document.querySelectorAll('.lab-mode .strip')].filter((s) => s.checkVisibility())"
                           ".map((s) => s.textContent)")
    if tier is None:
        assert strips == [harness.NO_SCENE] and view.calls("setRoster") == [] and view.calls("attach") == []
        view.clean(SCENE_JS)
        return
    assert strips == (["Degraded: studio_webgl_unavailable"] if tier == "2d" else [])
    view.until(lambda: view.calls("setRoster")[-1:] == [[page.evaluate(FIGURES)]], "setRoster with the windows' rects")
    assert view.get("getComputedStyle(document.querySelector('.lab-mode .roster-stage')).visibility") == "hidden"
    view.clean()


def test_without_webgl_s3s_scene_is_2d_and_the_roster_shows_its_glyphs_and_names_it(lab, console):
    """Section 30.5's "the 2D fallback without WebGL", on S3's real scene: with every WebGL context refused (COUNT's
    window.__refuseWebgl) the scene is at the 2d tier, degraded studio_webgl_unavailable, and the Roster shows each agent's
    2D glyph and names the degradation on its strip."""
    view = at_roster(lab, console, busy_analyst(), size=PHONE, scene=None, init=(COUNT, "window.__refuseWebgl = true;"))
    page = view.page
    view.until(lambda: page.locator(".lab-mode .roster-tile").count() == 8, "the Roster's eight tiles")
    ready = f"async () => {{ const s = {SCENE_OF}; return s ? [s.tier, s.degraded] : null; }}"
    view.until(lambda: page.evaluate(ready) == ["2d", "studio_webgl_unavailable"], "S3's scene at 2d")
    view.until(lambda: [shown for shown, _, _ in page.evaluate(GLYPHS)] == [True] * 7, "a glyph in every window")
    view.until(lambda: page.evaluate(STRIPS) == [["studio_webgl_unavailable", "Degraded: studio_webgl_unavailable", True]],
               "the named strip")
    assert view.get("window.__gl.contexts") == 0
    view.clean()


def scene_pixel(view, x: float, y: float) -> tuple[int, int, int]:
    from tests.ui.test_studio_scene import _pixel
    return _pixel(view, x, y)


def test_the_roster_draws_its_figures_in_the_pages_one_webgl_context(lab, console):
    """Section 30.5's S4 acceptance, "the Roster through setRoster in the same context", on S3's real scene at "high": the
    page's one canvas is moved under the tiles, each window shows its figure over the sky, the scene's own labels are
    hidden; through the building, the List, an agent stop and the Roster again the page keeps one canvas and one WebGL
    context (tests/ui/test_studio_scene.py's COUNT)."""
    console.appearance.update(studio_quality="high")
    view = at_roster(lab, console, busy_analyst(), size=WIDE, scene=None, init=(COUNT,))
    page = view.page
    drawn = f"async () => {{ const s = {SCENE_OF}; return s?.tier === 'high' && s.info().frames > 0 && s.info().drawCalls > 0; }}"
    view.until(lambda: page.evaluate(drawn), "the real scene drawing at high")
    view.until(lambda: view.get("document.querySelector('.lab-mode .roster-stage canvas') !== null"),
               "the canvas under the tiles")
    view.page.wait_for_timeout(300)                                             # its frames, in real time
    labels = "[...document.querySelectorAll('[data-studio] button[data-agent]')]"
    assert view.get(f"{labels}.some((b) => b.checkVisibility())") is False
    assert [shown for shown, _, _ in page.evaluate(GLYPHS)] == [False] * 7     # the windows show the canvas, not a glyph
    for one in page.evaluate(FIGURES):                                          # a figure drawn in each window
        box = page.locator(f".lab-mode .roster-tile[data-agent={one['agent']}] [data-figure]").bounding_box()
        middle = scene_pixel(view, box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        corner = scene_pixel(view, box["x"] + 2, box["y"] + 2)
        assert middle != corner, (one["agent"], middle, corner)
    for route, where in [("/", ".lab-canvas"), ("/?view=list", ".lab-canvas"), ("/studio/agent/analyst", ".lab-canvas"),
                         ("/?view=roster", ".roster-stage")]:
        view.go(route)
        view.until(lambda where=where: view.get(f"document.querySelector('{where} canvas') !== null"), f"the canvas in {where}")
    view.page.wait_for_timeout(300)
    assert view.get("window.__gl") == {"contexts": 1, "refused": 0}
    assert view.get("document.querySelectorAll('canvas').length") == 1
    assert page.evaluate(f"async () => ({SCENE_OF}).info().contexts") == 1
    view.clean()


# --- replay ---------------------------------------------------------------------------------------------------------------

TIMELINE = re.compile(r".*/api/runs/[^/?]+/studio/timeline(?:\?.*)?$")
WORDS = {"waiting_owner": "needs you", "handing_off": "handing off"}            # the scene's labels (scene.js's WORD)
START = "2026-11-18T09:00:03Z"
# The page's one scene once it has drawn: each agent's label as the scene names it ("Analyst, working") and its anchor (the
# label's transform and display).
AFTER = """
  await new Promise((r) => { const w = () => (s.info().frames > f ? r() : requestAnimationFrame(w)); requestAnimationFrame(w); });
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  return [...document.querySelectorAll('[data-studio] button[data-agent]')].map((b) => [b.dataset.agent,
    b.getAttribute('aria-label').split(':')[0].split(', for')[0], b.style.transform, b.style.display]);
}"""
# the replay's scrubber moved to `ms` (an input event, as a drag gives)
SCRUB = f"""async (ms) => {{
  const s = {SCENE_OF};
  const f = s.info().frames;
  const range = document.querySelector('[data-replay] input[type=range]');
  range.value = String(ms);
  range.dispatchEvent(new Event('input', {{ bubbles: true }}));""" + AFTER
# a fresh replay straight to `ms`: what the scene shows at that instant whatever came before
FRESH = f"""async ([timeline, ms]) => {{
  const s = {SCENE_OF};
  const f = s.info().frames;
  s.setTimeline(timeline);
  s.setTime(ms);""" + AFTER
TICKS = """() => {
  const track = document.querySelector('[data-replay] [data-ticks]').getBoundingClientRect();
  return [...document.querySelectorAll('[data-replay] [data-tick]')].map((t) => {
    const r = t.getBoundingClientRect();
    return [Number(t.dataset.tick), t.dataset.kind, (r.left + r.width / 2 - track.left) / track.width];
  });
}"""
PRESSED = "(sel) => [...document.querySelectorAll(sel)].map((b) => [b.textContent, b.getAttribute('aria-pressed')])"
SMALL_CONTROLS = """() => [...document.querySelectorAll('[data-replay] button, [data-replay] input')]
  .filter((e) => { const r = e.getBoundingClientRect(); return r.width < 44 || r.height < 44; }).map((e) => e.outerHTML)"""


def ms_after(at: str, start: str = START) -> int:
    return round((datetime.fromisoformat(at) - datetime.fromisoformat(start)).total_seconds() * 1000)


def clock_at(ms: int) -> str:
    return (datetime.fromisoformat(START) + timedelta(milliseconds=ms)).strftime("%H:%M:%S")


def t2_timeline() -> dict[str, Any]:
    """t2_ab_test's checkpoints as section 9.3's StudioTimeline asked from 09:00:03, 5 s before the run's first change: the
    first keyframe holds the whole room, each later one the agents and stations that changed and the transients active at
    its `at`; plus, at 09:00:50, the critic blocked (a failure) between the review and the delivery."""
    points = [snapshot("t2_ab_test", i) for i in range(len(harness._checkpoints("t2_ab_test")))]
    frames, before = [], {"agents": [], "stations": []}
    for i, p in enumerate(points):
        frames.append({"at": p["at"], "seq": 10 * (i + 1), "agents": [a for a in p["agents"] if a not in before["agents"]],
                       "stations": [s for s in p["stations"] if s not in before["stations"]], "transients": p["transients"]})
        before = p
    critic = presence(points[2], "critic")
    act = {**critic["activities"][0], "state": "blocked", "reason": "timeout", "since": "2026-11-18T09:00:50Z"}
    blocked = {**critic, "state": "blocked", "since": "2026-11-18T09:00:50Z", "activities": [act]}
    frames.insert(3, {"at": "2026-11-18T09:00:50Z", "seq": 35, "agents": [blocked], "stations": [], "transients": []})
    timeline = {"run_id": RUN, "start": START, "end": points[-1]["at"], "keyframes": frames}
    return StudioTimeline.model_validate(timeline).model_dump(mode="json")


def states_at(timeline: dict[str, Any], ms: int) -> dict[str, str]:
    """Each agent's state at `ms` after the start: its presence in the last keyframe at or before then that names it."""
    out = dict.fromkeys(AGENTS, "idle")
    for kf in timeline["keyframes"]:
        if ms_after(kf["at"], timeline["start"]) <= ms:
            out |= {p["agent"]: p["state"] for p in kf["agents"]}
    return out


def at_replay(lab, console, answers: list[Any], *, real: bool = False, size: tuple[int, int] = WIDE, **more: Any):
    """An ended run's studio tab, reached from #/runs; the timeline route answers `answers` in turn (the last one again
    after them): a StudioTimeline, or a refusal. `real`: S3's scene instead of the fake."""
    api = Api(snapshot(scope={"run_id": RUN, "project": None}))
    api.details[RUN] = harness.detail(run=harness.card(status="completed", status_label="completed"))
    view = lab(api, "/runs", size=size, **more)
    view.until(lambda: view.page.locator(".runs-page").count() == 1, "the Runs screen")
    if real:
        view.page.unroute(f"{console.local}{SCENE_JS}")
    plans, asked = deque(answers), []

    def answer(route) -> None:
        asked.append(route.request.url)
        plan = plans.popleft() if len(plans) > 1 else plans[0]
        if isinstance(plan, tuple):
            harness._refuse(route, plan)
        else:
            harness._json(route, plan)

    view.page.route(TIMELINE, answer)
    view.go(f"/run/{RUN}?tab=studio")
    return view, asked


def test_replay_at_five_instants_equals_the_timelines_keyframes_backward_scrubs_included(lab, console):
    """AGENT_STUDIO.md section 12 (live check 6) and section 30.4's determinism: the replay drives the page's one scene
    (S3's real one) with setTimeline and then setTime from its scrubber. At five instants, two of them reached by a backward
    scrub (the scene resets and re-ingests the keyframes at or before the instant), every agent's state on the scene is the
    timeline's (the last keyframe naming it at or before the instant), and every anchor equals a fresh replay's straight to
    that instant. The header reads "Replay · <time>" at each. At 360 px the page does not scroll sideways."""
    console.appearance.update(studio_quality="high")
    timeline = t2_timeline()
    view, asked = at_replay(lab, console, [timeline], real=True, size=harness.SMALL)
    page = view.page
    view.until(lambda: page.locator(".run-body [data-replay]").count() == 1, "the replay")
    ready = f"async () => {{ const s = {SCENE_OF}; return s ? [s.tier, s.degraded, s.info().frames > 0] : null; }}"
    view.until(lambda: page.evaluate(ready) == ["high", None, True], "S3's scene at high, replaying")
    instants = [43_500, 59_000, 36_500, 47_000, 2_000]                       # forward, back, forward, back before them all
    seen = {}
    for ms in instants:
        seen[ms] = page.evaluate(SCRUB, ms)
        assert view.text(".run-body [data-replay] [data-f=time]") == f"Replay · {clock_at(ms)}"
    for ms in instants:
        want = states_at(timeline, ms)
        assert [label for _, label, _, _ in seen[ms]] == [
            f"{name(a)}, {WORDS.get(want[a], want[a].replace('_', ' '))}" for a in AGENTS], ms
        assert page.evaluate(FRESH, [timeline, ms]) == seen[ms], ms
    assert len({json.dumps(seen[ms]) for ms in instants}) == len(instants)    # five different scenes: none is vacuous
    assert len(asked) == 1
    assert view.get("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    view.clean()


def test_the_replay_controls_scrub_play_pause_speeds_ticks_and_next_gate_and_failure(lab, console):
    """AGENT_STUDIO.md section 8's replay: GET /api/runs/{run}/studio/timeline (a refusal is its problem panel, with a
    retry); then setTimeline and setTime(0), and the header "Replay · <time>" where the live dot would be (it stays
    hidden). The scrubber's ticks are the keyframes, the gates (an agent entering waiting_owner on a gate) and the failures
    (an agent entering blocked) marked; "Next gate" and "Next failure" jump to the next one after the time shown and are
    disabled when there is none; play and pause at 1x, 10x, 60x and 600x, stopping at the end; the scrubber's own input
    sends setTime. Nothing else reaches the scene: the session leaves a replay's scene alone (section 30.11)."""
    timeline = t2_timeline()
    span = ms_after(timeline["end"])
    view, asked = at_replay(lab, console, [(503, "unavailable", "The studio is starting"), timeline], clock=True)
    page = view.page
    panel = page.locator(".run-body [data-panel=problem]")
    view.until(lambda: panel.count() == 1, "the refused timeline's problem panel")
    assert panel.get_attribute("data-code") == "unavailable" and view.calls("setTimeline") == []
    panel.get_by_role("button", name="Try again").click()
    view.until(lambda: page.locator(".run-body [data-replay]").count() == 1, "the replay")
    assert [unquote(u.split("?")[0].split("/api/", 1)[1]) for u in asked] == [f"runs/{RUN}/studio/timeline"] * 2
    view.until(lambda: view.calls("setTime") == [[0]], "setTime(0) after setTimeline")
    names = [call[0] for call in view.get("window.__scene.calls")]
    driving = ("setTimeline", "setTime", "setSnapshot", "applyDelta", "setStale")
    assert [n for n in names if n in driving] == ["setTimeline", "setTime"]
    head = ".run-body [data-replay] [data-f=time]"
    assert view.text(head) == "Replay · 09:00:03" and "StudioTimeline.start" in page.get_attribute(head, "title")
    assert page.locator("#live").is_hidden()
    marks = {ms_after("2026-11-18T09:00:08Z"): "gate", ms_after("2026-11-18T09:00:50Z"): "failure"}
    ticks = page.evaluate(TICKS)
    assert [(ms, kind) for ms, kind, _ in ticks] == [(ms_after(kf["at"]), marks.get(ms_after(kf["at"]), "change"))
                                                     for kf in timeline["keyframes"]]
    assert all(abs(where - ms / span) < 0.01 for ms, _, where in ticks)
    assert page.evaluate(PRESSED, "[data-replay] [data-speed]") == [["1×", "true"], ["10×", "false"], ["60×", "false"],
                                                                   ["600×", "false"]]
    assert page.evaluate(AXE)[0] == [] and page.evaluate(UNTITLED) == [] and page.evaluate(SMALL_CONTROLS) == []
    page.clock.pause_at(view.get("Date.now()") / 1000 + 1)

    def press(sel: str) -> None:                                              # a click that waits for no animation frame
        page.locator(f".run-body [data-replay] {sel}").evaluate("(b) => b.click()")

    gate, failure = (page.locator(f".run-body [data-replay] button[data-kind={k}]") for k in ("gate", "failure"))
    press("button[data-kind=gate]")
    assert view.calls("setTime")[-1] == [5000] and view.text(head) == "Replay · 09:00:08"
    assert gate.is_disabled() and not failure.is_disabled()                    # no gate after 09:00:08
    press("button[data-kind=failure]")
    assert view.calls("setTime")[-1] == [47_000] and view.text(head) == "Replay · 09:00:50"
    assert gate.is_disabled() and failure.is_disabled()
    press("[data-speed='10']")
    press("button[data-kind=play]")
    play = "[data-replay] button[data-kind=play]"                 # its label names the action, so no aria-pressed (APG)
    assert page.evaluate(PRESSED, play) == [["Pause", None]]
    page.clock.run_for(1000)
    played = view.calls("setTime")[-1][0]
    assert 56_800 <= played <= 57_000, played                                   # 10x: about ten seconds in one
    press("button[data-kind=play]")                                             # pause
    calls = len(view.calls("setTime"))
    page.clock.run_for(1000)
    assert len(view.calls("setTime")) == calls and view.calls("setTime")[-1] == [played]
    press("[data-speed='600']")
    assert page.evaluate(PRESSED, "[data-replay] [data-speed]")[3] == ["600×", "true"]
    press("button[data-kind=play]")
    page.clock.run_for(200)
    assert view.calls("setTime")[-1] == [span] and view.text(head) == "Replay · 09:01:02"     # it stops at the end
    assert page.evaluate(PRESSED, play) == [["Play", None]]
    page.evaluate("() => { const r = document.querySelector('[data-replay] input[type=range]'); r.value = '1000';"
                  " r.dispatchEvent(new Event('input', { bubbles: true })); }")
    assert view.calls("setTime")[-1] == [1000] and view.text(head) == "Replay · 09:00:04"
    assert not gate.is_disabled() and not failure.is_disabled()
    assert [n for n in (c[0] for c in view.get("window.__scene.calls")) if n in ("setSnapshot", "applyDelta", "setStale")] == []
    view.clean("/studio/timeline")


def timeline_of(**changes: Any) -> dict[str, Any]:
    """A StudioTimeline from START, empty unless `changes` say otherwise."""
    timeline = {"run_id": RUN, "start": START, "end": START, "keyframes": [], **changes}
    return StudioTimeline.model_validate(timeline).model_dump(mode="json")


def test_the_scrubber_reaches_the_end_next_gate_passes_a_question_and_leaving_ends_the_play(lab, console):
    """A served end is to the millisecond (api/studio.py), and the scrubber's last notch is that end: End sends
    setTime(end - start), the last keyframe's instant. Next gate steps through each gate in turn and passes over an owner
    question (an agent entering waiting_owner with no gate_id: a plain tick). A replay left while it plays sends the scene
    nothing more."""
    timeline = t2_timeline()
    planner = presence(snapshot("t2_ab_test", 0), "planner")                 # waiting_owner on the plan gate

    def waiting(agent: str, at: str, **act: Any) -> dict[str, Any]:
        return {**planner, "agent": agent, "since": at, "flags": [], "desk": [],
                "activities": [{**planner["activities"][0], "since": at, **act}]}

    question = {"at": "2026-11-18T09:00:20Z", "seq": 15, "stations": [], "transients": [],
                "agents": [waiting("intake", "2026-11-18T09:00:20Z", reason="question", gate_id=None)]}
    second = {"at": "2026-11-18T09:00:30Z", "seq": 18, "stations": [], "transients": [],
              "agents": [waiting("reporter", "2026-11-18T09:00:30Z", gate_id="gate_01JCCCCCCCCCCCCCCCCCCCCCCC")]}
    end = "2026-11-18T09:01:02.537Z"
    frames = [timeline["keyframes"][0], question, second, *timeline["keyframes"][1:-1], {**timeline["keyframes"][-1], "at": end}]
    view, _ = at_replay(lab, console, [timeline_of(end=end, keyframes=frames)])
    page = view.page
    view.until(lambda: view.calls("setTime") == [[0]], "setTime(0) after setTimeline")
    assert [(ms, kind) for ms, kind, _ in page.evaluate(TICKS)][:3] == [(5000, "gate"), (17_000, "change"), (27_000, "gate")]
    gate = page.locator(".run-body [data-replay] button[data-kind=gate]")
    for want in (5000, 27_000):
        gate.click()
        assert view.calls("setTime")[-1] == [want]
    assert gate.is_disabled()
    page.locator(".run-body [data-replay] input[type=range]").focus()
    page.keyboard.press("End")
    assert view.calls("setTime")[-1] == [ms_after(end)] == [59_537]
    assert view.text(".run-body [data-replay] [data-f=time]") == "Replay · 09:01:02"
    sent = len(view.calls("setTime"))
    page.locator(".run-body [data-replay] button[data-kind=play]").click()
    view.until(lambda: len(view.calls("setTime")) > sent + 2, "the play")
    view.go("/runs")
    view.until(lambda: page.locator(".runs-page").count() == 1, "the Runs screen")
    sent = len(view.calls("setTime"))
    page.wait_for_timeout(500)                                                  # some 30 frames, had the play gone on
    assert len(view.calls("setTime")) == sent
    view.clean()


@pytest.mark.parametrize("kind", ["empty", "one", "missing"])
def test_replay_of_an_empty_a_one_keyframe_and_a_missing_timeline(lab, console, kind):
    """An empty timeline is a scrubber of length 0 with no tick, both Next buttons disabled and a play that ends at once;
    one keyframe plays to its end; a missing run (404) is the not_found panel with its retry, and nothing reaches the
    scene."""
    first = t2_timeline()["keyframes"][0]
    answer = {"empty": timeline_of(), "one": timeline_of(end=first["at"], keyframes=[first]),
              "missing": (404, "not_found", "no such run")}[kind]
    view, _ = at_replay(lab, console, [answer])
    page = view.page
    if kind == "missing":
        panel = page.locator(".run-body [data-panel=problem]")
        view.until(lambda: panel.count() == 1, "the not_found panel")
        assert panel.get_attribute("data-code") == "not_found" and panel.get_by_role("button", name="Try again").count() == 1
        assert view.calls("setTimeline") == [] and view.calls("setTime") == []
        view.clean("/studio/timeline")
        return
    view.until(lambda: view.calls("setTime") == [[0]], "setTime(0) after setTimeline")
    span = ms_after(answer["end"])
    box = ".run-body [data-replay]"
    assert view.get(f"document.querySelector('{box} input[type=range]').max") == str(span)
    assert [(ms, mark) for ms, mark, _ in page.evaluate(TICKS)] == ([] if kind == "empty" else [(5000, "gate")])
    disabled = [page.locator(f"{box} button[data-kind={k}]").is_disabled() for k in ("gate", "failure")]
    assert disabled == [kind == "empty", True]
    sent = len(view.calls("setTime"))
    page.locator(f"{box} [data-speed='600']").click()
    page.locator(f"{box} button[data-kind=play]").click()
    view.until(lambda: len(view.calls("setTime")) > sent and view.text(f"{box} button[data-kind=play]") == "Play",
               "the play, to its end")
    assert view.calls("setTime")[-1] == [span]
    view.clean()


# --- S1's keys and polite region, and what S4's modules are -------------------------------------------------------------


@pytest.mark.parametrize("mode", ["roster", "list"])
def test_s1s_keys_and_live_region_still_work_with_the_roster_and_the_list_mounted(lab, console, telegram_stub,
                                                                                 telegram_init_data, mode):
    """Section 30.5: S1's keys (views/home.js) and its polite region's three announcements, at most one every 5 s, work
    with the Roster and the List mounted, which add no page-level handler and no live region of their own. On iOS the
    studio polls (stream.js), so the deltas come as a poll."""
    snap = snapshot("t2_ab_test", 1)
    view = at_roster(lab, console, snap, size=WIDE, mode=mode, sdk=telegram_stub(telegram_init_data), clock=True,
                     init=("window.Telegram.WebApp.platform = 'ios';",))
    page = view.page
    panel = ".lab-mode .roster-tile" if mode == "roster" else ".lab-mode [data-list=agents]"
    view.until(lambda: page.locator(panel).count() > 0, f"the {mode}")
    page.clock.pause_at(view.get("Date.now()") / 1000 + 1)
    page.evaluate(harness.SAID)
    at = "2026-11-18T09:00:45Z"
    view.api.polls.append({"cursor": f"{EPOCH}.23", "snapshot": None, "deltas": [
        delta(20, at, presence=presence(snap, "analyst", state="blocked")),
        delta(21, at, presence=presence(snap, "critic", state="waiting_owner")),
        delta(22, at, transient=harness.delivered(at))]})
    page.clock.run_for(2000)
    view.until(lambda: not view.api.polls and view.text(".announce") == "Analyst is blocked", "the first announcement")
    page.clock.run_for(12_000)
    said = view.get("window.__said")
    assert [text for _, text in said] == ["Analyst is blocked", "Critic is waiting for you", "Run A delivered"]
    assert [round(b[0] - a[0]) for a, b in zip(said, said[1:], strict=False)] == [5000, 5000]
    assert view.get("[...document.querySelectorAll('.lab [aria-live]')].map((e) => e.className)") == ["announce"]
    page.keyboard.press("ArrowRight")
    assert view.text(".agent-focus") == "Intake · idle"
    page.keyboard.press("Enter")
    view.at("#/studio/agent/intake")
    view.stopped_at("agent", "intake")                           # the router has mounted the view and its key handler
    page.keyboard.press("Escape")
    view.at(f"#/?view={mode}")
    view.until(lambda: page.locator(panel).count() > 0, f"the {mode} again")
    page.keyboard.press("4")
    view.at("#/studio/floor/bench")
    view.stopped_at("floor", "bench")
    page.keyboard.press("0")
    view.at("#/")
    view.clean()


UI = Path(__file__).resolve().parents[2] / "src" / "ds_agents" / "api" / "static" / "studio" / "ui"
OWN = {"cards.js": ["mountAgentCard", "mountFloorCard"], "list.js": ["mountList"], "replay.js": ["mountReplay"],
       "roster.js": ["mountRoster"]}


@pytest.mark.parametrize("rel", sorted(OWN))
def test_each_view_exports_its_function_alone_and_adds_no_page_level_handler_nor_a_context(rel):
    """Section 30.3's 6.5 and section 30.5: each module exports exactly its function; none adds a key handler or any
    handler on the document or the window (the keys are S1's), and none makes a canvas or a context (the Roster draws
    through scene.setRoster on the session's one scene)."""
    code = re.sub(r"(?m)//.*$", "", (UI / rel).read_text(encoding="utf-8"))
    assert sorted(re.findall(r"^export\s+(?:async\s+)?function\s+(\w+)", code, re.M)) == OWN[rel]
    assert len(re.findall(r"^\s*export\b", code, re.M)) == len(OWN[rel])
    assert not re.search(r"\b(?:document|window|globalThis|self)\s*\.\s*(?:addEventListener|on[a-z]+\s*=)", code)
    assert not re.search(r"\bkey(?:down|up|press)\b|getContext|webgl|OffscreenCanvas|[\"'`]canvas[\"'`]", code, re.I)
