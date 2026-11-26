"""Runs and Run in a real browser: `views/runs.js` and `views/run.js` (docs/contracts/M7.md section 30.3's 6.3 and 6.5,
sections 3.3, 5.1, 5.2 and 6.2; section 30.5's S1 acceptance; docs/CONSOLE_DESIGN.md sections 5.1, 5.3 and 6).

The harness is tests/ui/test_home.py's (`make_lab`, `Api`, the fixtures): the console over fakes with the real static
files and CSP, `/api/runs`, `/api/runs/{run}`, its events and stream, `/api/projects` and the studio routes scripted
through `page.route`, each fixture validated by its model; S3's scene is the fake that records its calls; S4's
`studio/ui/replay.js` is not on this branch, so its 404 is the named state's test."""
from __future__ import annotations

import json
import math
from collections import deque
from typing import Any

import pytest

pytest.importorskip("playwright")

from ds_agents.api.models import EventView, ProjectCard, StepRow  # noqa: E402
from ds_agents.api.policy import plan_ir_view  # noqa: E402
from ds_agents.policy.data_policy import column_alias  # noqa: E402
from tests.ui import test_home as harness  # noqa: E402

pytestmark = pytest.mark.ui

Api, card, item, detail, snapshot = harness.Api, harness.card, harness.item, harness.detail, harness.snapshot
RUN, GATE, SMALL, WIDE = harness.RUN, harness.GATE, harness.SMALL, harness.WIDE
OTHER = "run_01JBBBBBBBBBBBBBBBBBBBBBBB"
OLDER = "run_01JCCCCCCCCCCCCCCCCCCCCCCC"
NOT_YET = harness.NOT_YET
WIDTHS = "[document.documentElement.scrollWidth, document.documentElement.clientWidth]"


@pytest.fixture
def lab(chromium, console, local_init_data):
    yield from harness.make_lab(chromium, console, local_init_data)


def project(project_id: str, title: str) -> dict[str, Any]:
    return ProjectCard.model_validate({"project_id": project_id, "title": title, "goal": "", "data_policy": "cloud_ok",
                                       "created_at": "2026-11-01T09:00:00Z", "runs": 3, "last_run_at": None,
                                       "default": False}).model_dump(mode="json")


def step(step_id: str, title: str, state: str, **changes: Any) -> dict[str, Any]:
    base = {"step_id": step_id, "title": title, "kind": "agent_task", "agent": "analyst", "desk": None, "skills": [],
            "inputs": [], "engine": None, "depends_on": [], "depth": 0, "side_effect_max": "L0", "gated": False,
            "state": state, "attempt": None, "started_at": None, "finished_at": None, "usd": 0.12, "degradation": None,
            "outputs": []}
    return StepRow.model_validate({**base, **changes}).model_dump(mode="json")


def event(seq: int, kind: str, summary: str, **changes: Any) -> dict[str, Any]:
    base = {"id": 100 + seq, "seq": seq, "ts": f"2026-11-18T09:00:{seq:02d}Z", "kind": kind, "step_id": None, "attempt": None,
            "call_seq": None, "actor": "engine", "level": "info", "summary": summary, "data": {}, "cost": None, "withheld": []}
    return EventView.model_validate({**base, **changes}).model_dump(mode="json")


def frame(data: dict[str, Any]) -> str:
    return f"id: {data['seq']}\nevent: {data['kind']}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def shown(view, selector: str) -> None:
    view.until(lambda: view.page.locator(selector).count() >= 1, selector)


def css_var(view, selector: str, name: str) -> float:
    return float(view.page.locator(selector).evaluate(f"(el) => getComputedStyle(el).getPropertyValue('{name}')").strip("% "))


# --- Runs ---------------------------------------------------------------------------------------------------------------------


def test_runs_lists_run_cards_with_their_meter_filters_and_pages(lab, tmp_path):
    """5.1: RunCard rows with the status, tier, needs-you count, ETA band and the meter with the reserved hatch; filters by
    status, project and tier (each a route, so a deep link, and the request's query); "Older runs" pages by before.
    MainButton "New request" (5.3). Each row links to #/run/:id through routeHref. No horizontal scroll at 360 px."""
    api = Api()
    api.projects = {"projects": [project("demo-proj", "Demo"), project("churn", "Churn")]}
    api.pages[None] = {"runs": [
        card(status="awaiting_gate", status_label="waiting for your approval", needs_you=1),
        card(run_id=OTHER, title="Churn model", project_id="churn", data_policy="local_only", status="completed",
             status_label="completed", usd=1.5, reserved_usd=0.0, eta_p50_s=None, eta_p80_s=None)], "next_before": OTHER}
    api.pages[OTHER] = {"runs": [card(run_id=OLDER, title="Older run", status="failed", status_label="failed")],
                        "next_before": None}
    view = lab(api, "/runs", size=SMALL)
    shown(view, ".runs-page .runlist")
    page = view.page
    rows = page.locator(".runlist a.run-row")
    assert [one.get_attribute("href") for one in rows.all()] == [f"#/run/{RUN}", f"#/run/{OTHER}"]
    first = rows.first.text_content()
    assert all(part in first for part in ("A/B test: checkout button", "waiting for your approval", "T2", "needs you 1",
                                          "~6–9 min", "$0.84 + $0.30 reserved / $3.00"))
    assert rows.first.locator(".status-badge").get_attribute("data-s") == "warning"
    assert round(css_var(view, ".runlist li:first-child .bar > i:not(.held)", "--p")) == 28                 # 0.84 of 3.00
    assert round(css_var(view, ".runlist li:first-child .bar > i.held", "--p")) == 10                       # 0.30 of 3.00
    assert "RunCard.reserved_usd" in rows.first.locator(".run-meter").get_attribute("title")
    assert rows.nth(1).locator(".chip.policy").text_content() == "local only"
    assert view.text("#main-action") == "New request"
    scroll, client = view.get(WIDTHS)
    assert client == 360 and scroll <= client
    page.screenshot(path=str(harness.shots(tmp_path) / "runs-lab-night-360x640.png"))
    page.get_by_role("button", name="Older runs").click()
    view.until(lambda: rows.count() == 3, "the older page")
    assert ("/api/runs", {"before": OTHER}) in api.seen and page.get_by_role("button", name="Older runs").is_hidden()
    page.locator("select[name=status]").select_option("failed")
    view.at("#/runs?status=failed")
    view.until(lambda: ("/api/runs", {"status": "failed"}) in api.seen, "the filtered read")
    shown(view, ".runs-page")
    page.locator("select[name=project]").select_option("churn")
    view.at("#/runs?status=failed&project=churn")
    view.until(lambda: ("/api/runs", {"status": "failed", "project": "churn"}) in api.seen, "both filters")
    shown(view, ".runs-page")
    assert page.locator("select[name=status]").input_value() == "failed"
    page.locator("#main-action").click()
    view.at("#/new")
    view.clean()


@pytest.mark.parametrize("case", ["loading", "empty", "filtered", "error", "expired"])
def test_every_state_of_runs(lab, case):
    """Loading (the router's skeleton until the read answers), empty (no run; none matching the filters), error (the
    problem panel and its retry) and expired (one expired panel)."""
    api = Api()
    api.runs = {"loading": "hold", "error": (500, "internal", "runs hit an error"),
                "expired": (401, "expired", "The session has ended.")}.get(case)
    view = lab(api, "/runs?status=failed" if case == "filtered" else "/runs")
    page = view.page
    if case == "loading":
        view.until(lambda: view.get("document.getElementById('view').getAttribute('aria-busy')") == "true"
                   and page.locator("#view .skel").count() > 0, "the skeleton")
        api.pages[None] = {"runs": [card()], "next_before": None}
        api.take(view, "/api/runs").fulfill(status=200, content_type="application/json", body=json.dumps(api.pages[None]))
        view.until(lambda: page.locator(".runlist a.run-row").count() == 1, "the rows")
        view.clean()
    elif case in ("empty", "filtered"):
        shown(view, ".runs-page .empty")
        assert view.text(".runs-page .empty") == ("No runs yet" if case == "empty" else "No runs match these filters")
        view.clean()
    elif case == "error":
        shown(view, "#view [data-panel=problem]")
        assert page.get_attribute("#view [data-panel=problem]", "data-code") == "internal"
        api.runs = None
        page.get_by_role("button", name="Try again").click()
        shown(view, ".runs-page")
        view.clean("/api/runs")
    else:
        view.until(lambda: page.locator("[data-panel=expired]").count() == 1, "the expired panel")
        assert "The session has ended." in view.text("[data-panel=expired]")
        view.clean("/api/runs")


# --- Run ----------------------------------------------------------------------------------------------------------------------


def test_run_overview_with_its_mini_section_waiting_banners_withheld_and_main_button(lab, tmp_path):
    """5.1: the mini section scoped to the run (the session opened on {run_id}: GET /api/studio?run=, the stage at the
    building stop); then the overview: status, tier, the meter, the check counts, the waiting items (each a link to its
    gate), RunDetail.banners (gate_card_no_chat for a console run, M7-D20) and .withheld as named strips. MainButton
    "Review gate" while RunDetail.waiting is not empty (5.3). The tabs are routes."""
    api = Api(snapshot(scope={"run_id": RUN, "project": None}))
    api.details[RUN] = detail(run=card(status="awaiting_gate", status_label="waiting for your approval", needs_you=1,
                                       data_policy="local_only"),
                              waiting=[item()], banners=["gate_card_no_chat"], withheld=["steps[*].outputs[*].sha256"])
    view = lab(api, f"/run/{RUN}", size=SMALL)
    shown(view, ".run-page")
    page = view.page
    assert view.text(".run-page h1") == "A/B test: checkout button"
    head = view.text(".run-head")
    assert "waiting for your approval" in head and "T2" in head and "$0.84 + $0.30 reserved / $3.00" in head
    assert "passed 3 · warned 1 · failed 0" in view.text(".run-facts")
    assert page.locator(".run-body a.wait-card").get_attribute("href") == f"#/run/{RUN}/gate/{GATE}"
    names = page.evaluate("() => [...document.querySelectorAll('.run-body .strip')].map((s) => s.dataset.name)")
    assert names == ["gate_card_no_chat", "withheld"]
    assert "steps[*].outputs[*].sha256" in view.texts(".run-body .strip")[1]
    view.until(lambda: ("/api/studio", {"run": RUN}) in api.seen, "the run's studio read")
    view.stopped_at("building", None)
    assert view.calls("createScene") == [[".lab-canvas", "auto", False, True]]
    tabs = [one.get_attribute("href") for one in page.locator(".run-tabs a").all()]
    assert tabs == [f"#/run/{RUN}?tab={tab}" for tab in ("overview", "steps", "events", "studio")]
    assert page.get_attribute(".run-tabs a[aria-current]", "href") == f"#/run/{RUN}?tab=overview"
    scroll, client = view.get(WIDTHS)
    assert client == 360 and scroll <= client
    page.screenshot(path=str(harness.shots(tmp_path) / "run-lab-night-360x640.png"))
    button = page.locator("#main-action")
    view.until(lambda: button.count() == 1 and button.text_content() == "Review gate", "Review gate")
    button.click()
    view.at(f"#/run/{RUN}/gate/{GATE}")
    view.clean()


def test_run_steps_link_to_their_step_and_events_read_then_follow_the_run_stream(lab):
    """Steps: StepRow in plan order, each deep-linking to #/run/:id/step/:sid through routeHref. Events: the first pages
    (GET /api/runs/{run}/events, section 5.2), then the run stream (section 5.1) from the last seq; a withheld summary
    (section 4) says so."""
    api = Api(snapshot(scope={"run_id": RUN, "project": None}))
    api.details[RUN] = detail(steps=[step("data.load", "Load the data", "succeeded"),
                                     step("stats.test", "Test the difference", "running", depends_on=["data.load"], depth=1)])
    api.events[RUN] = [event(1, "run.created", "Run created"), event(2, "plan.drafted", "", withheld=["summary", "data"])]
    later = event(3, "step.started", "stats.test started")
    api.streams[f"/api/runs/{RUN}/stream"] = deque(["retry: 2000\n\n" + frame(later)])
    view = lab(api, f"/run/{RUN}?tab=steps", size=SMALL)
    shown(view, ".run-body .runlist")
    page = view.page
    rows = page.locator(".run-body a.run-row")
    assert [one.get_attribute("href") for one in rows.all()] == [f"#/run/{RUN}/step/data.load", f"#/run/{RUN}/step/stats.test"]
    assert "Load the data" in rows.first.text_content() and "succeeded" in rows.first.text_content()
    assert view.page.locator("#main-action").count() == 0                                   # nothing waits: no MainButton
    page.locator(".run-tabs a", has_text="Events").click()
    view.at(f"#/run/{RUN}?tab=events")
    view.until(lambda: page.locator(".event-list li").count() == 3, "two read and one streamed")
    assert ("/api/runs/" + RUN + "/events", {"after": "0", "limit": "200"}) in api.seen
    kinds = view.texts(".event-list .kind")
    assert kinds == ["run.created", "plan.drafted", "step.started"]
    assert "withheld" in view.texts(".event-list li")[1]
    assert page.get_attribute(".event-list", "role") == "log"                               # polite: CONSOLE_UX_BRIEF section 9
    view.clean()


@pytest.mark.parametrize("status", ["running", "completed"])
def test_run_studio_tab_replays_only_an_ended_run_and_names_a_missing_panel(lab, status):
    """6.5: the studio tab mounts S4's ../studio/ui/replay.js once the run has ended; "This panel is not available yet"
    when that import fails (routed to a 404 here)."""
    api = Api(snapshot(scope={"run_id": RUN, "project": None}))
    api.details[RUN] = detail(run=card(status=status, status_label=status))
    view = lab(api, f"/run/{RUN}", size=WIDE)
    shown(view, ".run-page")
    view.page.route("**/static/studio/ui/replay.js", lambda r: r.fulfill(status=404, body=""))
    view.go(f"/run/{RUN}?tab=studio")
    shown(view, ".run-body .named-state, .run-body .empty")
    if status == "running":
        assert view.text(".run-body") == "The replay opens when the run ends"
        view.clean()
    else:
        view.until(lambda: view.text(".run-body") == NOT_YET, "the replay's named state")
        view.clean("studio/ui/replay.js")


# S4's replay as section 30.3's 6.5 and 30.4 state it: it drives the page's one scene (setTimeline, then setTime), and
# records every setTime the scene gets from then on in window.__times.
REPLAY = """\
export async function mountReplay(el, { run, session }) {
  const scene = session.scene ?? await new Promise((done) => {
    const off = session.on(() => { if (session.scene) { off(); done(session.scene); } });
  });
  window.__times = [];
  scene.setTime = (t) => { window.__times.push(t); window.__scene.calls.push(["setTime", t]); };
  scene.setTimeline({ kind: "timeline" });
  scene.setTime(1234);
  el.textContent = `replaying ${run}`;
  return () => {};
}
"""


def test_the_replay_drives_the_scenes_time_and_a_live_tab_takes_it_back(lab):
    """Section 30.4's scene API: on an ended run's studio tab S4's replay drives the one scene with setTimeline and
    setTime, so the session gives it no live time meanwhile (session.js's mountStage with live: false). Back on a live tab
    the session resets the scene to the live state (setSnapshot) and drives the live clock again."""
    api = Api(snapshot(scope={"run_id": RUN, "project": None}))
    api.details[RUN] = detail(run=card(status="completed", status_label="completed"))
    view = lab(api, f"/run/{RUN}", size=WIDE)
    shown(view, ".run-page")
    view.stopped_at("building", None)
    page = view.page
    page.route("**/static/studio/ui/replay.js", lambda r: r.fulfill(status=200, content_type=harness.JS, body=REPLAY))
    view.go(f"/run/{RUN}?tab=studio")
    view.until(lambda: view.text(".run-body") == f"replaying {RUN}", "the replay")
    page.wait_for_timeout(300)                                             # animation frames, in real time
    assert view.get("window.__times") == [1234]
    resets = len(view.calls("setSnapshot"))
    view.go(f"/run/{RUN}?tab=overview")
    shown(view, ".run-facts")
    view.until(lambda: len(view.calls("setSnapshot")) == resets + 1, "the scene reset to the live state")
    page.wait_for_timeout(300)
    assert view.get("window.__times") == [1234, None]                      # the take-back: the scene's own clock, no number
    calls = view.get("window.__scene.calls")
    taken = calls[calls.index(["setTime", 1234]) + 1:]                      # what the scene got after the replay's last word
    after = [c[0] for c in taken if c[0] in ("setSnapshot", "setStale", "setTime", "applyDelta")]
    assert after == ["setSnapshot", "setStale", "setTime"]                 # the order, and no delta or snapshot in the replay
    view.clean()


def test_a_deep_link_to_the_studio_tab_hands_the_scene_to_the_replay(lab, telegram_stub, telegram_init_data):
    """B3 (AR3 d): #/run/<id>?tab=studio opened directly mounts the stage with live: false before the replay's module
    arrives, so neither the scene's first snapshot, a delta that comes while it replays, the stale flag nor a time reaches
    it until a live tab is opened; that tab then resets the scene to the live state."""
    snap = snapshot(scope={"run_id": RUN, "project": None})
    api = Api(snap)
    api.details[RUN] = detail(run=card(status="completed", status_label="completed"))
    at = "2026-11-18T09:00:45Z"
    api.polls.append({"cursor": f"{harness.EPOCH}.20", "snapshot": None, "deltas": [
        harness.delta(20, at, presence=harness.presence(snap, "analyst", state="blocked"))]})
    view = lab(api, f"/run/{RUN}?tab=studio", size=WIDE, sdk=telegram_stub(telegram_init_data),
               init=("window.Telegram.WebApp.platform = 'ios';",))
    view.until(lambda: view.get("window.__scene?.created ?? 0") == 1, "the scene")
    view.until(lambda: not api.polls, "the delta's poll")
    view.page.wait_for_timeout(500)
    for method in ("setSnapshot", "applyDelta", "setStale", "setTime"):
        assert view.calls(method) == [], method
    view.go(f"/run/{RUN}?tab=overview")
    view.until(lambda: len(view.calls("setSnapshot")) == 1, "the reset to the live state")
    assert view.calls("applyDelta") == [] and view.calls("setTime") == [[None]]
    view.clean("/studio/timeline")                      # S4's real replay asks for the timeline; the refusal drives no scene


def test_every_number_on_runs_and_run_names_its_served_field(lab):
    """CONSOLE_DESIGN.md section 6 on Runs and on Run's overview, steps and events: every number shown names its served
    field (tests/ui/test_home.py's UNTITLED): a run row's tier, needs-you count and ETA band, the run's tier, a waiting
    item's opening, a step's layer and an event's time."""
    api = Api(snapshot(scope={"run_id": RUN, "project": None}))
    api.pages[None] = {"runs": [card(needs_you=1)], "next_before": None}
    api.details[RUN] = detail(waiting=[item()], steps=[step("stats.test", "Test the difference", "running", depth=1)])
    api.events[RUN] = [event(1, "run.created", "Run created")]
    view = lab(api, "/runs", size=SMALL)
    shown(view, ".runs-page .runlist")
    page = view.page
    assert page.evaluate(harness.UNTITLED) == []
    assert "RunCard.needs_you" in page.get_attribute(".run-row .run-m .num", "title")
    for tab, ready, selector, field in [("overview", ".run-body a.wait-card", ".wait-line", "WaitingItem.gate_kind, opened_at"),
                                        ("steps", ".run-body a.run-row", ".run-body .run-m", "StepRow.step_id, agent, depth"),
                                        ("events", ".event-list li", ".event-list time", "EventView.ts")]:
        view.go(f"/run/{RUN}?tab={tab}")
        shown(view, ready)
        assert page.evaluate(harness.UNTITLED) == [], tab
        assert field in page.get_attribute(selector, "title"), tab
    assert page.get_attribute(".run-head .num", "title") == "RunCard.tier"
    view.clean()


@pytest.mark.parametrize("case", ["loading", "not_found", "expired", "empty", "studio-refused"])
def test_every_state_of_run(lab, case):
    """Loading (the router's skeleton), error (an unknown run is the not_found panel), expired, empty (no plan yet: no
    step, no MainButton) and a refused studio read, which the mini section names while the rest of Run works. Degraded and
    withheld are the overview's strips (above)."""
    api = Api(snapshot(scope={"run_id": RUN, "project": None}))
    api.details[RUN] = {"loading": "hold", "expired": (401, "expired", "The session has ended.")}.get(case, detail())
    if case == "not_found":
        del api.details[RUN]
    if case == "studio-refused":
        api.studio = (404, "not_found", "the studio is not served here")
    view = lab(api, f"/run/{RUN}?tab=steps" if case == "empty" else f"/run/{RUN}")
    page = view.page
    if case == "loading":
        view.until(lambda: page.locator("#view .skel").count() > 0, "the skeleton")
        api.take(view, f"/api/runs/{RUN}").fulfill(status=200, content_type="application/json", body=json.dumps(detail()))
        shown(view, ".run-page")
        view.clean()
    elif case == "not_found":
        shown(view, "#view [data-panel=problem]")
        assert page.get_attribute("#view [data-panel=problem]", "data-code") == "not_found"
        view.clean(f"/api/runs/{RUN}")
    elif case == "expired":
        view.until(lambda: page.locator("[data-panel=expired]").count() == 1, "the expired panel")
        view.clean(f"/api/runs/{RUN}")
    elif case == "empty":
        shown(view, ".run-body .empty")
        assert view.text(".run-body .empty") == "No plan yet"
        assert page.locator("#main-action").count() == 0
        view.clean()
    else:
        shown(view, ".run-mini [data-panel=problem]")
        assert page.get_attribute(".run-mini [data-panel=problem]", "data-code") == "not_found"
        assert "passed 3" in view.text(".run-facts")
        view.clean("/api/studio")


# --- Run's tables (F7, the owner's session of 2026-11-26) ---------------------------------------------------------------------

SHA = "ab" * 32
SALES = {"name": "sales", "kind": "dataset.tabular", "sha256": SHA, "alias": f"art://demo-proj/{RUN}/_run/sales"}
NOTES = {"name": "notes", "kind": "file.blob", "sha256": SHA, "alias": f"art://demo-proj/{RUN}/_run/notes"}


def out(step_id: str, name: str, kind: str, sha256: str | None = SHA) -> dict[str, Any]:
    return {"name": name, "ref": f"demo-proj/{RUN}/{step_id}/{name}", "kind": kind, "sha256": sha256}


def produced(sha256: str | None = SHA) -> list[dict[str, Any]]:
    """A step that wrote a table and a figure, and one still running whose table is not bound yet."""
    return [step("data.clean", "Clean the data", "succeeded", outputs=[out("data.clean", "clean", "dataset.tabular", sha256),
                                                                        out("data.clean", "chart", "figure.png", sha256)]),
            step("stats.t1", "Test", "running", depth=1, outputs=[out("stats.t1", "table", "table.parquet", None)])]


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
@pytest.mark.parametrize("size", [SMALL, WIDE], ids=["360x640", "1280x800"])
def test_run_overview_links_each_table_input_and_output_to_its_table_view(lab, tmp_path, size, theme):
    """F7: the overview's Tables lists each tabular run input (GET /api/runs/{run}/plan's ir.inputs, by its identity
    {project}/sha256/{hex}) and each bound tabular step output (OutputRef.ref), each a link to #/artifact/<ref> through
    routeHref; a figure, a blob and an output not bound yet are not listed. No horizontal scroll at 360 px."""
    api = Api(snapshot(scope={"run_id": RUN, "project": None}))
    api.details[RUN] = detail(steps=produced())
    api.plans[RUN] = harness.plan_view(NOTES, SALES)
    view = lab(api, f"/run/{RUN}", size=size, theme=theme)
    shown(view, ".run-tables a")
    page = view.page
    links = page.locator(".run-tables a")
    assert [one.get_attribute("href") for one in links.all()] == [f"#/artifact/demo-proj/sha256/{SHA}",
                                                                  f"#/artifact/demo-proj/{RUN}/data.clean/clean"]
    assert view.texts(".run-tables a") == ["sales", "clean"]
    assert "input" in view.texts(".run-tables li")[0] and "data.clean" in view.texts(".run-tables li")[1]
    assert (f"/api/runs/{RUN}/plan", {}) in api.seen
    assert page.evaluate(harness.UNTITLED) == []
    scroll, client = view.get(WIDTHS)
    assert client == size[0] and scroll <= client
    page.screenshot(path=str(harness.shots(tmp_path) / f"run-tables-{theme}-{size[0]}x{size[1]}.png"), full_page=True)
    links.first.click()
    view.at(f"#/artifact/demo-proj/sha256/{SHA}")
    view.clean(f"/api/artifacts/demo-proj/sha256/{SHA}")


def test_under_redacted_run_links_an_input_by_its_identity_not_its_aliased_alias(lab):
    """Under redacted, plan_ir_view aliases every whole-word flagged name in every IR string, RunInput.alias included: an
    input file `email` of project `crm-name` comes back as art://crm-col_.../_run/col_..., a ref no artifact row has. Run
    links the input by its identity, {RunCard.project_id}/sha256/{RunInput.sha256}, which is never aliased; its label is the
    name as the server sent it (the alias)."""
    raw = {"name": "email", "kind": "dataset.tabular", "sha256": SHA, "alias": f"art://crm-name/{RUN}/_run/email"}
    ir = plan_ir_view({"inputs": [raw]}, "redacted", hidden=frozenset({"email", "name"}))
    assert ir["inputs"][0]["alias"] != raw["alias"]                     # the finding's premise: the alias was rewritten
    api = Api(snapshot(scope={"run_id": RUN, "project": None}))
    api.details[RUN] = detail(run=card(data_policy="redacted", project_id="crm-name"))
    api.plans[RUN] = harness.plan_view(ir=ir)
    view = lab(api, f"/run/{RUN}", size=SMALL)
    shown(view, ".run-tables a")
    assert [one.get_attribute("href") for one in view.page.locator(".run-tables a").all()] == [
        f"#/artifact/crm-name/sha256/{SHA}"]
    assert view.texts(".run-tables a") == [column_alias("email")]
    view.page.locator(".run-tables a").first.click()
    view.at(f"#/artifact/crm-name/sha256/{SHA}")
    view.clean(f"/api/artifacts/crm-name/sha256/{SHA}")


def test_under_local_only_run_links_its_outputs_by_alias_and_names_the_withheld_inputs(lab):
    """Under local_only the plan's ir is withheld (so no input is linked, M7 §4) and OutputRef.sha256 is withheld: a finished
    step's table is linked by its alias, which is never withheld; a running step's is not."""
    api = Api(snapshot(scope={"run_id": RUN, "project": None}))
    api.details[RUN] = detail(run=card(data_policy="local_only"), steps=produced(None), withheld=["steps[*].outputs[*].sha256"])
    api.plans[RUN] = harness.plan_view(ir=None, withheld=["digest", "ir", "steps[*].outputs[*].sha256"])
    view = lab(api, f"/run/{RUN}", size=SMALL)
    shown(view, ".run-tables [data-code=withheld]")
    assert [one.get_attribute("href") for one in view.page.locator(".run-tables a").all()] == [
        f"#/artifact/demo-proj/{RUN}/data.clean/clean"]
    assert "open them on the PC" in view.text(".run-tables [data-code=withheld]")
    view.clean()


@pytest.mark.parametrize("case", ["loading", "empty", "no-plan", "error", "expired"])
def test_every_state_of_runs_tables(lab, case):
    """Loading (a skeleton in Tables while the plan is read; the rest of the overview shows), empty ("No tables yet"), no
    plan yet (no plan read), error (the plan read refused: its problem panel and retry in Tables) and expired."""
    api = Api(snapshot(scope={"run_id": RUN, "project": None}))
    api.details[RUN] = detail(current_revision=None) if case == "no-plan" else detail()
    api.plans[RUN] = {"loading": "hold", "error": (500, "internal", "the plan read hit an error"),
                      "expired": (401, "expired", "The session has ended.")}.get(case, harness.plan_view())
    view = lab(api, f"/run/{RUN}", size=SMALL)
    page = view.page
    if case == "loading":
        view.until(lambda: page.locator(".run-tables .skel").count() > 0, "the tables' skeleton")
        assert "passed 3" in view.text(".run-facts")
        api.take(view, f"/api/runs/{RUN}/plan").fulfill(status=200, content_type="application/json",
                                                         body=json.dumps(harness.plan_view(SALES)))
        view.until(lambda: page.locator(".run-tables a").count() == 1, "the input's link")
        view.clean()
    elif case in ("empty", "no-plan"):
        shown(view, ".run-tables .empty")
        assert view.text(".run-tables .empty") == "No tables yet"
        assert ((f"/api/runs/{RUN}/plan", {}) in api.seen) == (case == "empty")
        view.clean()
    elif case == "error":
        shown(view, ".run-tables [data-panel=problem]")
        assert page.get_attribute(".run-tables [data-panel=problem]", "data-code") == "internal"
        assert "passed 3" in view.text(".run-facts")
        api.plans[RUN] = harness.plan_view(SALES)
        page.locator(".run-tables").get_by_role("button", name="Try again").click()
        view.until(lambda: page.locator(".run-tables a").count() == 1, "the retried read")
        view.clean(f"/api/runs/{RUN}/plan")
    else:
        view.until(lambda: page.locator("[data-panel=expired]").count() == 1, "the expired panel")
        view.clean(f"/api/runs/{RUN}/plan")


def test_runs_stage_takes_no_occlusion_from_home_and_zooms_like_homes(lab, telegram_stub, telegram_init_data):
    """Section 30.3's 6.5 as amended (the owner's phone, 2026-11-25): the page's one scene keeps the last occlusion, so
    Run sends its own, setOcclusion(0, 0), after Home sent its sheet's height; the engine then fits the building to the
    whole mini stage. Run's stage has Home's zoom control (a group "Zoom": Zoom in, Zoom out and Reset zoom, 44 px, top
    right, the kit's icons) stepping by 1.5 about the centre; a ctrlKey wheel (a trackpad pinch) zooms about the
    cursor and is prevented, a plain wheel is left to the page (test_a_plain_wheel_over_runs_stage_scrolls_the_page); two
    fingers zoom about their midpoint and never change the route; above 1x one finger pans. The client's vertical swipes
    are off while the stage is mounted and on again once it is left."""
    api = Api(snapshot(scope={"run_id": RUN, "project": None}), harness.home())
    api.details[RUN] = detail(run=card(status="completed", status_label="completed"))
    view = lab(api, "", size=harness.PHONE, sdk=telegram_stub(telegram_init_data, version="7.7"), touch=True)
    view.ready()
    page = view.page
    view.until(lambda: any(bottom > 0 for bottom, _ in view.calls("setOcclusion")), "Home's sheet as the occlusion")
    view.go(f"/run/{RUN}")
    shown(view, ".run-page")
    view.until(lambda: view.calls("setOcclusion")[-1:] == [[0, 0]], "Run's own occlusion: none")
    swipes = lambda: [c[0] for c in view.get("window.__sdk.calls") if c[0].endswith("VerticalSwipes")]  # noqa: E731
    assert swipes()[-1:] == ["disableVerticalSwipes"]
    group = page.get_by_role("group", name="Zoom")
    view.until(lambda: group.is_visible(), "the zoom control")
    stage = page.locator(".run-mini .lab-stage").bounding_box()
    box = page.locator(".run-mini .lab-canvas").bounding_box()
    buttons = [group.get_by_role("button", name=n, exact=True) for n in ("Zoom in", "Zoom out", "Reset zoom")]
    boxes = [b.bounding_box() for b in buttons]
    assert all(b["width"] >= 44 and b["height"] >= 44 for b in boxes), boxes
    assert all(b["x"] > stage["x"] + stage["width"] / 2 and b["x"] + b["width"] <= stage["x"] + stage["width"] + 0.5
               and stage["y"] <= b["y"] < stage["y"] + stage["height"] / 2 for b in boxes), (boxes, stage)
    assert page.locator(".run-mini .zoom-btn svg").count() == 3
    centre = [pytest.approx(box["width"] / 2), pytest.approx(box["height"] / 2)]
    buttons[0].click()
    assert view.calls("setZoom")[-1] == [1.5, *centre]
    harness.set_scale(view, 3)
    buttons[1].click()
    assert view.calls("setZoom")[-1] == [2, *centre]
    buttons[2].click()
    assert view.calls("setZoom")[-1] == [1, *centre]
    harness.set_scale(view, 1)
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.evaluate("() => addEventListener('wheel', (e) => { (window.__wheel ??= []).push(e.defaultPrevented); })")
    page.mouse.move(x - 50, y + 20)
    page.keyboard.down("Control")
    page.mouse.wheel(0, -100)
    page.keyboard.up("Control")
    view.until(lambda: view.get("window.__wheel?.length ?? 0") == 1, "the wheel")
    assert view.calls("setZoom")[-1] == [pytest.approx(math.exp(0.2)), pytest.approx(x - 50 - box["x"], abs=1),
                                         pytest.approx(y + 20 - box["y"], abs=1)]
    assert view.get("window.__wheel") == [True]
    harness.set_scale(view, 1)
    harness.touch(page, [(x - 40, y), (x + 40, y)], [(x - 80, y), (x + 80, y)])
    last = view.calls("setZoom")[-1]
    assert last == [pytest.approx(2, abs=0.01), pytest.approx(x - box["x"], abs=1), pytest.approx(y - box["y"], abs=1)]
    harness.set_scale(view, 1)
    harness.touch(page, [(x - 80, y), (x + 80, y)], [(x - 20, y), (x + 20, y)])   # closed at 1x: still no stop up
    page.wait_for_timeout(150)
    assert view.hash == f"#/run/{RUN}"
    harness.set_scale(view, 2)
    page.evaluate("() => { window.__scene.calls.length = 0; }")
    harness.touch(page, [(x, y)], [(x, y - 30)])
    pans = view.calls("panBy")
    assert pans and sum(dx for dx, _ in pans) == pytest.approx(0) and sum(dy for _, dy in pans) == pytest.approx(-30)
    harness.set_scale(view, 1)
    page.evaluate("() => { window.__scene.calls.length = 0; }")
    harness.touch(page, [(x, y)], [(x, y - 30)])
    assert view.calls("panBy") == []                                        # at 1x nothing is a pan
    view.go("/runs")
    view.until(lambda: swipes()[-1:] == ["enableVerticalSwipes"], "vertical swipes on again")
    view.clean()


def test_a_plain_wheel_over_runs_stage_scrolls_the_page(lab):
    """Run's mini stage is a band at the top of a page that scrolls: a plain wheel over it is not prevented and scrolls
    the page, with no zoom; only a ctrlKey wheel zooms there (section 30.3's 6.5 as amended)."""
    api = Api(snapshot(scope={"run_id": RUN, "project": None}), harness.home())
    api.details[RUN] = detail(run=card(status="completed", status_label="completed"))
    view = lab(api, f"/run/{RUN}", size=(1280, 420))
    page = view.page
    shown(view, ".run-page")
    view.until(lambda: page.get_by_role("group", name="Zoom").is_visible(), "the zoom control")
    assert view.get("document.documentElement.scrollHeight > innerHeight")
    box = page.locator(".run-mini .lab-stage").bounding_box()
    page.evaluate("() => { window.__scene.calls.length = 0; "
                  "addEventListener('wheel', (e) => { (window.__wheel ??= []).push(e.defaultPrevented); }); }")
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.wheel(0, 120)
    view.until(lambda: view.get("scrollY") > 0, "the page scrolled")
    assert view.get("window.__wheel") == [False] and view.calls("setZoom") == []
    view.clean()
