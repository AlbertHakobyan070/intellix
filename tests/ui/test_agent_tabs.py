"""The agent card's two tabs, Status and Talk (`studio/ui/cards.js`'s mountAgentCard; the owner's request of 2026-11-20 as
the lead ruled it: both tabs from what the api already serves, no new route and no new command kind), on the real Home.

Status is S4's card (CONSOLE_DESIGN.md sections 5.1 and 6) and its Recent events: of the last 200 events of each of the
agent's runs (`GET /api/runs/{run}/events`, docs/contracts/M7.md section 5.2), those of its activities' steps, newest
first. Talk is what the owner can do about the agent today: Review gate (`#/run/:id/gate/:gid`, as the MainButton does:
the card approves nothing), Answer questions (`RunDetail.waiting`'s batch), and per run Cancel run (`POST .../cancel`
with `CancelIn`, after the kit's dialog) or Continue run (`POST .../continue`, only for a cancelled run whose latest
`run.cancelled` is resumable: M7.md section 8.4 and lifecycle.py's resume).

The harness is tests/ui/test_home.py's (the console over fakes, the real static files and CSP, Home's reads scripted),
with `TalkApi` adding the run's events, its writes and their refusals."""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

import pytest

pytest.importorskip("playwright")

from ds_agents.api.models import Accepted, EventView  # noqa: E402
from tests.ui import test_home as harness  # noqa: E402
from tests.ui import test_studio_ui as ui  # noqa: E402
from tests.ui.conftest import axe, load_axe  # noqa: E402

pytestmark = pytest.mark.ui

Api, home, snapshot, presence, served = harness.Api, harness.home, harness.snapshot, harness.presence, ui.served
RUN, OTHER, GATE, WIDE = harness.RUN, ui.OTHER, harness.GATE, harness.WIDE
TALL = (390, 844)
BATCH = "qbatch_01JAAAAAAAAAAAAAAAAAAAAAAA"
CARD = ".stop-card [data-card=agent]"
TABS = """() => [...document.querySelectorAll('.stop-card [role=tablist] [role=tab]')].map((t) => {
  const pane = document.getElementById(t.getAttribute('aria-controls'));
  return [t.textContent, t.getAttribute('aria-selected'), t.tabIndex, pane.getAttribute('role'),
          pane.getAttribute('aria-labelledby') === t.id, pane.hidden];
})"""
# CONSOLE_DESIGN.md section 8: every shown link and button of the card is at least 44 px (the hidden tab's are 0 x 0)
SMALL = """() => [...document.querySelectorAll('.stop-card a, .stop-card button')].filter((e) => e.checkVisibility())
  .filter((e) => { const r = e.getBoundingClientRect(); return r.width < 44 || r.height < 44; }).map((e) => e.textContent)"""
FOCUSED = "() => document.activeElement.dataset.tab ?? document.activeElement.getAttribute('role')"


@pytest.fixture
def lab(chromium, console, local_init_data):
    yield from harness.make_lab(chromium, console, local_init_data)


class TalkApi(Api):
    """Api, plus `/api/runs/{run}/events` from `events` (or `event_refusal`), and the two writes: each POST is kept in
    `posts` as (path, Idempotency-Key, JSON body or None) and answered 202 `Accepted`, or `post_refusal`."""

    def __init__(self, snap: dict[str, Any], home_view: dict[str, Any] | None = None) -> None:
        super().__init__(snap, home_view if home_view is not None else home())
        self.posts: list[tuple[str, str | None, Any]] = []
        self.post_refusal: harness.Refusal | None = None
        self.event_refusal: harness.Refusal | None = None

    def __call__(self, route: Any) -> None:
        request = route.request
        path = urlsplit(request.url).path
        if request.method == "POST":
            self.seen.append((path, {}))
            body = request.post_data_json if request.post_data else None
            self.posts.append((path, request.headers.get("idempotency-key"), body))
            if self.post_refusal:
                harness._refuse(route, self.post_refusal)
                return
            kind = path.rsplit("/", 1)[1]
            body = Accepted(command_id=len(self.posts), kind=kind, run_id=path.split("/")[3]).model_dump(mode="json")
            route.fulfill(status=202, content_type="application/json", body=json.dumps(body))
        elif path.endswith("/events") and self.event_refusal:
            self.seen.append((path, {}))
            harness._refuse(route, self.event_refusal)
        else:
            super().__call__(route)


def event(seq: int, kind: str, step_id: str | None, summary: str, **changes: Any) -> dict[str, Any]:
    base = {"id": 1000 + seq, "seq": seq, "ts": f"2026-11-18T09:00:{seq:02d}Z", "kind": kind, "step_id": step_id,
            "attempt": 1 if step_id else None, "call_seq": None, "actor": "orchestrator", "level": "info", "summary": summary,
            "data": {}, "cost": None}
    return EventView.model_validate({**base, **changes}).model_dump(mode="json")


def busy() -> TalkApi:
    """two_concurrent_runs' analyst (ui.busy_analyst: stats.describe in run A, working, and in run B, thinking), with each
    run's events: its own steps' and another agent's, and one summary withheld."""
    api = TalkApi(ui.busy_analyst())
    api.events[RUN] = [event(1, "run.created", None, "run created"), event(2, "step.started", "stats.describe", "started"),
                       event(3, "step.started", "data.load", "another agent's step"),
                       event(4, "step.progress", "stats.describe", "fold 3 of 5"),
                       event(6, "llm.call", "stats.describe", "", data={}, withheld=["summary", "data"])]
    api.events[OTHER] = [event(5, "step.started", "stats.describe", "started in B")]
    return api


RECENT = [{"ts": "09:00:06", "tag": "A", "kind": "llm.call", "summary": "withheld"},
          {"ts": "09:00:05", "tag": "B", "kind": "step.started", "summary": "started in B"},
          {"ts": "09:00:04", "tag": "A", "kind": "step.progress", "summary": "fold 3 of 5"},
          {"ts": "09:00:02", "tag": "A", "kind": "step.started", "summary": "started"}]


def with_status(snap: dict[str, Any], status: str) -> dict[str, Any]:
    return served({**snap, "runs": [{**run, "status": status} if run["run_id"] == RUN else run for run in snap["runs"]]})


def open_card(lab, api: TalkApi, agent: str = "analyst", size: tuple[int, int] = WIDE, **options: Any):
    view = lab(api, f"/studio/agent/{agent}", size=size, **options)
    view.ready()
    ui.card_ready(view, "agent")
    return view


def talk(view) -> None:
    view.page.locator(".stop-card [role=tab][data-kind=talk]").click()
    view.until(lambda: view.page.locator(".stop-card [data-pane=talk] p.meta").count() > 0, "the Talk tab")


def runs_rows(view) -> list[str]:
    return view.texts(".stop-card [data-part=runs] > li")


# --- the two tabs ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("size", [TALL, WIDE], ids=["390x844", "1280x800"])
def test_status_and_talk_at_the_phone_and_the_desktop(lab, size):
    """A tablist of Status and Talk (roles, aria-selected, aria-controls and aria-labelledby, one tab stop), Status first:
    S4's card as it was and its Recent events (the agent's steps' events of both its runs, newest first; another
    agent's step and the run's own events left out; a withheld summary says so). Talk: each of its runs with its status
    and Cancel run, nothing waiting, and the one planned line; no button for what is not built. Every control is 44 px,
    every number names its served field."""
    api = busy()
    view = open_card(lab, api, size=size)
    page = view.page
    if size == TALL:
        page.locator(".sheet-handle").click()                                  # half: the card is in the sheet
        page.locator(".sheet-handle").click()                                  # full
    assert page.evaluate(TABS) == [["Status", "true", 0, "tabpanel", True, False], ["Talk", "false", -1, "tabpanel", True, True]]
    assert page.evaluate(ui.FIELDS, ".stop-card [data-part=head]") == [{"state": "working", "since": "since 09:00:06"}]
    assert page.evaluate(ui.HREFS, ".stop-card [data-part=actions] a") == [
        ["step", f"#/run/{RUN}/step/stats.describe"], ["floor", "#/studio/floor/bench"]]
    view.until(lambda: page.evaluate(ui.FIELDS, ".stop-card [data-part=events] li") == RECENT, "the recent events")
    assert view.text(".stop-card [data-part=events] h2") == "Recent events"
    assert page.evaluate(SMALL) == [] and page.evaluate(harness.UNTITLED) == []
    talk(view)
    assert page.evaluate(TABS) == [["Status", "false", -1, "tabpanel", True, True], ["Talk", "true", 0, "tabpanel", True, False]]
    assert runs_rows(view) == ["Run A · running Cancel run A", "Run B · running Cancel run B"]
    assert view.texts(".stop-card [data-pane=talk] p.meta") == [
        "Nothing of this agent waits for you.", "Asking, steering or pausing an agent mid-run is planned; it is not built yet."]
    assert view.texts(".stop-card [data-pane=talk] button") == ["Cancel run A", "Cancel run B"]
    assert page.locator(".stop-card [data-pane=talk] a").count() == 0
    assert page.evaluate(SMALL) == [] and page.evaluate(harness.UNTITLED) == []
    assert not re.search(r"(?i)\b(fork|steer|pause|ask|chat|compact)\b", " ".join(view.texts(".stop-card button")))
    view.clean()


def test_recent_events_are_read_again_when_the_activity_note_moves_and_say_when_they_were_read(lab):
    """Recent events are read when an activity's run, step, state, attempt or note, or a run's status, changes: a new
    note on the same step (the activity's own line in the same tab) brings its event in. The list says the instant of
    its read (the session's database clock), since an event that changes none of these does not read it again."""
    api = busy()
    view = open_card(lab, api)
    page = view.page
    view.until(lambda: page.evaluate(ui.FIELDS, ".stop-card [data-part=events] li") == RECENT, "the recent events")
    assert re.fullmatch(r"as of \d\d:\d\d:\d\d", view.text(".stop-card [data-part=events] [data-f=asof]"))
    api.events[RUN].append(event(8, "step.progress", "stats.describe", "fold 4 of 5"))
    snap = api.snapshot
    first, *rest = presence(snap, "analyst")["activities"]
    ui.push(view, harness.delta(30, "2026-11-18T09:00:50Z",
                                presence=presence(snap, "analyst", activities=[{**first, "note": "fold 4 of 5"}, *rest])))
    view.until(lambda: page.evaluate(ui.FIELDS, ".stop-card [data-part=events] li")[0]["summary"] == "fold 4 of 5",
               "the new event")
    view.clean()


def test_the_keys_move_between_the_tabs_and_home_keeps_its_own(lab):
    """The WAI tabs pattern: ArrowRight and ArrowLeft (wrapping), Home and End select and focus a tab; Tab leaves the
    tablist for the open panel (one tab stop). Home's own arrow keys do not act on them (its agent focus is unchanged).
    The tab picked is kept for the page load, across stops and agents, and not after a reload."""
    view = open_card(lab, busy())
    page = view.page
    focus_line = view.text(".agent-focus")
    page.locator(".stop-card [role=tab][data-kind=status]").focus()
    for key, want in [("ArrowRight", "talk"), ("ArrowRight", "status"), ("ArrowLeft", "talk"), ("Home", "status"),
                      ("End", "talk"), ("ArrowLeft", "status")]:
        page.keyboard.press(key)
        assert page.evaluate(FOCUSED) == want, key
        assert page.evaluate(TABS)[["status", "talk"].index(want)][1] == "true", key
    assert view.text(".agent-focus") == focus_line and view.hash == "#/studio/agent/analyst"
    page.keyboard.press("Tab")
    assert page.evaluate(FOCUSED) == "tabpanel"
    assert page.evaluate("() => document.activeElement.dataset.pane") == "status"
    talk(view)
    view.go("/studio/floor/bench")
    ui.card_ready(view, "floor")
    view.go("/studio/agent/critic")
    ui.card_ready(view, "agent")
    assert [row[1] for row in page.evaluate(TABS)] == ["false", "true"]
    view.clean()
    again = open_card(lab, busy())                                             # another page load: Status again
    assert [row[1] for row in again.page.evaluate(TABS)] == ["true", "false"]
    again.clean()


# --- Talk: the gate, the questions, cancel and continue -------------------------------------------------------------------


def test_talk_links_the_agents_gate_and_its_question_batch_and_decides_nothing(lab):
    """The planner waiting on its plan gate: Review gate deep-links to #/run/:id/gate/:gid (routeHref), as the MainButton
    does. Waiting on questions (no gate): Answer questions links the batch of that run in Home's live HomeView.waiting
    (as Home's waiting card matches it), with no RunDetail read, and switching tabs reads no events again. Neither tab
    has a control that decides anything."""
    view = open_card(lab, TalkApi(snapshot("t2_ab_test", 0)), "planner")
    page = view.page
    talk(view)
    assert page.evaluate(ui.HREFS, ".stop-card [data-part=open] a") == [["gate", f"#/run/{RUN}/gate/{GATE}"]]
    assert view.texts(".stop-card [data-part=open] a") == ["Review gate"]
    page.locator(".stop-card [data-part=open] a").click()
    view.until(lambda: view.get("document.querySelector('[data-view=gate]')?.dataset.params ?? null") is not None, "the gate")
    assert json.loads(view.get("document.querySelector('[data-view=gate]').dataset.params")) == {"id": RUN, "gid": GATE}
    view.clean()

    batch = harness.item(object="questions", id=BATCH, gate_kind=None, title="Which metric?")
    api = TalkApi(harness.asking(), home(waiting=(batch,)))
    asked = open_card(lab, api, "planner")
    reads = lambda: sum(path.endswith("/events") for path, _ in api.seen)  # noqa: E731
    asked.until(lambda: reads() > 0, "the tails read")
    talk(asked)
    asked.until(lambda: asked.page.locator(".stop-card [data-part=open] a").count() == 1, "the questions link")
    assert asked.page.evaluate(ui.HREFS, ".stop-card [data-part=open] a") == [["questions", f"#/run/{RUN}/gate/{BATCH}"]]
    assert asked.texts(".stop-card [data-part=open] a") == ["Answer questions"]
    before = reads()
    for tab in ["status", "talk", "status", "talk"]:
        asked.page.locator(f".stop-card [role=tab][data-kind={tab}]").click()
    asked.until(lambda: asked.page.locator(".stop-card [data-part=open] a").count() == 1, "the questions link again")
    assert reads() == before and not any(path == f"/api/runs/{RUN}" for path, _ in api.seen)
    asked.clean()


def test_cancel_asks_in_the_kits_dialog_first_and_posts_cancel_in(lab):
    """Cancel run opens the kit's modal dialog (never window.confirm), named by its heading, drain checked. Keep running
    and Escape (also from a button, where Home's Escape would leave the stop) post nothing; confirming posts CancelIn with
    the mode chosen and a fresh Idempotency-Key, and says it was sent."""
    api = busy()
    view = open_card(lab, api, init=("window.confirm = () => { window.__confirmed = true; return true; };",))
    page = view.page
    talk(view)
    dialog = page.locator(".stop-card dialog")

    def ask() -> None:
        page.locator(".stop-card [data-kind=cancel] >> nth=0").click()
        view.until(lambda: dialog.count() == 1 and dialog.evaluate("(d) => d.open && d.matches(':modal')"), "the dialog")
        assert dialog.evaluate("(d) => document.getElementById(d.getAttribute('aria-labelledby')).textContent") == "Cancel run A?"
        assert page.evaluate("() => document.querySelector('dialog input[value=drain]').checked") is True
        assert dialog.evaluate("(d) => [d.querySelector('legend').textContent, d.querySelector('fieldset').title]") == [
            "How to stop", "CancelIn.mode"]                                    # the field's name in its title only

    ask()
    page.locator("dialog [data-kind=keep]").click()
    view.until(lambda: dialog.count() == 0, "the dialog closed")
    ask()
    page.locator("dialog [data-kind=keep]").focus()
    page.keyboard.press("Escape")
    view.until(lambda: dialog.count() == 0, "the dialog closed by Escape")
    assert view.hash == "#/studio/agent/analyst" and api.posts == []
    ask()
    page.locator("dialog input[value=now]").check()
    page.locator("dialog [data-kind=confirm]").click()
    view.until(lambda: len(api.posts) == 1, "the cancel")
    ask()
    page.locator("dialog [data-kind=confirm]").click()
    view.until(lambda: len(api.posts) == 2, "the second cancel")
    assert [(path, body) for path, _, body in api.posts] == [(f"/api/runs/{RUN}/cancel", {"mode": "now"}),
                                                              (f"/api/runs/{RUN}/cancel", {"mode": "drain"})]
    keys = [key for _, key, _ in api.posts]
    assert all(re.fullmatch(r"[0-9a-f]{32}", key or "") for key in keys) and keys[0] != keys[1]
    view.until(lambda: "Cancel sent" in " ".join(view.texts(".toasts .toast")), "the toast")
    assert view.get("window.__confirmed ?? null") is None
    view.clean()


CONTINUE = {  # run A's RunChip.status, its run.cancelled event's data (None: no such event) and withheld -> Talk's run A row
    "resumable": ("cancelled", {"status": "cancelled", "reason": "by_owner", "resumable": True}, [], "Continue run A"),
    "not_resumable": ("cancelled", {"status": "cancelled", "reason": "plan_rejected", "resumable": False}, [], None),
    "withheld": ("cancelled", {}, ["summary", "data"], None),
    "completed": ("completed", None, [], None),
    "draining": ("draining", None, [], "Cancel run A"),
    "paused": ("paused", None, [], "Cancel run A"),
}


@pytest.mark.parametrize("case", sorted(CONTINUE))
def test_continue_shows_only_for_a_cancelled_run_whose_cancel_is_resumable(lab, case):
    """M7.md section 8.4 and lifecycle.py's resume: continue is valid for a run `cancelled` whose latest `run.cancelled`
    event has `resumable` true; under local_only that data is withheld, so it is not shown. Cancel shows while the run's
    status is not completed, failed or cancelled. Continue posts no body, with a fresh key."""
    status, data, withheld, control = CONTINUE[case]
    api = busy()
    api.snapshot = with_status(api.snapshot, status)
    if data is not None:
        api.events[RUN].append(event(7, "run.cancelled", None, "" if withheld else "cancelled", data=data, withheld=withheld))
    view = open_card(lab, api)
    view.until(lambda: view.page.locator(".stop-card [data-part=events] li").count() == len(RECENT), "the tails read")
    talk(view)
    assert runs_rows(view)[0] == f"Run A · {status}" + (f" {control}" if control else "")
    if control == "Continue run A":
        view.page.locator(".stop-card [data-kind=continue]").click()
        view.until(lambda: len(api.posts) == 1, "the continue")
        path, key, body = api.posts[0]
        assert (path, body) == (f"/api/runs/{RUN}/continue", None) and re.fullmatch(r"[0-9a-f]{32}", key or "")
    view.clean()


def test_an_agent_with_no_run_says_so_on_both_tabs(lab):
    """No run in scope: Status says it has no recent events, Talk that there is nothing to review, answer, cancel or
    continue; no link, no button but the tabs, and no run read."""
    api = TalkApi(harness.quiet())
    view = open_card(lab, api)
    view.until(lambda: view.text(".stop-card [data-part=events] p") == "No recent events of its steps", "Status")
    talk(view)
    said = view.texts(".stop-card [data-pane=talk] p.meta")[0]
    assert said == "No run in scope: nothing to review, answer, cancel or continue."
    assert view.page.locator(".stop-card [data-pane=talk] a, .stop-card [data-pane=talk] button").count() == 0
    assert not any(path.startswith("/api/runs") for path, _ in api.seen)
    view.clean()


# --- errors ------------------------------------------------------------------------------------------------------------------


def test_a_refused_read_and_a_refused_write_are_the_problem_panel_under_the_pages_h1(lab):
    """A refused events read is views/common.js's problem panel in Recent events, an h2 under the page's h1, whose Try
    again reads again. A refused cancel is the panel on Talk; its Try again sends the same action with the same key."""
    api = busy()
    api.event_refusal = (503, "unavailable", "the events are not served")
    view = open_card(lab, api)
    page = view.page
    panel = ".stop-card [data-part=events] [data-panel=problem]"
    view.until(lambda: page.locator(panel).count() == 1, "the read's problem panel")
    assert page.evaluate(f"() => document.querySelector('{panel} h2') !== null && document.querySelectorAll('h1').length") == 1
    assert "the events are not served" in view.text(panel)
    api.event_refusal = None
    page.locator(f"{panel} button").click()
    view.until(lambda: page.evaluate(ui.FIELDS, ".stop-card [data-part=events] li") == RECENT, "the events after Try again")

    api.post_refusal = (409, "conflict", "already decided or closed: reload")
    talk(view)
    page.locator(".stop-card [data-kind=cancel] >> nth=0").click()
    page.locator("dialog [data-kind=confirm]").click()
    sent = ".stop-card [data-part=problem] [data-panel=problem]"
    view.until(lambda: page.locator(sent).count() == 1, "the write's problem panel")
    assert view.text(f"{sent} h2").startswith("Conflict") and "already decided or closed: reload" in view.text(sent)
    api.post_refusal = None
    page.locator(f"{sent} button").click()
    view.until(lambda: len(api.posts) == 2 and page.locator(sent).count() == 0, "the retried cancel")
    assert api.posts[0] == api.posts[1] == (f"/api/runs/{RUN}/cancel", api.posts[0][1], {"mode": "drain"})
    view.clean("/events", "/cancel")


# --- axe ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
@pytest.mark.parametrize("tab", ["status", "talk"])
@pytest.mark.parametrize("size", [TALL, WIDE], ids=["390x844", "1280x800"])
def test_axe_is_clean_on_the_agent_stop_with_each_tab_open(lab, console, theme, tab, size):
    """axe-core 4.14.0 (tests/ui/conftest.py), WCAG 2.x A and AA and best practices, over the agent stop with each tab
    open, in both lab themes: no violation on the console's markup. S3's scene nodes (under [data-studio]) are package
    L1's and are left out."""
    view = open_card(lab, busy(), size=size, theme=theme)
    page = view.page
    view.until(lambda: page.locator(".stop-card [data-part=events] li").count() == len(RECENT), "the recent events")
    if tab == "talk":
        talk(view)
    load_axe(page, console.local)
    found = axe(page)
    console_only = [{**v, "nodes": [n for n in v["nodes"] if not n["scene"]]} for v in found["violations"]]
    assert [v for v in console_only if v["nodes"]] == []
    view.clean()
