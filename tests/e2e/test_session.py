"""Settings (the theme) and the end of a session, over the whole chain (see conftest.py), at 390 x 844 and 1280 x 800."""
from __future__ import annotations

import json
import time

import pytest

from tests.e2e.conftest import Stack, Tab, quiet, seen, wait_until

pytestmark = [pytest.mark.ui, pytest.mark.pg, pytest.mark.e2e]

SETTING = "INSERT INTO core.settings (key, value, updated_by) VALUES ('console.appearance', %s::jsonb, 'e2e') " \
          "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"


def theme(tab: Tab) -> str:
    return tab.page.evaluate("document.documentElement.getAttribute('data-theme')")


def pin(stack: Stack, name: str) -> None:
    stack.sql(SETTING, (json.dumps({"mode": "pinned", "pinned": name, "light": "lab-day", "dark": "lab-night"}),))


def test_the_theme_persists_through_a_reload(stack: Stack, tab: Tab) -> None:
    # `PUT /api/settings` does not exist yet (E2E-2): the admin's write to core.settings stands in for it, and the console's own
    # read, GET /api/me, is what a reload takes the appearance from.
    stack.seed("two_concurrent_runs")
    tab.home(stack)
    assert theme(tab) == "lab-day" and tab.api("/api/me")["appearance"]["mode"] == "follow_telegram"
    for name in ("lab-night", "lab-day", "lab-night"):
        pin(stack, name)
        assert tab.api("/api/me")["appearance"]["pinned"] == name
        tab.page.reload()
        tab.scene_ready()
        assert theme(tab) == name, f"after the reload the theme is {theme(tab)}"
        assert tab.page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--ground').trim()") != ""
        tab.shot(f"theme-{name}")
    assert tab.session("s => s.scene.info().frames") > 0
    quiet(tab)


@pytest.mark.xfail(strict=True, reason="E2E-2: there is no settings route: GET /api/settings is a 404 (routes/admin.py is W0g's "
                                       "empty stub), so the theme cannot be changed through the console")
def test_the_settings_route_exists(stack: Stack, tab: Tab) -> None:
    stack.seed("two_concurrent_runs")
    tab.home(stack)
    assert tab.api("/api/settings")["values"] is not None


@pytest.mark.xfail(strict=True, reason="E2E-3: #/settings answers 'This screen is not available yet': views/settings.js is not "
                                       "in the package, and the top bar's Settings link and the Library lead there")
def test_the_settings_screen_opens(stack: Stack, tab: Tab) -> None:
    stack.seed("two_concurrent_runs")
    tab.home(stack)
    tab.page.evaluate("location.hash = '#/settings'")
    tab.wait("() => !document.querySelector('#view [data-kind=trap]') && !document.querySelector('#view .problem') "
             "&& !!document.querySelector('#view h2')")


@pytest.mark.parametrize("how", ["revoked", "expired"])
def test_a_session_that_ended_shows_the_expired_panel_and_sends_nothing_more(stack: Stack, tab: Tab, how: str) -> None:
    s = stack.seed("t2_ab_test", 0)
    tab.home(stack)
    before = seen(tab)
    if how == "revoked":
        stack.sql("UPDATE core.sessions SET revoked = true, revoked_at = now()")
    else:
        stack.sql("UPDATE core.sessions SET expires_at = now() - interval '1 second'")
    # section 2.5: every open stream re-runs the session check on a 15 s timer, and the reconnect gets 401 `expired`
    wait_until(tab, lambda: tab.page.locator("[data-panel=expired]").count() == 1, "the expired panel", seconds=45)
    assert "Session expired" in tab.page.inner_text("[data-panel=expired]")
    assert tab.page.inner_text("#who") == "not signed in"
    tab.shot(f"expired-{how}")
    sent = len(tab.requests)
    stack.more(s, 0, s.checkpoints[2])                                       # the studio moves on, nobody is told
    time.sleep(4)
    assert len(tab.requests) == sent, tab.requests[sent:]                      # nothing more is sent
    assert tab.page.locator("[data-panel=expired]").count() == 1
    assert tab.page.evaluate("document.getElementById('kpi').hidden")        # the strip is gone with the studio
    assert before["kpi"]["wait"] is not None
    only_401s = [e for e in tab.errors if "401" not in e]
    assert only_401s == [] and tab.csp == [] and tab.outside == [], (tab.errors, tab.csp, tab.outside)
