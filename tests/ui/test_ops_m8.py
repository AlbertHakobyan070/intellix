"""The Ops screen's metric sections in a real browser: `views/ops.js` (docs/contracts/M8.md section 11 M8-2c, M8-D20).

The harness is test_screens_c.py's (`Fake`, `open_at`; `lab` is re-declared): the console over fakes, real static files and
CSP. Here `/api/ops` answers an `OpsView` whose `metrics` is an `OpsMetrics` (validated by its model) or null, and the query of
every read is recorded. Screenshots of the full screen at 360 and 1280 px in both lab themes go under `DSA_SHOTS` when it is set
(tmp_path otherwise).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("playwright")

from ds_agents.api.models import OpsMetrics  # noqa: E402
from tests.ui import test_home as harness  # noqa: E402
from tests.ui.conftest import axe, load_axe  # noqa: E402
from tests.ui.test_screens_c import MODULES, PATHS, Fake, no_scroll, open_at, ops  # noqa: E402

pytestmark = pytest.mark.ui

SMALL, WIDE = (360, 640), harness.WIDE
SECTIONS = ("cost", "latency", "cache", "errors", "degradations", "checks", "gates", "eta", "sandbox", "knowledge", "coverage",
            "signals")
EVIL = '<img src=x onerror="window.__pwned=1">'


def metrics(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "days": 7,
        "since": "2026-11-11T09:05:00Z",
        "window_usd": 1.234,
        "month_usd": 12.5,
        "cost": [{"group": "provider", "name": "anthropic", "usd": 1.2, "estimated": True},
                 {"group": "role", "name": "analyst", "usd": 0.9, "estimated": False}],
        "latency": [{"role": "analyst", "model": "sonnet", "agent": "analyst", "calls": 40, "ok_calls": 38, "p50_ms": 820.0,
                     "p95_ms": 4100.0}],
        "cache": [{"provider": "anthropic", "model": "sonnet", "prompt_tokens": 1000, "cache_read_tokens": 600,
                   "cache_write_tokens": 100, "ratio": 0.6}],
        "errors": [{"name": "provider_timeout", "n": 3}],
        "degradations": [{"name": "live_polling", "n": 2}],
        "checks": [{"check_id": "nulls.rate", "passed": 9, "warned": 1, "failed": 0}],
        "gates": [{"gate_kind": "plan", "opened": 5, "by_owner": 3, "automatic": 1, "timed_out": 1, "rejected": 0, "open_now": 0,
                   "p50_wait_s": 42.0, "p90_wait_s": 300.0}],
        "eta": [{"family": "t2_ab_test", "n": 250, "coverage_50": 0.5, "coverage_80": 0.81, "log_error": 0.2, "sharpness": 0.3,
                 "prior_share": 0.1}],
        "eta_gate": {"n": 250, "coverage_80": 0.81, "in_band": True},
        "sandbox": [{"profile": "default", "executions": 30, "oom_kills": 1, "timeouts": 0, "p50_ms": 900.0, "p95_ms": 3000.0,
                     "p50_queued_ms": 12.0}],
        "knowledge": [{"tool": "noetrix.search", "calls": 8, "errors": 1, "p50_ms": 200.0, "p95_ms": 700.0}],
        "coverage": [{"route": "stats", "covered": 4, "partial": 1, "gap": 2}],
        "signals": [{"name": "leakage_candidate", "n": 2}],
        "banners": [],
        "links": [{"name": "phoenix", "url": "http://127.0.0.1:6006"}, {"name": "mlflow", "url": "http://127.0.0.1:5000"}],
    }
    return OpsMetrics.model_validate({**base, **changes}).model_dump(mode="json")


def empty_metrics(**changes: Any) -> dict[str, Any]:
    none = {k: [] for k in ("cost", "latency", "cache", "errors", "degradations", "checks", "gates", "eta", "sandbox",
                            "knowledge", "coverage", "signals", "links")}
    return metrics(window_usd=0.0, month_usd=0.0, eta_gate={"n": 0, "coverage_80": None, "in_band": None}, **{**none, **changes})


class Recording(Fake):
    """Fake that notes the query of each /api/ops read and every /api/me read."""

    def __init__(self) -> None:
        super().__init__()
        self.queries: list[dict[str, list[str]]] = []
        self.me_reads = 0

    def __call__(self, route: Any) -> None:
        url = urlsplit(route.request.url)
        if url.path == "/api/ops":
            self.queries.append(parse_qs(url.query))
        if url.path == "/api/me":
            self.me_reads += 1
        super().__call__(route)


@pytest.fixture
def lab(chromium, console, local_init_data, monkeypatch):
    monkeypatch.setattr(harness, "OWN", (*harness.OWN, *MODULES))
    monkeypatch.setattr(harness, "_faked", lambda path: path.startswith(PATHS))
    yield from harness.make_lab(chromium, console, local_init_data)


def with_metrics(**changes: Any) -> Recording:
    api = Recording()
    api.ops = ops(metrics=metrics(**changes))
    return api


def test_null_metrics_is_the_m7_screen_unchanged(lab):
    api = Recording()
    view = open_at(lab, api, "/ops")
    page = view.page
    assert page.locator("#view [data-sec]").count() == 0 and page.locator("#view select").count() == 0
    assert api.queries == [{}] and api.me_reads == 1          # the shell's own /api/me read only; no days, no link check
    assert page.locator("#view .health li").count() == 3 and page.locator("#main-action").count() == 0
    view.clean()


def test_every_section_shows_its_rows_and_the_spend_tiles(lab):
    api = with_metrics()
    view = open_at(lab, api, "/ops")
    page = view.page
    kpis = view.texts("[data-sec=spend] .kpi")
    assert any("Spend, last 7 days" in k and "$1.23" in k for k in kpis)
    assert any("Spend this month" in k and "$12.50" in k for k in kpis)
    shown = [s.get_attribute("data-sec") for s in page.locator("#view [data-sec]").all()]
    assert shown == ["spend", *SECTIONS, "links"]
    for name in SECTIONS:
        assert page.locator(f"[data-sec={name}] table tbody tr").count() >= 1, name
        assert page.locator(f"[data-sec={name}] .named-state").count() == 0, name
    assert "anthropic" in view.text("[data-sec=cost]") and "estimate" in view.text("[data-sec=cost]")
    assert "60%" in view.text("[data-sec=cache]") and "820 ms" in view.text("[data-sec=latency]")
    assert "provider_timeout" in view.text("[data-sec=errors]") and "leakage_candidate" in view.text("[data-sec=signals]")
    gate = view.text("[data-sec=eta] .kpi")
    assert "81%" in gate and "250" in gate and "in band" in gate
    assert page.locator("#view .health li").count() == 3 and page.locator("#main-action").count() == 0
    view.clean()


def test_a_section_with_no_rows_says_so_and_the_gate_tile_says_not_enough_steps(lab):
    api = Recording()
    api.ops = ops(metrics=empty_metrics())
    view = open_at(lab, api, "/ops")
    page = view.page
    for name in SECTIONS:
        assert page.locator(f"[data-sec={name}] .named-state[data-code=empty]").count() == 1, name
        assert page.locator(f"[data-sec={name}] table").count() == 0, name
    assert "not enough steps yet" in view.text("[data-sec=eta] .kpi")
    assert "$0.00" in view.text("[data-sec=spend]")
    view.clean()


def test_out_of_band_and_banners_are_named_strips_on_top(lab):
    ids = ["judge_same_family", "tracing_export_failing", "tracing_skipped_policy", "eta_out_of_band", "mlflow_backlog",
           "eta_service_down"]
    api = with_metrics(banners=ids, eta_gate={"n": 250, "coverage_80": 0.4, "in_band": False})
    api.ops = {**api.ops, "outbox_failed": 1}
    view = open_at(lab, api, "/ops")
    page = view.page
    names = [s.get_attribute("data-name") for s in page.locator("#view .strip").all()]
    assert names[: len(ids)] == ids and "outbox" in names
    assert all(view.text(f"[data-name={i}]").strip() for i in ids)
    assert "out of band" in view.text("[data-sec=eta] .kpi")
    # the strips come before the tiles
    assert page.evaluate("() => document.querySelector('.strip').compareDocumentPosition(document.querySelector('.kpis')) & 4")


def test_the_links_show_only_on_the_pc_and_only_while_the_probe_is_up(lab):
    api = with_metrics()
    view = open_at(lab, api, "/ops")
    assert view.texts("#view [data-sec=links] li") == ["Phoenix (desktop): http://127.0.0.1:6006",
                                                      "MLflow (desktop): http://127.0.0.1:5000"]
    assert view.page.locator("#view [data-sec=links] a").count() == 0       # test_static.py: no value reaches an href

    away = with_metrics()
    away.local = False
    view = open_at(lab, away, "/ops")
    assert view.page.locator("#view [data-sec=links]").count() == 0

    down = with_metrics(links=[{"name": "mlflow", "url": "http://127.0.0.1:5000"}])
    view = open_at(lab, down, "/ops")
    assert view.texts("#view [data-sec=links] li") == ["MLflow (desktop): http://127.0.0.1:5000"]

    none = with_metrics(links=[])
    view = open_at(lab, none, "/ops")
    assert view.page.locator("#view [data-sec=links]").count() == 0


def test_the_days_selector_reads_again_and_keeps_its_choice(lab):
    api = with_metrics()
    view = open_at(lab, api, "/ops", clock=True)
    page = view.page
    select = page.locator("#view select.days")
    assert [o.get_attribute("value") for o in select.locator("option").all()] == ["1", "7", "30", "90"]
    assert select.input_value() == "7" and api.queries == [{}]
    api.ops = ops(metrics=metrics(days=30, window_usd=9.0))
    select.focus()
    select.select_option("30")
    view.until(lambda: api.queries[-1:] == [{"days": ["30"]}], "the read with days=30")
    view.until(lambda: "$9.00" in view.text("[data-sec=spend]"), "the 30-day answer")
    assert page.locator("#view select.days").input_value() == "30"
    assert page.evaluate("() => document.activeElement.matches('select.days')")
    page.clock.run_for(16000)                                 # the timed refresh keeps the choice
    view.until(lambda: len(api.queries) >= 3, "the refresh")
    assert api.queries[-1] == {"days": ["30"]} and page.locator("#view select.days").input_value() == "30"


def test_a_failed_days_read_keeps_the_last_answer_and_the_old_choice(lab):
    api = with_metrics()
    view = open_at(lab, api, "/ops")
    page = view.page
    api.ops_plan.append((503, "unavailable", "the database is down"))
    page.locator("#view select.days").select_option("90")
    view.until(lambda: page.locator("[data-name=stale]").count() == 1, "the stale strip")
    assert "the database is down" in view.text("[data-name=stale]")
    assert page.locator("#view [data-sec]").count() == len(SECTIONS) + 2
    assert page.locator("#view select.days").input_value() == "7"


def test_names_from_data_are_text_not_markup(lab):
    api = with_metrics(errors=[{"name": EVIL, "n": 1}], cost=[{"group": "agent", "name": EVIL, "usd": 1.0, "estimated": False}])
    view = open_at(lab, api, "/ops")
    page = view.page
    assert EVIL in view.text("[data-sec=errors]") and EVIL in view.text("[data-sec=cost]")
    assert page.locator("#view img").count() == 0 and page.evaluate("() => window.__pwned") is None
    view.clean()


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
@pytest.mark.parametrize("size", [SMALL, WIDE], ids=["360x640", "1280x800"])
@pytest.mark.parametrize("shape", ["full", "empty"])
def test_the_screen_never_scrolls_sideways_and_is_shot(lab, tmp_path, shape, size, theme):
    api = with_metrics(banners=["eta_out_of_band", "mlflow_backlog"]) if shape == "full" else Recording()
    if shape == "empty":
        api.ops = ops(metrics=empty_metrics())
    view = open_at(lab, api, "/ops", size=size, theme=theme)
    no_scroll(view, size[0])
    view.page.screenshot(path=str(harness.shots(tmp_path) / f"ops-{shape}-{theme}-{size[0]}x{size[1]}.png"), full_page=True)
    view.clean()


@pytest.mark.parametrize("shape", ["full", "empty"])
def test_the_screen_passes_axe_on_the_phone_in_both_lab_themes(lab, shape):
    for theme in ("lab-night", "lab-day"):
        api = with_metrics(banners=["eta_out_of_band"]) if shape == "full" else Recording()
        if shape == "empty":
            api.ops = ops(metrics=empty_metrics())
        view = open_at(lab, api, "/ops", size=SMALL, theme=theme)
        load_axe(view.page, view.page.url.split("/#")[0])
        found = axe(view.page)
        assert found["violations"] == [], (shape, theme, found["violations"])


def test_a_pick_in_flight_when_the_timer_fires_is_kept(lab):
    api = with_metrics()
    view = open_at(lab, api, "/ops", clock=True)
    page = view.page
    api.over["/api/ops"] = "hold"
    page.locator("#view select.days").select_option("30")
    held = api.take(view, "/api/ops")
    assert "days=30" in urlsplit(held.request.url).query
    del api.over["/api/ops"]
    page.clock.run_for(16000)                       # the 15 s refresh fires while the pick is in flight
    view.until(lambda: len(api.queries) >= 3, "the timed refresh")
    assert api.queries[-1] == {"days": ["30"]}      # it asks for the chosen window, not the shown one
    harness._json(held, ops(metrics=metrics(days=30, window_usd=9.0)))
    page.wait_for_timeout(500)
    assert page.locator("#view select.days").input_value() == "30"


class MeFails(Recording):
    fail_me = False

    def __call__(self, route: Any) -> None:
        if self.fail_me and urlsplit(route.request.url).path == "/api/me":
            harness._refuse(route, (503, "unavailable", "me is down"))
            return
        super().__call__(route)


def test_a_failed_me_read_on_refresh_does_not_drop_the_fresh_answer(lab):
    api = MeFails()
    api.ops = ops(metrics=metrics(links=[]))
    view = open_at(lab, api, "/ops", clock=True)
    api.fail_me = True
    api.ops = ops(metrics=metrics(window_usd=9.0))  # the probe came up: links now present, /api/me is down
    view.page.clock.run_for(16000)
    view.until(lambda: "$9.00" in view.text("[data-sec=spend]"), "the fresh spend")
    assert view.page.locator("[data-sec=links]").count() == 0   # no proof of the PC: no links
    # the browser logs the 503 itself; nothing else (no uncaught rejection) may reach the console
    assert all(url.endswith("/api/me") and "503" in text for text, url in view.errors), view.errors
