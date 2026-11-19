"""Navigation over the whole chain: the floor and agent stops (tap, keys, hash), Runs and a Run with its studio tab, at 390 x 844
and 1280 x 800 (see conftest.py)."""
from __future__ import annotations

import time

import pytest

from ds_agents.studio.models import StudioTimeline
from tests.e2e.conftest import Stack, Tab, agrees, pending, quiet, wait_until
from tests.studio import scenarios as sc

pytestmark = [pytest.mark.ui, pytest.mark.pg, pytest.mark.e2e]

LEVELS = ("lobby", "drafting", "stacks", "bench", "press", "review")       # the keys 1 to 6, from the lobby up
AGENTS = ("intake", "planner", "researcher", "data_engineer", "analyst", "reporter", "critic")
HOMES = {"intake": "lobby", "planner": "drafting", "researcher": "stacks", "data_engineer": "bench", "analyst": "bench",
         "reporter": "press", "critic": "review"}


def hash_of(tab: Tab) -> str:
    return tab.page.evaluate("location.hash")


def goes_to(tab: Tab, want: str) -> None:
    wait_until(tab, lambda: hash_of(tab) == want, f"the hash {want} (it is {hash_of(tab)})")


def stage(tab: Tab) -> dict:
    return tab.page.evaluate(
        "() => { const l = document.querySelector('.lab'); return { stop: l?.dataset.stop, state: l?.dataset.state }; }")


def press(tab: Tab, key: str) -> None:
    tab.page.evaluate("document.activeElement && document.activeElement.blur()")      # the keys are Home's, not a link's
    tab.page.keyboard.press(key)


def test_the_floor_stops_by_tap_and_by_keys_and_the_way_back(stack: Stack, tab: Tab) -> None:
    stack.seed("two_concurrent_runs")
    tab.home(stack)
    assert stage(tab) == {"stop": "building", "state": "ready"}
    for number, level in enumerate(LEVELS, 1):                                # the keys 1 to 6
        press(tab, str(number))
        goes_to(tab, f"#/studio/floor/{level}")
        tab.wait("() => document.querySelector('.lab')?.dataset.stop === 'floor'")
        want = next(r for r in tab.session("s => s.scene.levels()") if r["level"] == level)
        assert tab.page.inner_text(".stop-head .here") == f"{want['present']} here", level
        assert tab.page.locator(f".rail-level[data-level={level}][aria-current=page]").count() == 1
    press(tab, "0")                                                           # the building
    goes_to(tab, "#/")
    tab.wait("() => document.querySelector('.lab')?.dataset.stop === 'building'")
    # a tap on a floor: the rail's tick on the phone, the LEVELS rail on the desktop
    target = ".floor-tick" if tab.size == "phone" else ".rail-level"
    tab.page.locator(f"{target}[data-level=bench]").tap() if tab.size == "phone" else \
        tab.page.locator(f"{target}[data-level=bench]").click()
    goes_to(tab, "#/studio/floor/bench")
    tab.shot("floor-bench")
    press(tab, "Escape")                                                      # back
    goes_to(tab, "#/")
    assert agrees(tab) == []
    quiet(tab)


def test_the_agent_stops_by_tap_by_arrows_and_enter_and_by_hash(stack: Stack, tab: Tab) -> None:
    stack.seed("two_concurrent_runs")
    tab.home(stack)
    # a tap on the agent's own button in the scene (onPick) opens its stop
    button = tab.page.locator("[data-agent=analyst]")
    box = button.bounding_box()
    assert box is not None and box["width"] >= 44 and box["height"] >= 44, box              # a target of at least 44 px
    if tab.size == "phone":
        button.tap()
    else:
        button.click()
    goes_to(tab, "#/studio/agent/analyst")
    tab.wait("() => document.querySelector('.lab')?.dataset.stop === 'agent'")
    state = tab.api("/api/studio")["agents"][4]
    assert state["agent"] == "analyst"
    assert tab.page.inner_text(".stop-head .status-badge") == state["state"]
    assert tab.page.locator(".stop-head b").text_content() == "Analyst"
    press(tab, "Escape")
    goes_to(tab, "#/")
    # arrows move the focused agent, Enter opens its stop
    press(tab, "ArrowRight")
    wait_until(tab, lambda: tab.page.locator(".agent-focus:visible").count() == 1
               and tab.page.inner_text(".agent-focus").startswith("Intake"), "the focus line naming Intake")
    press(tab, "ArrowRight")
    press(tab, "ArrowRight")
    assert tab.page.inner_text(".agent-focus").startswith("Researcher")
    press(tab, "ArrowLeft")
    assert tab.page.inner_text(".agent-focus").startswith("Planner")
    press(tab, "Enter")
    goes_to(tab, "#/studio/agent/planner")
    # the hash routes: every agent's stop and floor, and the not-found panels
    for agent in AGENTS:
        tab.page.evaluate("(a) => { location.hash = '#/studio/agent/' + a; }", agent)
        tab.wait("(a) => document.querySelector('.lab')?.dataset.stop === 'agent'"
                 " && document.querySelector('.stop-head b')?.textContent !== ''", agent)
        assert tab.page.locator(f".rail-level[data-level={HOMES[agent]}]").count() == 1
    for bad in ("#/studio/floor/attic", "#/studio/agent/nobody", "#/studio/agent/constructor", "#/nowhere"):
        tab.page.evaluate("(h) => { location.hash = h; }", bad)
        tab.wait("() => !!document.querySelector('#view .problem, #view [data-kind=trap], #view .callout')")
        assert tab.page.locator(".lab").count() == 0, bad
    tab.page.evaluate("location.hash = '#/'")
    tab.wait("() => document.querySelector('.lab')?.dataset.state === 'ready'")
    assert agrees(tab) == []
    quiet(tab)


def test_runs_lists_the_seeded_runs_and_a_run_opens(stack: Stack, tab: Tab) -> None:
    stack.seed("two_concurrent_runs")
    tab.page.goto(stack.link("/runs"))
    tab.wait("() => document.querySelectorAll('.runs-page .run-row').length > 0")
    served = tab.api("/api/runs")["runs"]
    assert {r["run_id"] for r in served} == {sc.RUN_A, sc.RUN_B}
    rows = tab.page.evaluate("() => [...document.querySelectorAll('.runs-page .run-row')].map((a) => ({"
                             " href: a.getAttribute('href'),"
                             " title: a.querySelector('.run-t').textContent, status: a.querySelector('.run-st').textContent }))")
    assert [(r["href"], r["title"], r["status"]) for r in rows] == \
        [(f"#/run/{c['run_id']}", c["title"], c["status_label"]) for c in served]
    assert sorted(r["title"] for r in rows) == ["Describe churn.csv", "Describe sales.csv"]      # the scenario's own titles
    tab.shot("runs")
    tab.page.locator(".runs-page .run-row").first.click()
    goes_to(tab, f"#/run/{served[0]['run_id']}")
    tab.wait("() => !!document.querySelector('.run-page .run-title')")
    assert tab.page.inner_text(".run-title") == served[0]["title"] != ""
    assert tab.page.locator(".run-title").bounding_box()["height"] > 0                          # and it is on the screen
    tab.scene_ready()
    tab.shot("run")
    quiet(tab)


def test_a_run_of_the_studio_tab_and_the_scene_handed_back(stack: Stack, tab: Tab) -> None:
    s = stack.seed("two_concurrent_runs")
    run = sc.RUN_A
    stack.sql("UPDATE core.runs SET status = 'completed' WHERE id = %s", (run,))     # the orchestrator ended it (its events did)
    tab.page.goto(stack.link(f"/run/{run}?tab=studio"))
    tab.wait("async () => { const m = await import('/static/studio/ui/session.js'); const s = m.studioSession();"
             " return !!s.snapshot && !!s.scene; }")
    assert tab.session("s => s.scope.run_id") == run
    assert tab.session("s => s.snapshot.runs.map((r) => r.run_id)") == [run]            # the run's scope
    timeline = StudioTimeline.model_validate(tab.api(f"/api/runs/{run}/studio/timeline"))
    assert timeline.run_id == run and timeline.keyframes, "the run's timeline is empty"
    tab.shot("run-studio")
    # leaving: Home takes the scene back at the live state of every run
    tab.page.locator(".brand").click()
    goes_to(tab, "#/")
    tab.scene_ready()
    assert tab.session("s => s.scope.run_id") is None
    assert agrees(tab) == []
    assert len(tab.api("/api/studio")["runs"]) == len(s.plans)
    quiet(tab)


@pytest.mark.xfail(strict=True, reason="E2E-1: a run's Studio tab never reads GET /api/runs/{run}/studio/timeline: "
                                       "views/run.js imports studio/ui/replay.js, which is not in the package (S4)")
def test_the_studio_tab_of_an_ended_run_replays_its_timeline(stack: Stack, tab: Tab) -> None:
    stack.seed("two_concurrent_runs")
    stack.sql("UPDATE core.runs SET status = 'completed' WHERE id = %s", (sc.RUN_A,))
    tab.page.goto(stack.link(f"/run/{sc.RUN_A}?tab=studio"))
    tab.scene_ready()
    wait_until(tab, lambda: any(url.endswith("/studio/timeline") for _, url in tab.requests), "the timeline's request", seconds=8)


@pytest.mark.xfail(strict=True, reason="E2E-4: a floor or agent stop imports studio/ui/cards.js, which is not in the package: "
                                       "a 404 and a console error at every stop, the sheet's card never painted")
def test_a_floor_stop_requests_nothing_that_is_missing(stack: Stack, tab: Tab) -> None:
    stack.seed("two_concurrent_runs")
    tab.home(stack, "/studio/floor/bench")
    tab.wait("() => document.querySelector('.lab')?.dataset.stop === 'floor'")
    time.sleep(2)
    assert pending(tab) == [] and tab.errors == [], (tab.failed, tab.errors)
