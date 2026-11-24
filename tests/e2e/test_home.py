"""Sign-in, the studio-first Home and its live updates, over the whole chain (see conftest.py), at 390 x 844 and 1280 x 800.

Each test drives the REAL console against a REAL database: the numbers on the page are compared with what the server serves
over the page's own session (GET /api/studio's snapshot, GET /api/home), never with a constant."""
from __future__ import annotations

import pytest

from tests.e2e.conftest import Stack, Tab, agrees, quiet, seen

pytestmark = [pytest.mark.ui, pytest.mark.pg, pytest.mark.e2e]


def test_sign_in_and_home_equal_what_the_projector_serves(stack: Stack, tab: Tab) -> None:
    stack.seed("two_concurrent_runs")
    tab.home(stack)
    assert tab.page.evaluate("location.hash") == "#/"                       # the fragment's initData is gone from the address
    assert "tgWebAppData" not in tab.page.url
    assert tab.page.locator(".lab[data-state=ready]").count() == 1
    assert tab.page.inner_text("#who").startswith("DS Agents ") and "local session" in tab.page.inner_text("#who")
    assert agrees(tab) == []
    info = tab.session("s => s.scene.info()")
    degraded = tab.session("s => s.scene.degraded")
    assert info["frames"] > 0 and info["tier"] != "2d" and info["firstFrameMs"] is not None, (info, degraded)
    assert tab.page.locator("canvas").count() >= 1
    assert "engine wasm" in tab.page.inner_text("#studio-foot")
    tab.shot("home")
    quiet(tab)
    assert tab.requests and all(url.startswith(stack.base + "/") for _, url in tab.requests)


def test_the_building_is_live_without_a_reload(stack: Stack, tab: Tab) -> None:
    s = stack.seed("t2_ab_test", 0)
    # the orchestrator's gate row, which Home's WAITING reads (the events alone do not open one)
    gate = "gate_01JAAAAAAAAAAAAAAAAAAAAAAA"
    cp = s.checkpoints
    stack.sql("INSERT INTO core.gates (id, run_id, revision, kind, payload, payload_sha256, default_action) "
              "VALUES (%s, %s, 1, 'plan', '{\"title\": \"Approve the plan\"}'::jsonb, %s, 'reject')",
              (gate, stack.runs[0], "0" * 64))
    stack.more(s, 0, cp[0])
    tab.home(stack)
    tab.page.evaluate("window.__same_page = 'yes'")
    assert agrees(tab) == []
    first = seen(tab)
    assert first["kpi"]["you"] == "1"                                       # the open plan gate
    tab.shot("live-0")
    previous, start = first, cp[0]
    changed = 0
    for n, upto in enumerate(cp[1:], 1):
        if n == 1:                                                          # the owner decides the gate: the orchestrator's rows
            stack.sql("UPDATE core.gates SET status = 'approved', decided_by = 'owner:1', decided_at = now(), "
                      "decision = '{\"action\": \"approve\"}'::jsonb WHERE id = %s", (gate,))
        stack.more(s, start, upto)
        start = upto
        assert agrees(tab, seconds=20) == [], f"after checkpoint {n}"
        now = seen(tab)
        changed += (now["kpi"], now["labels"], now["levels"]) != (previous["kpi"], previous["labels"], previous["levels"])
        previous = now
        tab.shot(f"live-{n}")
    assert changed >= 2, "the scenario's checkpoints changed nothing the page showed"
    assert seen(tab)["kpi"]["you"] == "0"                                   # the gate was decided
    assert tab.page.evaluate("window.__same_page") == "yes"                 # nothing reloaded
    assert tab.session("s => s.scene.info().frames") > 1
    quiet(tab)
