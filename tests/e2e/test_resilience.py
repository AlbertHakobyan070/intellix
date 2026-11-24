"""Resilience over the whole chain (see conftest.py): the studio stream dropped, and WebGL2 refused."""
from __future__ import annotations

import pytest

from tests.e2e.conftest import Stack, Tab, agrees, quiet, wait_until

pytestmark = [pytest.mark.ui, pytest.mark.pg, pytest.mark.e2e]

NAMES = ("Intake", "Planner", "Researcher", "Data engineer", "Analyst", "Reporter", "Critic")


def test_a_dropped_studio_stream_reconnects_and_catches_up_without_duplicates(stack: Stack, tab: Tab) -> None:
    s = stack.seed("t2_ab_test", 0)
    cp = s.checkpoints
    stack.more(s, 0, cp[0])
    streams: list[dict] = []
    dropped: list[int] = []

    def handle(route) -> None:                                              # the first request of the studio stream dies
        streams.append(dict(route.request.headers))
        if not dropped:
            dropped.append(1)
            route.abort()
        else:
            route.continue_()

    tab.page.route("**/api/studio/stream*", handle)
    tab.home(stack)
    stack.more(s, cp[0], cp[2])                                             # events the dropped stream could not carry
    wait_until(tab, lambda: len(streams) >= 2, "the stream's reconnect", seconds=20)
    assert streams[1].get("last-event-id"), streams[1]                       # it resumes from the cursor, not from nothing
    assert agrees(tab, seconds=30) == []
    tab.wait("async () => { const m = await import('/static/studio/ui/session.js');"
             " return m.studioSession().state.state === 'live'; }", timeout=30_000)
    stack.more(s, cp[2], cp[3])                                             # and it is live again afterwards
    assert agrees(tab, seconds=20) == []
    ids = tab.session("s => s.activity.map((t) => t.id)")
    assert len(ids) == len(set(ids)), ids                                   # no transient twice
    runs = tab.session("s => s.snapshot.runs.map((r) => r.run_id)")
    assert len(runs) == len(set(runs)) == 1
    assert len(streams) == 2, f"the stream was opened {len(streams)} times"
    tab.shot("stream-dropped")
    # the abort is the browser's net error, logged by Chromium itself: nothing else may be an error
    assert [e for e in tab.errors if "ERR_FAILED" not in e and "Failed to load resource" not in e] == []
    assert tab.csp == [] and tab.outside == []


FLOOR = "() => document.querySelector('.lab')?.dataset.stop === 'floor'"


def at_floor(tab) -> None:
    """L1's tiers name agents at the 2D building overview only from 1.5x; a 2D floor stop (no cut) names every agent."""
    tab.page.evaluate("location.hash = '#/studio/floor/bench'")
    tab.wait(FLOOR)
    tab.page.wait_for_timeout(500)


@pytest.mark.parametrize("size", ["phone", "desktop"])
def test_a_refused_webgl2_shows_the_2d_section_with_every_agents_label(stack: Stack, tab_factory, size: str) -> None:
    stack.seed("two_concurrent_runs")
    with tab_factory(size, webgl=False) as tab:
        tab.home(stack)
        assert tab.session("s => s.scene.tier") == "2d"
        assert tab.session("s => s.scene.degraded") == "studio_webgl_unavailable"
        assert tab.page.locator("[data-degraded]:visible, .strip[data-name=studio_webgl_unavailable]").count() >= 1
        assert agrees(tab) == []
        for agent in tab.page.locator("[data-agent]").all():               # at the overview each keeps its spoken name
            assert agent.get_attribute("aria-label"), agent.get_attribute("data-agent")
        at_floor(tab)
        names = tab.page.evaluate("() => [...document.querySelectorAll('[data-agent] [data-name]')].map((e) => e.textContent)")
        assert names == list(NAMES)
        for agent in tab.page.locator("[data-agent]").all():
            assert agent.locator("[data-name]").is_visible(), agent.get_attribute("aria-label")
        tab.shot("webgl-refused")
        quiet(tab)


@pytest.mark.parametrize("size", [
    "phone",
    "desktop"])
def test_the_2d_sections_labels_stay_inside_the_stage(stack: Stack, tab_factory, size: str) -> None:
    stack.seed("two_concurrent_runs")
    with tab_factory(size, webgl=False) as tab:
        tab.home(stack)
        at_floor(tab)
        tab.shot("webgl-refused-labels")
        stage = tab.page.locator(".lab-stage").bounding_box()
        out = []
        for agent in tab.page.locator("[data-agent]").all():
            box = agent.locator("[data-name]").bounding_box()
            if not (stage["x"] - 1 <= box["x"] and box["x"] + box["width"] <= stage["x"] + stage["width"] + 1):
                out.append((agent.get_attribute("data-agent"), round(box["x"]), round(box["width"])))
        assert out == [], (out, stage)
