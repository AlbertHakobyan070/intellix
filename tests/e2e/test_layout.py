"""What the page looks like at 390 x 844 and 1280 x 800, measured (see conftest.py); the screenshots are taken to be looked at.

Known and not asserted here: the station chips cover level labels on the phone, the phone's wordmark is cut at the building
stop, a callout is clipped by the phone's floor rail, and on the desktop the main button runs under the LEVELS rail."""
from __future__ import annotations

import pytest

from tests.e2e.conftest import Stack, Tab, agrees, quiet

pytestmark = [pytest.mark.ui, pytest.mark.pg, pytest.mark.e2e]

# every visible text of the scene's own labels (an agent's name and state word, a station's label, a callout): the rectangles
# that cross by more than 2 px each way, as [first, second, width, height]
OVERLAPS = """() => {
  const spans = [...document.querySelectorAll('.lab-canvas [data-agent] > [data-name],"""\
    """ .lab-canvas [data-agent] > :nth-child(4), .lab-canvas [data-station] [data-label], .lab-canvas [data-callout]')]
    .filter((e) => e.offsetParent !== null && e.textContent.trim() !== '' && e.getBoundingClientRect().width > 0);
  const out = [];
  for (let i = 0; i < spans.length; i++) for (let j = i + 1; j < spans.length; j++) {
    const a = spans[i].getBoundingClientRect(), b = spans[j].getBoundingClientRect();
    const w = Math.min(a.right, b.right) - Math.max(a.left, b.left), h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    if (w > 2 && h > 2 && spans[i].parentElement !== spans[j].parentElement) {
      out.push([spans[i].textContent.trim(), spans[j].textContent.trim(), Math.round(w), Math.round(h)]);
    }
  }
  return out;
}"""
STOPS = ("#/", "#/studio/floor/bench", "#/studio/agent/analyst")


def settle(tab: Tab, hash_: str) -> None:
    tab.page.evaluate("(h) => { location.hash = h; }", hash_)
    tab.page.wait_for_timeout(2500)                                           # the camera's glide is 550 ms


def test_no_stop_scrolls_sideways_or_pushes_the_bar_out_of_the_screen(stack: Stack, tab: Tab) -> None:
    stack.seed("two_concurrent_runs")
    tab.home(stack)
    width = tab.page.viewport_size["width"]
    for stop in STOPS:
        settle(tab, stop)
        metrics = tab.page.evaluate("""() => ({
          scroll: document.documentElement.scrollWidth,
          bar: [...document.querySelectorAll('#topbar > *, #topbar .bar-tools > *')].filter((e) => e.offsetParent !== null)
            .map((e) => { const r = e.getBoundingClientRect();
              return [e.id || e.className, Math.round(r.left), Math.round(r.right)]; }),
          kpi: (() => { const r = document.getElementById('kpi').getBoundingClientRect();
            return [Math.round(r.left), Math.round(r.right)]; })(),
        })""")
        assert metrics["scroll"] <= width, (stop, metrics["scroll"])
        assert all(left >= 0 and right <= width for _, left, right in metrics["bar"]), (stop, metrics["bar"])
        assert 0 <= metrics["kpi"][0] and metrics["kpi"][1] <= width, (stop, metrics["kpi"])
        tab.shot("layout-" + (stop[2:].replace("/", "-") or "building"))
    assert agrees(tab) == []
    quiet(tab)


def test_the_first_frame_is_drawn_soon_and_the_scene_stays_inside_its_stage(stack: Stack, tab: Tab) -> None:
    stack.seed("two_concurrent_runs")
    tab.home(stack)
    info = tab.session("s => s.scene.info()")
    assert info["firstFrameMs"] < 8000, info                                    # SwiftShader's, a CPU: a real GPU is faster
    assert info["drawCalls"] > 0 and info["triangles"] > 0, info
    stage = tab.page.locator(".lab-stage").bounding_box()
    canvas = tab.page.locator(".lab-canvas canvas").bounding_box()
    assert abs(canvas["width"] - stage["width"]) <= 1 and abs(canvas["height"] - stage["height"]) <= 1, (canvas, stage)
    quiet(tab)


@pytest.mark.xfail(strict=True, reason="E2E-5: at the BENCH floor stop two agents share the level and their labels (name and "
                                       "state word) draw over each other: 'Data engineer' under 'Analyst waiting'")
def test_labels_at_a_floor_stop_do_not_overlap(stack: Stack, tab: Tab) -> None:
    s = stack.seed("t2_ab_test", 0)
    stack.more(s, 0, s.checkpoints[1] + 3)
    tab.home(stack, "/studio/floor/bench")
    tab.page.wait_for_timeout(2500)
    tab.shot("labels-floor-bench")
    assert tab.page.evaluate(OVERLAPS) == []


COVERED = """() => {
  const shown = (s) => [...document.querySelectorAll(s)]
    .filter((e) => e.offsetParent !== null && e.getBoundingClientRect().width > 0);
  const labels = shown('.lab-canvas [data-level] > :first-child, .lab-canvas [data-station] [data-label]');
  const dots = shown('.lab-canvas [data-agent] [data-dot]');
  const out = [];
  for (const l of labels) for (const d of dots) {
    const a = l.getBoundingClientRect(), b = d.getBoundingClientRect();
    const w = Math.min(a.right, b.right) - Math.max(a.left, b.left), h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    if (w > 4 && h > 4) out.push([l.textContent.trim(), d.parentElement.dataset.agent, Math.round(w), Math.round(h)]);
  }
  return out;
}"""


@pytest.mark.xfail(strict=True, reason="E2E-6: the Run page's mini studio draws every level and station label in 280 px: "
                                       "agent dots sit on top of the labels (a level mark, 'Kernels', the ledger's $)")
def test_the_runs_mini_studio_does_not_cover_its_labels(stack: Stack, tab: Tab) -> None:
    stack.seed("two_concurrent_runs")
    tab.page.goto(stack.link(f"/run/{stack.runs[0]}"))
    tab.scene_ready()
    tab.page.wait_for_timeout(1500)
    tab.shot("run-mini")
    assert tab.page.evaluate(COVERED) == []
