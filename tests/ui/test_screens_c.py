"""Projects, Cookbooks, Engines, Ops and Settings in a real browser: `views/projects.js`, `cookbooks.js`, `engines.js`, `ops.js`,
`settings.js` (docs/contracts/M7.md sections 3.2, 3.5, 6.3 and M7-5c's acceptance).

The harness is tests/ui/test_home.py's (`make_lab`, `Api`): the console over fakes with the real static files and CSP. `Fake` adds
the routes these screens read and write through `page.route` (`/api/projects[/{slug}]`, `/api/cookbooks[/{id}[/compile_preview]]`,
`/api/engines`, `/api/ops`, `/api/settings`, `/api/commands/{id}`, and `/api/me` with `local` switchable), each fixture validated
by its model. The backend routes are stubs on this base (M7-2b), so these tests are the screens' only exercise of them. Every
write is recorded with its Idempotency-Key. A screenshot of each screen at each size and theme is written under `DSA_SHOTS` when
it is set (the test's tmp_path otherwise)."""

from __future__ import annotations

import json
import re
from collections import Counter, deque
from typing import Any
from urllib.parse import unquote, urlsplit

import pytest

pytest.importorskip("playwright")

from playwright.sync_api import Route  # noqa: E402

from ds_agents.api.models import (  # noqa: E402
    CommandView,
    CompilePreviewOut,
    CookbookDetail,
    CookbookList,
    EnginesView,
    OpsView,
    ProjectDetail,
    ProjectList,
    SettingsView,
)
from tests.ui import test_home as harness  # noqa: E402
from tests.ui.conftest import axe, load_axe  # noqa: E402

pytestmark = pytest.mark.ui

PHONE, SMALL, WIDE = (390, 844), (360, 640), harness.WIDE
WIDTHS = "[document.documentElement.scrollWidth, document.documentElement.clientWidth]"
MODULES = ("projects", "cookbooks", "engines", "ops", "settings")
PATHS = ("/api/projects", "/api/cookbooks", "/api/engines", "/api/ops", "/api/settings", "/api/commands", "/api/me")
Refusal = harness.Refusal


def project_card(slug: str = "sales-2026", **changes: Any) -> dict[str, Any]:
    base = {
        "project_id": slug,
        "title": "Sales 2026",
        "goal": "Monthly sales questions",
        "data_policy": "cloud_ok",
        "created_at": "2026-11-18T09:00:00Z",
        "runs": 1,
        "last_run_at": "2026-11-18T09:05:00Z",
        "default": True,
    }
    return {**base, **changes}


def projects(*cards: dict[str, Any]) -> dict[str, Any]:
    return ProjectList.model_validate({"projects": list(cards)}).model_dump(mode="json")


def project_detail(**card_changes: Any) -> dict[str, Any]:
    card = project_card(**card_changes)
    run = harness.card(project_id=card["project_id"], title="Is the mean of A different from B")
    return ProjectDetail.model_validate(
        {"project": card, "runs": [run], "published_path": f"projects/{card['project_id']}"}
    ).model_dump(mode="json")


def cookbooks(*cards: dict[str, Any]) -> dict[str, Any]:
    return CookbookList.model_validate({"cookbooks": list(cards)}).model_dump(mode="json")


def cook(cid: str = "stats.hypothesis_test", **changes: Any) -> dict[str, Any]:
    base = {
        "cookbook_id": cid,
        "title": "Hypothesis test",
        "area": cid.split(".")[0],
        "version": "1.2.0",
        "status": "stable",
        "tier_min": "T1",
    }
    return {**base, **changes}


def cookbook_detail(**changes: Any) -> dict[str, Any]:
    base = {
        "card": cook(),
        "params": [
            {"name": "alpha", "type": "float", "default": 0.05},
            {"name": "paired", "type": "bool"},
            {"name": "metric", "type": "str", "default": "conversion"},
        ],
        "steps": [{"id": "analyst.test", "kind": "agent_task"}, {"id": "reporter.write", "kind": "agent_task"}],
        "body_html": "<h2>When to use it</h2><p>Two groups, one metric.</p>",
    }
    return CookbookDetail.model_validate({**base, **changes}).model_dump(mode="json")


def preview(**changes: Any) -> dict[str, Any]:
    step = {
        "step_id": "analyst.test",
        "title": "Welch's t-test",
        "kind": "agent_task",
        "agent": "analyst",
        "desk": None,
        "skills": [],
        "inputs": [],
        "engine": None,
        "depends_on": [],
        "depth": 0,
        "side_effect_max": "L1",
        "gated": False,
        "state": "pending",
        "started_at": None,
        "finished_at": None,
        "usd": 0.0,
        "degradation": None,
        "outputs": [],
        "attempt": None,
    }
    base = {"status": "compiled", "digest": "ab" * 32, "steps": [step], "messages": []}
    return CompilePreviewOut.model_validate({**base, **changes}).model_dump(mode="json")


def engines(**changes: Any) -> dict[str, Any]:
    base = {
        "profile": "default",
        "profiles": ["default", "local"],
        "roles": {"analyst": "strong", "judge": "cheap"},
        "tiers": {"cheap": ["haiku"], "strong": ["sonnet", "opus"]},
        "warnings": ["the judge shares a provider with the analyst"],
    }
    return EnginesView.model_validate({**base, **changes}).model_dump(mode="json")


def ops(**changes: Any) -> dict[str, Any]:
    base = {
        "at": "2026-11-18T09:05:00Z",
        "health": [
            {"name": "orchestrator", "state": "up", "age_s": 3.5, "detail": ""},
            {"name": "api", "state": "up", "age_s": 1.0, "detail": "live_polling:ios=37"},
            {"name": "probe:noetrix", "state": "absent", "age_s": None, "detail": ""},
        ],
        "commands_new": 1,
        "commands_oldest_s": 0.4,
        "outbox_pending": 0,
        "outbox_failed": 0,
        "outbox_oldest_s": None,
        "runs_active": 1,
        "steps_running": 2,
    }
    return OpsView.model_validate({**base, **changes}).model_dump(mode="json")


STORED = {
    "console.appearance": {
        "mode": "pinned",
        "light": "lab-day",
        "dark": "lab-night",
        "pinned": "lab-night",
        "studio_quality": "auto",
    },
    "budget.daily_usd": 5,
    "budget.monthly_usd": 100,
    "questions.timeout_s": 3600,
    "method_choice.timeout_s": 1800,
    "deviation.timeout_s": 1800,
    "check_gate.timeout_s": 900,
    "projects.default": "sales-2026",
    "gates.auto_approve": {"max_usd": 0.1, "max_level": "L1", "confirmatory": False, "report_auto_window_s": 0},
}
RESTART = ["gates.auto_approve", "questions.timeout_s", "method_choice.timeout_s", "deviation.timeout_s", "check_gate.timeout_s"]


def settings(**values: Any) -> dict[str, Any]:
    return SettingsView.model_validate({"values": {**STORED, **values}, "applies_at_restart": RESTART}).model_dump(mode="json")


def done(message: str = "applies now") -> dict[str, Any]:
    return {"status": "done", "result": {"ok": True, "code": "applied", "message": message, "run_id": None, "candidates": []}}


CONFLICT = {
    "status": "rejected",
    "result": {"ok": False, "code": "conflict", "message": "changed since you looked: reload", "run_id": None, "candidates": []},
}


class Fake(harness.Api):
    """The reads and writes of the five screens, scripted. `over[path]` is a refusal or "hold" for a read of that path."""

    def __init__(self) -> None:
        super().__init__()
        self.local = True
        self.list = projects(
            project_card(),
            project_card(
                "secret-hr", title="HR files", goal="", data_policy="local_only", default=False, runs=0, last_run_at=None
            ),
        )
        self.details: dict[str, Any] = {
            "sales-2026": project_detail(),
            "secret-hr": project_detail(project_id="secret-hr", title="HR files", data_policy="local_only", default=False),
        }
        self.books = cookbooks(
            cook(),
            cook("stats.regression", title="Regression", status="draft", tier_min="T2"),
            cook("ml.classifier", title="Classifier", area="ml"),
        )
        self.book = cookbook_detail()
        self.preview = preview()
        self.engines = engines()
        self.ops = ops()
        self.ops_plan: deque[Any] = deque()
        self.settings = settings()
        self.over: dict[str, Refusal | str] = {}
        self.writes: list[tuple[str, str, dict[str, Any], str | None]] = []
        self.write_plan: deque[Refusal | None] = deque()
        self.commands: deque[dict[str, Any]] = deque()
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.gets: Counter[str] = Counter()

    def __call__(self, route: Route) -> None:
        request = route.request
        path = unquote(urlsplit(request.url).path)
        if path == "/api/me":
            if self.local:
                route.fallback()
                return
            body = route.fetch().json()
            route.fulfill(status=200, content_type="application/json", body=json.dumps({**body, "local": False}))
            return
        if request.method == "GET":
            self.gets[path] += 1
        if path.startswith("/api/commands/"):
            command = self.commands.popleft() if self.commands else done()
            harness._json(
                route,
                CommandView.model_validate(
                    {
                        "id": 7,
                        "kind": "set_project",
                        "run_id": None,
                        "created_at": "2026-11-18T09:00:00Z",
                        "done_at": "2026-11-18T09:00:01Z",
                        **command,
                    }
                ).model_dump(mode="json"),
            )
        elif request.method == "PUT":
            self.writes.append((request.method, path, request.post_data_json, request.headers.get("idempotency-key")))
            refusal = self.write_plan.popleft() if self.write_plan else None
            if refusal:
                harness._refuse(route, refusal)
            else:
                route.fulfill(
                    status=202,
                    content_type="application/json",
                    body=json.dumps(
                        {"command_id": 7, "kind": "set_setting" if path == "/api/settings" else "set_project", "run_id": None}
                    ),
                )
        elif request.method == "POST":
            self.posts.append((path, request.post_data_json))
            self._answer(route, self.over.get(path), self.preview)
        elif path == "/api/projects":
            self._answer(route, self.over.get(path), self.list)
        elif path.startswith("/api/projects/"):
            found = self.details.get(path.rsplit("/", 1)[1], (404, "not_found", "no such project"))
            self._answer(route, found if isinstance(found, (tuple, str)) else self.over.get(path), found)
        elif path == "/api/cookbooks":
            self._answer(route, self.over.get(path), self.books)
        elif path.startswith("/api/cookbooks/"):
            self._answer(route, self.over.get(path), self.book)
        elif path == "/api/engines":
            self._answer(route, self.over.get(path), self.engines)
        elif path == "/api/ops":
            plan = self.ops_plan.popleft() if self.ops_plan else None
            self._answer(route, plan if isinstance(plan, (tuple, str)) else self.over.get(path), plan or self.ops)
        elif path == "/api/settings":
            self._answer(route, self.over.get(path), self.settings)
        else:
            super().__call__(route)


@pytest.fixture
def lab(chromium, console, local_init_data, monkeypatch):
    monkeypatch.setattr(harness, "OWN", (*harness.OWN, *MODULES))
    monkeypatch.setattr(harness, "_faked", lambda path: path.startswith(PATHS))
    yield from harness.make_lab(chromium, console, local_init_data)


def open_at(lab, api: Fake, route: str, ready: str = "#view .runs-page, #view .settings-page, #view [data-panel]", **options):
    view = lab(api, route, **options)
    view.until(lambda: view.page.locator(ready).count() >= 1, f"the screen at {route}")
    return view


def no_scroll(view, width: int) -> None:
    scroll, client = view.get(WIDTHS)
    assert client == width and scroll <= client, (scroll, client)


def settled(view, api: Fake, writes: int) -> None:
    view.until(lambda: len(api.writes) >= writes, f"{writes} write(s)")


# --- every screen at each size and theme ---------

SCREENS = {
    "projects": ("/projects", "Projects"),
    "project": ("/project/sales-2026", "Sales 2026"),
    "cookbooks": ("/cookbooks", "Cookbooks"),
    "cookbook": ("/cookbook/stats.hypothesis_test", "Hypothesis test"),
    "engines": ("/engines", "Engines"),
    "ops": ("/ops", "Ops"),
    "settings": ("/settings", "Settings"),
}
MAIN = {
    "projects": "New project",
    "project": "New run in project",
    "cookbooks": None,
    "cookbook": "Compile preview",
    "engines": None,
    "ops": None,
    "settings": "Save",
}


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
@pytest.mark.parametrize("size", [PHONE, SMALL, WIDE], ids=["390x844", "360x640", "1280x800"])
@pytest.mark.parametrize("screen", list(SCREENS))
def test_each_screen_at_each_size_and_theme(lab, tmp_path, screen, size, theme):
    """Every screen paints its h1, shows its one MainButton (or none), never scrolls sideways and breaks no CSP rule."""
    route, title = SCREENS[screen]
    api = Fake()
    view = open_at(lab, api, route, size=size, theme=theme)
    page = view.page
    assert view.text("#view h1").strip() == title
    want = MAIN[screen]
    if want:
        assert view.text("#main-action") == want
    else:
        assert page.locator("#main-action").count() == 0
    assert page.locator("#view [data-panel]").count() == 0
    no_scroll(view, size[0])
    page.screenshot(path=str(harness.shots(tmp_path) / f"{screen}-{theme}-{size[0]}x{size[1]}.png"), full_page=True)
    view.clean()


@pytest.mark.parametrize("screen", list(SCREENS))
def test_every_screen_passes_axe_on_the_phone_in_both_lab_themes(lab, screen):
    route, _ = SCREENS[screen]
    api = Fake()
    for theme in ("lab-night", "lab-day"):
        view = open_at(lab, api, route, size=PHONE, theme=theme)
        load_axe(view.page, view.page.url.split("/#")[0])
        found = axe(view.page)
        assert found["violations"] == [], (screen, theme, found["violations"])


@pytest.mark.parametrize("screen", ["projects", "cookbooks", "engines", "ops", "settings", "project", "cookbook"])
def test_a_refused_read_is_the_problem_panel_with_a_retry_that_reads_again(lab, screen):
    route, _ = SCREENS[screen]
    api = Fake()
    api.over = {
        p: (503, "unavailable", "the database is down")
        for p in (
            "/api/projects",
            "/api/cookbooks",
            "/api/cookbooks/stats.hypothesis_test",
            "/api/engines",
            "/api/ops",
            "/api/settings",
            "/api/projects/sales-2026",
        )
    }
    api.details["sales-2026"] = (503, "unavailable", "the database is down")
    view = open_at(lab, api, route)
    panel = view.page.locator("#view [data-panel=problem]")
    assert panel.get_attribute("data-code") == "unavailable" and "the database is down" in panel.text_content()
    api.over.clear()
    api.details["sales-2026"] = project_detail()
    view.page.get_by_role("button", name="Try again").click()
    view.until(
        lambda: view.page.locator("#view h1").count() == 1 and view.page.locator("#view [data-panel]").count() == 0,
        "the screen after the retry",
    )
    view.clean("projects", "cookbooks", "engines", "ops", "settings", "sales-2026", "stats.hypothesis_test")


def test_the_screens_show_the_skeleton_while_the_read_is_held(lab):
    api = Fake()
    api.over = {"/api/ops": "hold"}
    view = lab(api, "/ops")
    view.until(lambda: any(urlsplit(r.request.url).path == "/api/ops" for r in api.held), "the held read")
    assert view.page.locator("#view .skel").count() >= 1 and view.page.locator("#view").get_attribute("aria-busy") == "true"
    api.take(view, "/api/ops").fulfill(status=200, content_type="application/json", body=json.dumps(api.ops))
    view.until(lambda: view.page.locator("#view h1").count() == 1, "Ops")


def test_a_401_is_the_expired_panel(lab):
    api = Fake()
    api.over = {"/api/engines": (401, "expired", "the session ended")}
    view = open_at(lab, api, "/engines", ready="#view [data-panel=expired]")
    assert view.page.locator("[data-panel=expired]").count() == 1


# --- Projects ---------------------------------------------------------------------------------------------------------------


def test_the_project_list_rows_link_through_route_href_and_show_what_a_project_is(lab):
    api = Fake()
    api.list = projects(
        project_card(title="<img src=x onerror=alert(1)>"),
        project_card("odd-one", title="Odd", default=False, data_policy="redacted"),
    )
    view = open_at(lab, api, "/projects")
    rows = view.page.locator("#view a.run-row")
    assert rows.count() == 2
    assert rows.nth(0).get_attribute("href") == "#/project/sales-2026"
    assert rows.nth(1).get_attribute("href") == "#/project/odd-one"
    assert "<img" in rows.nth(0).text_content() and view.page.locator("#view img").count() == 0
    assert "default" in rows.nth(0).text_content() and "1 run" in rows.nth(0).text_content()
    assert "redacted" in rows.nth(1).text_content()
    rows.nth(1).click()
    view.at("#/project/odd-one")


def test_an_empty_project_list_says_so_and_still_offers_a_new_project(lab):
    api = Fake()
    api.list = projects()
    view = open_at(lab, api, "/projects")
    assert view.text(".empty") == "No projects yet" and view.text("#main-action") == "New project"


def test_a_new_project_is_one_put_with_one_key_and_the_list_is_read_again(lab):
    api = Fake()
    view = open_at(lab, api, "/projects")
    page = view.page
    page.locator("#main-action").click()
    page.get_by_label("Project id").fill("Bad Id")
    page.get_by_label("Title").fill("Churn")
    page.get_by_role("button", name="Save").click()
    assert "a-z, 0-9" in view.text("dialog .err:not([hidden])") and api.writes == []
    page.get_by_label("Project id").fill("churn-2026")
    page.get_by_label("Goal").fill("Why customers leave")
    page.get_by_label("Data policy").select_option("redacted")
    page.get_by_role("button", name="Save").click()
    settled(view, api, 1)
    method, path, body, key = api.writes[0]
    assert (method, path) == ("PUT", "/api/projects/churn-2026")
    assert body == {"title": "Churn", "goal": "Why customers leave", "data_policy": "redacted"}
    assert re.fullmatch(r"[A-Za-z0-9_-]{16,64}", key)
    view.until(lambda: api.gets["/api/projects"] == 2 and page.locator("dialog").count() == 0, "the list read again")
    view.clean()


def test_the_project_page_lists_its_runs_and_the_main_button_starts_a_run_in_it(lab):
    api = Fake()
    view = open_at(lab, api, "/project/sales-2026")
    page = view.page
    assert "projects/sales-2026" in page.locator("#view").text_content()
    assert view.texts("#view .runlist .run-t") == ["Is the mean of A different from B"]
    assert page.locator("#view .runlist a.run-row").get_attribute("href") == f"#/run/{harness.RUN}"
    page.locator("#main-action").click()
    view.at("#/new?project=sales-2026")


def test_a_project_without_runs_and_a_missing_project_are_named(lab):
    api = Fake()
    api.details["secret-hr"] = {**project_detail(project_id="secret-hr", data_policy="local_only"), "runs": []}
    view = open_at(lab, api, "/project/secret-hr")
    assert view.text(".empty") == "No runs in this project yet"
    view = open_at(lab, api, "/project/nowhere")
    assert view.page.locator("[data-panel=problem]").get_attribute("data-code") == "not_found"


def test_a_tightening_is_one_put_of_the_changed_field_without_asking(lab):
    api = Fake()
    view = open_at(lab, api, "/project/sales-2026")
    page = view.page
    page.get_by_role("button", name="Edit").click()
    page.get_by_label("Data policy").select_option("local_only")
    page.get_by_role("button", name="Save").click()
    settled(view, api, 1)
    assert api.writes[0][1:3] == ("/api/projects/sales-2026", {"data_policy": "local_only"})
    view.until(lambda: page.locator("dialog").count() == 0, "the dialog closed")
    view.until(lambda: api.gets["/api/projects/sales-2026"] == 2, "the project read again")


def test_off_the_pc_a_looser_policy_cannot_be_chosen_and_says_where_to_loosen_it(lab):
    api = Fake()
    api.local = False
    view = open_at(lab, api, "/project/secret-hr")
    page = view.page
    page.get_by_role("button", name="Edit").click()
    off = "e => e.disabled"
    assert page.locator("dialog option[value=cloud_ok]").evaluate(off) and page.locator("dialog option[value=redacted]").evaluate(
        off
    )
    assert not page.locator("dialog option[value=local_only]").evaluate(off)
    assert "loosen it in the console on the PC" in page.locator("dialog").text_content()
    assert api.writes == []


def test_on_the_pc_a_looser_policy_asks_first_and_cancel_sends_nothing(lab):
    api = Fake()
    view = open_at(lab, api, "/project/secret-hr")
    page = view.page
    page.get_by_role("button", name="Edit").click()
    page.get_by_label("Data policy").select_option("cloud_ok")
    page.get_by_role("button", name="Save").click()
    assert "Loosen the data policy?" in page.locator("dialog[open]").text_content() and api.writes == []
    page.get_by_role("button", name="Cancel").click()
    assert api.writes == []
    page.get_by_role("button", name="Edit").click()
    page.get_by_label("Data policy").select_option("cloud_ok")
    page.get_by_role("button", name="Save").click()
    page.get_by_role("button", name="Loosen and save").click()
    settled(view, api, 1)
    assert api.writes[0][1:3] == ("/api/projects/secret-hr", {"data_policy": "cloud_ok"})


def test_a_conflict_says_changed_since_you_looked_and_reloads_the_project(lab):
    api = Fake()
    view = open_at(lab, api, "/project/sales-2026")
    page = view.page
    api.commands.append(CONFLICT)
    page.get_by_role("button", name="Edit").click()
    page.get_by_label("Title").fill("Sales 2027")
    page.get_by_role("button", name="Save").click()
    view.until(
        lambda: "changed since you looked: reload" in " ".join(page.locator(".toast").all_text_contents()), "the conflict toast"
    )
    view.until(lambda: api.gets["/api/projects/sales-2026"] == 2, "the reload")


def test_an_http_policy_refusal_is_shown_in_the_dialog_s_place_as_a_toast(lab):
    api = Fake()
    view = open_at(lab, api, "/project/sales-2026")
    page = view.page
    api.write_plan.append((403, "policy", "loosen it in the console on the PC"))
    page.get_by_role("button", name="Edit").click()
    page.get_by_label("Title").fill("Sales 2027")
    page.get_by_role("button", name="Save").click()
    view.until(
        lambda: "loosen it in the console on the PC" in " ".join(page.locator(".toast").all_text_contents()), "the refusal"
    )


# --- Cookbooks ---------------------------------------------------------------------------------------------------------------


def test_the_cookbook_list_is_grouped_by_area_and_marks_a_draft(lab):
    api = Fake()
    view = open_at(lab, api, "/cookbooks")
    page = view.page
    assert view.texts("#view .cb-area h2") == ["ml", "stats"]
    assert page.locator('#view a.run-row[href="#/cookbook/stats.regression"]').count() == 1
    draft = page.locator("#view a.run-row", has_text="Regression").locator(".status")
    assert draft.text_content() == "draft" and draft.get_attribute("data-s") == "warning"
    api.books = cookbooks()
    view = open_at(lab, api, "/cookbooks")
    assert view.text(".empty") == "No cookbooks are mounted"


def test_a_cookbook_shows_its_tables_and_its_body_and_compiles_a_preview_with_the_typed_values(lab):
    api = Fake()
    view = open_at(lab, api, "/cookbook/stats.hypothesis_test")
    page = view.page
    assert view.texts("#view .tw caption") == ["Parameters", "Steps"]
    assert page.locator("#view .cb-body h2").text_content() == "When to use it"
    assert page.get_by_label("Parameter alpha").input_value() == "0.05"
    page.get_by_label("Parameter alpha").fill("0.01")
    page.get_by_label("Parameter paired").select_option("true")
    page.get_by_label("Tier").select_option("T2")
    page.locator("#main-action").click()
    view.until(lambda: page.locator("#view .cb-result").count() == 1, "the preview")
    assert api.posts == [
        (
            "/api/cookbooks/stats.hypothesis_test/compile_preview",
            {"params": {"alpha": 0.01, "paired": True, "metric": "conversion"}, "tier": "T2"},
        )
    ]
    assert page.locator(".cb-result .status").text_content() == "Compiled" and "abababababab" in view.text(".cb-result")
    assert "Welch's t-test" in view.text(".cb-result .tw")


@pytest.mark.parametrize(("status", "tone"), [("needs_answers", "warning"), ("invalid", "critical")])
def test_a_preview_that_does_not_compile_names_why(lab, status, tone):
    api = Fake()
    api.preview = preview(status=status, digest=None, steps=[], messages=["alpha is required"])
    view = open_at(lab, api, "/cookbook/stats.hypothesis_test")
    view.page.locator("#main-action").click()
    view.until(lambda: view.page.locator("#view .cb-result").count() == 1, "the preview")
    assert view.page.locator(".cb-result .status").get_attribute("data-s") == tone
    assert view.text(".cb-result [data-name=message]") == "alpha is required" and "no steps" in view.text(".cb-result .empty")


def test_a_blank_parameter_is_left_out_a_wrong_one_sends_nothing_and_a_refusal_retries(lab):
    api = Fake()
    view = open_at(lab, api, "/cookbook/stats.hypothesis_test")
    page = view.page
    page.get_by_label("Parameter metric").fill("")
    page.locator("#main-action").click()
    view.until(lambda: len(api.posts) == 1, "the post")
    assert api.posts[0][1]["params"] == {"alpha": 0.05}
    api.over["/api/cookbooks/stats.hypothesis_test/compile_preview"] = (503, "unavailable", "the compiler is down")
    page.locator("#main-action").click()
    view.until(lambda: page.locator(".cb-out [data-panel=problem]").count() == 1, "the panel")
    api.over.clear()
    page.get_by_role("button", name="Try again").click()
    view.until(lambda: page.locator("#view .cb-result").count() == 1, "the retry")
    view.clean("compile_preview")


# --- Engines -----------------------------------------------------------------------------------------------------------------


def test_engines_is_read_only_with_the_reason_and_names_its_warnings(lab):
    api = Fake()
    view = open_at(lab, api, "/engines")
    page = view.page
    assert "Read-only" in view.text("[data-name=read-only]") and "control panel" in view.text("[data-name=read-only]")
    assert view.text("[data-name=warning]") == "the judge shares a provider with the analyst"
    assert "default (active)" in view.text(".chip[aria-current=true]")
    assert [li.text_content() for li in page.locator("#view tbody tr", has_text="strong").locator("li").all()] == [
        "sonnet",
        "opus",
    ]
    assert page.locator("#view button, #view input, #view select, #view textarea, #main-action").count() == 0


def test_engines_with_nothing_configured_says_so(lab):
    api = Fake()
    api.engines = engines(tiers={}, roles={}, warnings=[])
    view = open_at(lab, api, "/engines")
    assert view.texts("#view .named-state") == ["No tiers are configured", "No roles are bound"]


# --- Ops ---------------------------------------------------------------------------------------------------------------------


def test_ops_shows_its_numbers_states_by_shape_and_word_and_names_what_degrades(lab):
    api = Fake()
    api.ops = ops(
        outbox_failed=2,
        health=[
            {"name": "orchestrator", "state": "down", "age_s": 400.0, "detail": "no heartbeat"},
            {"name": "api", "state": "up", "age_s": 1.0, "detail": "live_polling:ios=37,live_polling:cloud=2"},
            {"name": "probe:noetrix", "state": "absent", "age_s": None, "detail": ""},
        ],
    )
    view = open_at(lab, api, "/ops")
    page = view.page
    kpis = view.texts("#view .kpi")
    assert any("Active runs" in k and "1" in k for k in kpis) and any("Commands waiting" in k and "oldest 0 s" in k for k in kpis)
    assert any("Outbox failed" in k and "2" in k for k in kpis)
    assert view.text("[data-name=down]") == "orchestrator is down: no heartbeat"
    assert "2 outbox rows failed" in view.text("[data-name=outbox]")
    assert view.texts("[data-name=polling]") == [
        "Live updates fell back to polling (ios: 37)",
        "Live updates fell back to polling (cloud: 2)",
    ]
    states = {r.get_attribute("data-name"): r.locator(".status") for r in page.locator("#view .health li").all()}
    assert [(k, s.text_content(), s.get_attribute("data-s")) for k, s in states.items()] == [
        ("orchestrator", "down", "critical"),
        ("api", "up", "good"),
        ("probe:noetrix", "absent", "idle"),
    ]
    assert page.locator("#main-action").count() == 0


def test_ops_with_no_health_is_named_and_a_failed_refresh_keeps_the_last_answer(lab):
    api = Fake()
    view = open_at(lab, api, "/ops", clock=True)
    page = view.page
    assert page.locator("#view .health li").count() == 3
    api.ops_plan.append((503, "unavailable", "the database is down"))
    page.clock.run_for(16000)
    view.until(lambda: page.locator("[data-name=stale]").count() == 1, "the stale strip")
    assert "the database is down" in view.text("[data-name=stale]") and page.locator("#view .health li").count() == 3
    api.ops = ops(health=[])
    page.clock.run_for(16000)
    view.until(lambda: page.locator("#view .named-state[data-code=empty]").count() == 1, "the empty health")
    assert page.locator("[data-name=stale]").count() == 0


def test_ops_stops_reading_when_the_screen_is_left(lab):
    api = Fake()
    view = open_at(lab, api, "/ops", clock=True)
    page = view.page
    view.go("/engines")
    view.until(lambda: page.locator("#view .engines-page").count() == 1, "Engines")
    before = api.gets["/api/ops"]
    page.clock.run_for(40000)
    assert api.gets["/api/ops"] == before


# --- Settings ----------------------------------------------------------------------------------------------------------------


def test_settings_names_which_keys_apply_at_the_next_start(lab):
    api = Fake()
    view = open_at(lab, api, "/settings")
    page = view.page
    badges = {
        r.get_attribute("data-key"): r.locator(".set-l .status").text_content() for r in page.locator("#view .set-row").all()
    }
    assert {k for k, v in badges.items() if v == "applies at the next start"} == set(RESTART)
    assert {k for k, v in badges.items() if v == "applies now"} == {
        "console.appearance",
        "budget.daily_usd",
        "budget.monthly_usd",
        "projects.default",
    }
    assert page.get_by_label("Daily budget (USD)").input_value() == "5"
    assert page.get_by_label("Default project").input_value() == "sales-2026"
    assert page.locator("#main-action").is_disabled()


def test_a_tightening_saves_one_put_per_changed_key_each_with_its_own_key(lab):
    api = Fake()
    view = open_at(lab, api, "/settings")
    page = view.page
    page.get_by_label("Daily budget (USD)").fill("3")
    page.get_by_label("Deviation timeout (seconds)").fill("3600")
    page.get_by_label("Studio quality").select_option("low")
    assert page.locator("#main-action").is_enabled()
    page.locator("#main-action").click()
    settled(view, api, 3)
    assert [(w[1], w[2]["key"]) for w in api.writes] == [
        ("/api/settings", "console.appearance"),
        ("/api/settings", "budget.daily_usd"),
        ("/api/settings", "deviation.timeout_s"),
    ]
    assert api.writes[1][2]["value"] == 3 and api.writes[2][2]["value"] == 3600
    assert api.writes[0][2]["value"]["studio_quality"] == "low" and api.writes[0][2]["value"]["pinned"] == "lab-night"
    assert len({w[3] for w in api.writes}) == 3 and all(re.fullmatch(r"[A-Za-z0-9_-]{16,64}", w[3]) for w in api.writes)
    assert page.locator("dialog").count() == 0
    view.until(lambda: page.locator("[data-name=saved]").count() == 1, "the saved note")
    assert api.gets["/api/settings"] == 2


def test_saving_appearance_applies_it_at_once(lab):
    api = Fake()
    view = open_at(lab, api, "/settings", theme="lab-night")
    page = view.page
    page.get_by_label("Appearance mode").select_option("follow_telegram")
    page.get_by_label("Pinned theme").select_option("")
    page.locator("#main-action").click()
    settled(view, api, 1)
    assert api.writes[0][2]["value"]["mode"] == "follow_telegram" and api.writes[0][2]["value"]["pinned"] is None
    view.until(lambda: len(api.writes) == 1 and page.locator("[data-name=saved]").count() == 1, "saved")
    assert page.evaluate("() => document.documentElement.dataset.theme") in ("lab-night", "lab-day")


def test_off_the_pc_a_loosening_is_refused_with_the_words_and_save_stays_off(lab):
    api = Fake()
    api.local = False
    view = open_at(lab, api, "/settings")
    page = view.page
    assert "loosen it in the console on the PC" in view.text("[data-name=not-local]")
    assert page.get_by_label("Auto-approve policy (JSON)").evaluate("e => e.readOnly")
    page.get_by_label("Daily budget (USD)").fill("9")
    assert page.locator("#main-action").is_disabled()
    assert "loosen it in the console on the PC" in view.text('[data-key="budget.daily_usd"] [data-name=note]')
    page.get_by_label("Monthly budget (USD)").fill("50")  # a lower cap is fine, but the daily one still blocks
    assert page.locator("#main-action").is_disabled()
    page.get_by_label("Daily budget (USD)").fill("4")
    assert page.locator("#main-action").is_enabled()
    page.get_by_label("Deviation timeout (seconds)").fill("60")
    assert page.locator("#main-action").is_disabled()
    assert api.writes == []


def test_off_the_pc_a_looser_default_project_is_refused_and_a_tighter_one_is_not(lab):
    api = Fake()
    api.local = False
    api.settings = settings(**{"projects.default": "secret-hr"})
    view = open_at(lab, api, "/settings")
    page = view.page
    page.get_by_label("Default project").select_option("sales-2026")
    assert page.locator("#main-action").is_disabled()
    api.settings = settings()
    view = open_at(lab, api, "/settings")
    view.page.get_by_label("Default project").select_option("secret-hr")
    assert view.page.locator("#main-action").is_enabled()


def test_on_the_pc_a_loosening_asks_first_naming_each_change_and_cancel_sends_nothing(lab):
    api = Fake()
    view = open_at(lab, api, "/settings")
    page = view.page
    page.get_by_label("Daily budget (USD)").fill("9")
    page.get_by_label("Questions timeout (seconds)").fill("60")
    page.get_by_label("Monthly budget (USD)").fill("50")  # a tightening in the same save
    assert "you will be asked to confirm" in view.text('[data-key="budget.daily_usd"] [data-name=note]')
    page.locator("#main-action").click()
    dialog = page.locator("dialog[open]")
    assert "Loosen a limit?" in dialog.text_content()
    assert view.texts("dialog .gate-objects li") == ["budget.daily_usd: 5 to 9", "questions.timeout_s: 3600 to 60"]
    assert api.writes == []
    page.get_by_role("button", name="Cancel").click()
    assert api.writes == []
    page.locator("#main-action").click()
    page.get_by_role("button", name="Loosen and save").click()
    settled(view, api, 3)
    assert [w[2]["key"] for w in api.writes] == ["budget.daily_usd", "budget.monthly_usd", "questions.timeout_s"]


def test_any_change_of_the_auto_approve_policy_is_a_loosening_and_bad_json_blocks_save(lab):
    api = Fake()
    view = open_at(lab, api, "/settings")
    page = view.page
    box = page.get_by_label("Auto-approve policy (JSON)")
    box.fill("{not json")
    assert (
        "Not valid JSON" in view.text('[data-key="gates.auto_approve"] [data-name=note]')
        and page.locator("#main-action").is_disabled()
    )
    box.fill(json.dumps({**STORED["gates.auto_approve"], "max_usd": 0.05}))
    page.locator("#main-action").click()
    assert "Loosen a limit?" in page.locator("dialog[open]").text_content()
    page.get_by_role("button", name="Loosen and save").click()
    settled(view, api, 1)
    assert api.writes[0][2] == {"key": "gates.auto_approve", "value": {**STORED["gates.auto_approve"], "max_usd": 0.05}}


@pytest.mark.parametrize("how", ["command", "http"])
def test_a_conflict_says_changed_since_you_looked_reload_and_reloads(lab, how):
    api = Fake()
    view = open_at(lab, api, "/settings")
    page = view.page
    if how == "command":
        api.commands.append(CONFLICT)
    else:
        api.write_plan.append((409, "conflict", "the key was used for another body"))
    page.get_by_label("Daily budget (USD)").fill("3")
    page.locator("#main-action").click()
    view.until(
        lambda: "changed since you looked: reload" in " ".join(page.locator(".toast").all_text_contents()), "the conflict toast"
    )
    view.until(lambda: api.gets["/api/settings"] == 2, "the reload")
    view.until(lambda: page.get_by_label("Daily budget (USD)").input_value() == "5", "the stored value back")


def test_a_policy_refusal_and_a_pending_command_are_named_and_keep_the_form(lab):
    api = Fake()
    view = open_at(lab, api, "/settings")
    page = view.page
    api.write_plan.append((403, "policy", "loosen it in the console on the PC"))
    page.get_by_label("Daily budget (USD)").fill("3")
    page.locator("#main-action").click()
    view.until(
        lambda: "loosen it in the console on the PC" in " ".join(page.locator(".toast").all_text_contents()), "the refusal"
    )
    assert page.get_by_label("Daily budget (USD)").input_value() == "3" and api.gets["/api/settings"] == 1
    api.commands.extend([{"status": "new", "result": None}] * 12)
    page.locator("#main-action").click()
    view.until(lambda: "not applied it yet" in " ".join(page.locator(".toast").all_text_contents()), "the pending note")
    assert len(api.writes) == 2 and api.writes[0][3] == api.writes[1][3]


def test_a_retry_of_the_same_change_keeps_its_idempotency_key(lab):
    api = Fake()
    view = open_at(lab, api, "/settings")
    page = view.page
    api.write_plan.append((503, "unavailable", "the database is down"))
    page.get_by_label("Daily budget (USD)").fill("3")
    page.locator("#main-action").click()
    view.until(
        lambda: len(api.writes) == 1 and "the database is down" in " ".join(page.locator(".toast").all_text_contents()),
        "the failure",
    )
    page.locator("#main-action").click()
    settled(view, api, 2)
    assert api.writes[0][3] == api.writes[1][3]


def test_settings_after_a_conflict_the_same_change_gets_a_new_key(lab):
    api = Fake()
    view = open_at(lab, api, "/settings")
    page = view.page
    api.commands.append(CONFLICT)
    page.get_by_label("Daily budget (USD)").fill("3")
    page.locator("#main-action").click()
    view.until(lambda: api.gets["/api/settings"] == 2, "the reload")
    view.until(lambda: page.get_by_label("Daily budget (USD)").input_value() == "5", "reloaded")
    page.get_by_label("Daily budget (USD)").fill("3")
    page.locator("#main-action").click()
    settled(view, api, 2)
    # the real api replays a reused key (section 3.1 step 1): the rejected command again, forever
    assert api.writes[0][3] != api.writes[1][3], "the retry after a conflict reuses the rejected command's key"


def test_settings_a_partly_failed_save_does_not_resend_the_applied_key(lab):
    api = Fake()
    view = open_at(lab, api, "/settings")
    page = view.page
    api.write_plan.extend([None, (503, "unavailable", "the database is down")])
    page.get_by_label("Daily budget (USD)").fill("3")
    page.get_by_label("Deviation timeout (seconds)").fill("3600")
    page.locator("#main-action").click()
    settled(view, api, 2)
    view.until(lambda: "the database is down" in " ".join(page.locator(".toast").all_text_contents()), "the failure")
    view.until(lambda: api.gets["/api/settings"] == 2, "the reload that drops the applied change")
    page.get_by_label("Deviation timeout (seconds)").fill("3600")
    page.locator("#main-action").click()
    settled(view, api, 3)
    keys = [w[2]["key"] for w in api.writes]
    assert keys == ["budget.daily_usd", "deviation.timeout_s", "deviation.timeout_s"], f"the applied change is sent again: {keys}"


def test_projects_a_retry_reuses_the_idempotency_key(lab):
    api = Fake()
    view = open_at(lab, api, "/project/sales-2026")
    page = view.page
    api.write_plan.append((503, "unavailable", "the database is down"))
    page.get_by_role("button", name="Edit").click()
    page.get_by_label("Title").fill("Sales 2027")
    page.get_by_role("button", name="Save").click()
    view.until(lambda: "the database is down" in " ".join(page.locator(".toast").all_text_contents()), "the failure")
    page.get_by_role("button", name="Save").click()
    settled(view, api, 2)
    assert api.writes[0][3] == api.writes[1][3], "a retry of the same edit sends a new Idempotency-Key"


def test_projects_a_double_tap_on_save_sends_one_write(lab):
    api = Fake()
    view = open_at(lab, api, "/project/sales-2026")
    page = view.page
    page.get_by_role("button", name="Edit").click()
    page.get_by_label("Title").fill("Sales 2027")
    page.get_by_role("button", name="Save").dblclick()
    settled(view, api, 1)
    page.wait_for_timeout(1500)
    assert len(api.writes) == 1, [(w[1], w[3]) for w in api.writes]


def test_projects_edit_button_is_44_px_both_ways(lab):
    api = Fake()
    view = open_at(lab, api, "/project/sales-2026", size=(390, 844))
    box = view.page.get_by_role("button", name="Edit").bounding_box()
    assert box["width"] >= 44 and box["height"] >= 44, box
