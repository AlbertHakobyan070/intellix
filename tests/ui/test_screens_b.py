"""Gate, Artifact and Evidence in a real browser: `views/gate.js`, `artifact.js` and `evidence.js` (docs/contracts/M7.md
sections 3.2, 3.3, 4, 6.3 and M7-5b's acceptance).

The harness is tests/ui/test_home.py's (`make_lab`, `Api`, the fixtures): the console over fakes with the real static files and
CSP. `Fake` adds the routes these screens read and write through `page.route`: `/api/gates/{id}` (GET and POST),
`/api/commands/{id}`,
`/api/artifacts/{ref}` (with `/preview`, `/download` and `/send`) and `/api/evidence/{ref}`, each fixture validated by its model
(`GateView`, `QuestionBatchView`, `ArtifactView`, `TablePreview`, `EvidenceView`). Every write is recorded with its
Idempotency-Key. A screenshot of each screen is written under `DSA_SHOTS` when it is set (the test's tmp_path otherwise)."""

from __future__ import annotations

import json
import re
from collections import deque
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote, urlsplit

import pytest

pytest.importorskip("playwright")

from playwright.sync_api import Route  # noqa: E402

from ds_agents.api.models import ArtifactView, EvidenceView, GateView, QuestionBatchView, TablePreview  # noqa: E402
from ds_agents.render.data_card import data_card  # noqa: E402
from tests.ui import test_home as harness  # noqa: E402

pytestmark = pytest.mark.ui

RUN, GATE, SMALL, PHONE, WIDE = harness.RUN, harness.GATE, harness.SMALL, (390, 844), harness.WIDE
BATCH = "b_01JAAAAAAAAAAAAAAAAAAAAAAA"
TAG, NEW_TAG = "b" * 64, "c" * 64
REF = f"demo-proj/{RUN}/analyst.test/result"
SHA = "a" * 64
WIDTHS = "[document.documentElement.scrollWidth, document.documentElement.clientWidth]"
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)
SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="60"><style>rect{fill:#c33}</style>'
    '<rect width="120" height="60" style="stroke:#000;stroke-width:4"/></svg>'
)

BODIES: dict[str, dict[str, Any]] = {
    "plan": {
        "kind": "plan",
        "budget_usd": 0.5,
        "cookbooks": ["stats.hypothesis_test"],
        "critic_notes": ["Alpha is not corrected."],
        "critic_status": "revise",
        "diff": ["alpha: 0.05 -> 0.01"],
        "eta_p80_s": 300.0,
        "eta_s": 120.0,
        "eta_source": "prior",
        "side_effects": ["L3: writes the summary table to the warehouse"],
        "preregistration": {
            "primary_metric": "conversion",
            "alpha": 0.05,
            "multiplicity": "holm",
            "stop_rule": "fixed_horizon",
            "baselines": [],
            "guardrails": ["latency"],
            "exploratory_allowed": True,
            "hypotheses": [{"id": "H1", "claim": "The new button converts better", "family": "primary", "sided": "one_greater"}],
        },
        "steps": [
            {"id": "analyst.test", "level": "L1", "title": "Welch's t-test", "usd": 0.04, "eta_s": 120.0},
            {"id": "reporter.write", "level": "L3", "title": "Write the report to the warehouse", "usd": 0.2, "eta_s": None},
        ],
    },
    "approve_l2": {"kind": "approve_l2", "target": "api.example.com", "purpose": "Fetch the price list", "usd": 0.02},
    "approve_l3": {
        "kind": "approve_l3",
        "writes": [
            {"target": "warehouse.sales_summary", "rows": 1200, "files": None},
            {"target": "reports/q3", "rows": None, "files": 2},
        ],
    },
    "confirm_l4": {
        "kind": "confirm_l4",
        "objects": ["table prod.orders (drop)", "bucket exports (empty)", "role analyst (revoke)"],
    },
    "deviation": {
        "kind": "deviation",
        "locked": {"alpha": 0.05},
        "proposed": {"alpha": 0.1},
        "reason": "Too few rows",
        "field": "alpha",
        "proposed_withheld": False,
        "locked_withheld": False,
    },
    "method_choice": {
        "kind": "method_choice",
        "default_option": "welch",
        "options": [
            {"id": "welch", "label": "Welch t-test", "why_not": ""},
            {"id": "mwu", "label": "Mann-Whitney U", "why_not": "needs a rank assumption"},
        ],
    },
    "report": {"kind": "report", "preview": "Conversion rose 3.1%.", "cut_numbers": ["4.2% (no source)"], "conflicts": []},
    "review": {
        "kind": "review",
        "outputs": [{"name": "result", "alias": f"art://{REF}", "sha256": SHA}],
        "findings": ["fig.readable failed"],
    },
    "phase": {"kind": "phase", "summary": "Data is cleaned", "next_phase": "Modelling"},
    "argus_plan": {"kind": "argus_plan", "topics": ["uplift modelling"]},
}
PRIMARY = {
    "plan": "Approve plan",
    "approve_l2": "Approve action",
    "approve_l3": "Approve action",
    "confirm_l4": "Confirm",
    "deviation": "Approve deviation",
    "method_choice": "Choose method",
    "report": "Approve report",
    "review": "Approve",
    "phase": "Continue",
    "argus_plan": "Approve plan",
}


def gate(kind: str = "plan", **changes: Any) -> dict[str, Any]:
    body = changes.pop("body", BODIES[kind])
    default = "choose_default" if kind == "method_choice" else "reject" if kind == "confirm_l4" else "approve"
    base = {
        "gate_id": GATE,
        "run_id": RUN,
        "kind": kind,
        "status": "open",
        "hidden": False,
        "payload": {
            "kind": kind,
            "title": f"The {kind} gate",
            "prompt": "Approve this?",
            "revision": 1,
            "run_id": RUN,
            "step_id": None,
            "body": body,
        },
        "payload_sha256": TAG,
        "default_action": default,
        "deadline_at": None,
        "created_at": "2026-11-18T09:00:00Z",
        "decided_by": None,
        "decided_at": None,
        "withheld": [],
    }
    return GateView.model_validate({**base, **changes}).model_dump(mode="json")


def question(name: str, **changes: Any) -> dict[str, Any]:
    base = {
        "question_id": f"q_{name}",
        "name": name,
        "text": f"Question {name}?",
        "options": [],
        "default_option": None,
        "consequence": "",
        "status": "open",
        "hidden": False,
        "answer": None,
    }
    return {**base, **changes}


def batch(*items: dict[str, Any], **changes: Any) -> dict[str, Any]:
    base = {
        "batch_id": BATCH,
        "run_id": RUN,
        "step_id": None,
        "items": list(items),
        "deadline_at": None,
        "open": any(i["status"] == "open" and not i["hidden"] for i in items),
    }
    return QuestionBatchView.model_validate({**base, **changes}).model_dump(mode="json")


FREE = question("alpha", text="Which significance level?", consequence="the default 0.05 is used")
CHOICE = question(
    "2",
    question_id="q_tail",
    text="One or two tails?",
    default_option="two",
    consequence="two tails",
    options=[{"id": "one", "label": "One tail"}, {"id": "two", "label": "Two tails"}],
)


def card(kind: str = "figure.png", media: str = "image/png", **changes: Any) -> dict[str, Any]:
    return {
        "ref": REF,
        "identity": f"demo-proj/sha256/{SHA}",
        "kind": kind,
        "media_type": media,
        "size_bytes": 20480,
        "run_id": RUN,
        "step": "analyst.test",
        "name": "result",
        "created_at": "2026-11-18T09:05:00Z",
        "published_path": None,
        "checks_passed": ["fig.readable"],
        **changes,
    }


def artifact(viewer: str, **changes: Any) -> dict[str, Any]:
    base = {
        "card": card(),
        "viewer": viewer,
        "content_url": None,
        "download_url": f"/api/artifacts/{REF}/download?exp=1&sig=c2ln",
        "html": None,
        "verify": None,
        "withheld": [],
    }
    return ArtifactView.model_validate({**base, **changes}).model_dump(mode="json")


def preview(**changes: Any) -> dict[str, Any]:
    cols = [
        {"name": "month", "dtype": "string", "pii": False, "masked": False, "n_null": 0, "n_unique": 12, "numeric": None},
        {"name": "email", "dtype": "string", "pii": True, "masked": True, "n_null": 3, "n_unique": None, "numeric": None},
        {
            "name": "amount",
            "dtype": "float64",
            "pii": False,
            "masked": False,
            "n_null": 1,
            "n_unique": 1100,
            "numeric": {"q25": 10.0, "q50": 20.5, "q75": 31.0, "mean": 21.2, "std": 9.9, "min": 0.5, "max": None},
        },
    ]
    base = {
        "ref": REF,
        "columns": cols,
        "head": [{"n": 1, "cells": ["2026-01", "***", "12.5"]}, {"n": 2, "cells": ["2026-02", "***", None]}],
        "tail": [{"n": 1200, "cells": ["2026-12", "***", "31.0"]}],
        "n_rows": 1200,
        "flags": FLAGS,
        "withheld": None,
    }
    return TablePreview.model_validate({**base, **changes}).model_dump(mode="json")


def _column(name: str, dtype: str, role: str, n_null: int, n_unique: int | None, pii: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"name": name, "dtype": dtype, "role": role, "n_non_null": 1200 - n_null, "n_null": n_null, "n_unique": n_unique,
            "numeric": None, "pii": list(pii)}


# the data card of preview()'s three columns (M7 section 32.8): render.data_card over a profile of them
FLAGS = data_card({
    "schema_v": 1, "input": "data", "sha256": SHA, "media_type": "text/csv", "n_rows": 1200, "outcome_blind": True,
    "profiler": "dsa_kernel.profile 1.1.0", "image_digest": "sha256:" + "1" * 64,
    "columns": [_column("month", "string", "categorical", 0, 12), _column("email", "string", "text", 3, None, ("EMAIL_ADDRESS",)),
                _column("amount", "float", "numeric", 1, 1100)]}).model_dump(mode="json")


def verify() -> dict[str, Any]:
    def src(**changes: Any) -> dict[str, Any]:
        return {
            "ref": f"art://{REF}",
            "sha256": SHA,
            "kind": "artifact",
            "locator": "cell-3",
            "value": 0.42,
            "step_id": None,
            "call_seq": None,
            "quote": None,
            **changes,
        }

    return {
        "schema_v": 1,
        "report": "report",
        "untraced": ["c3"],
        "banners": ["figure_unavailable"],
        "claims": [
            {
                "id": "c1",
                "text": "Conversion rose by 0.42 points",
                "kind": "number",
                "value": 0.42,
                "status": "traced",
                "sources": [src()],
            },
            {
                "id": "c2",
                "text": "Buttons help conversion (Smith 2020)",
                "kind": "fact",
                "value": None,
                "status": "supported",
                "sources": [
                    src(
                        ref="evidence:" + SHA + ":e1",
                        kind="evidence",
                        locator="p. 12",
                        value=None,
                        quote="Larger buttons raised clicks in every trial.",
                    )
                ],
            },
            {
                "id": "c3",
                "text": "Revenue is up 4.2%",
                "kind": "number",
                "value": 4.2,
                "status": "unresolved",
                "sources": [src(sha256=None, value=None)],
            },
        ],
    }


def bundle() -> dict[str, Any]:
    def item(i: str, **changes: Any) -> dict[str, Any]:
        base = {
            "id": i,
            "source_kind": "noetrix_chunk",
            "provenance": "source",
            "quote": "Welch's test does not assume equal variances.",
            "quote_verified": True,
            "locator": {"source_file": "stats.pdf", "pages": "12"},
            "credibility": {"base": 0.85, "freshness": 1.0, "corroboration": 1.0, "verdict": 1.0, "cap": None, "score": 0.85},
            "retrieved_at": "2026-11-18T09:00:00Z",
            "content_sha256": SHA,
            "flags": [],
        }
        return {**base, **changes}

    return {
        "id": "eb1",
        "sub_question": "Which test fits two groups with unequal variances?",
        "kind": "method",
        "route": "noetrix",
        "route_reason": "A method question: the vault's concept route",
        "coverage": "partial",
        "confidence": "medium",
        "items": [
            item("e1"),
            item(
                "e2",
                source_kind="computation",
                provenance="computed",
                quote=None,
                locator={"alias": f"art://{REF}", "cell_id": "c3"},
                credibility={"base": 1.0, "freshness": 1.0, "corroboration": 1.0, "verdict": 1.0, "cap": None, "score": 1.0},
            ),
            item(
                "e3",
                source_kind="argus_finding",
                provenance="web",
                flags=["unjudged"],
                quote_verified=False,
                credibility={"base": 0.8, "freshness": 1.0, "corroboration": 1.0, "verdict": 1.0, "cap": 0.5, "score": 0.5},
            ),
            item("e4", provenance="generated"),
        ],
        "conflicts": [
            {
                "id": "k1",
                "items": ["e1", "e3"],
                "rule": "method",
                "status": "open",
                "winner": None,
                "default": "e1",
                "resolution": "",
                "note": "The sources disagree on the correction.",
            }
        ],
        "warnings": ["only one source covers the second sub-question"],
        "cost": {"usd": 0.03},
    }


def evidence(**changes: Any) -> dict[str, Any]:
    return EvidenceView.model_validate({"ref": REF, "bundle": bundle(), "withheld": [], **changes}).model_dump(mode="json")


class Fake(harness.Api):
    """The reads and writes of Gate, Artifact and Evidence, scripted."""

    def __init__(self) -> None:
        super().__init__()
        self.gates: dict[str, Any] = {}
        self.posts: list[tuple[str, dict[str, Any], str | None]] = []
        self.post_plan: deque[tuple[tuple[int, str, str] | None, Callable[[], None] | None]] = deque()
        self.artifacts: dict[str, Any] = {}
        self.previews: dict[str, Any] = {}
        self.files: dict[str, tuple[str, bytes]] = {}
        self.evidence: dict[str, Any] = {}
        self.sends: list[str | None] = []
        self.command_status = "done"
        self.download_status = 200

    def __call__(self, route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = unquote(url.path)
        if path.startswith("/api/gates/"):
            gid = path.rsplit("/", 1)[1]
            if request.method == "POST":
                self.posts.append((gid, request.post_data_json, request.headers.get("idempotency-key")))
                refusal, after = self.post_plan.popleft() if self.post_plan else (None, None)
                if after:
                    after()
                if refusal:
                    harness._refuse(route, refusal)
                else:
                    route.fulfill(
                        status=202,
                        content_type="application/json",
                        body=json.dumps({"command_id": 7, "kind": "gate_decision", "run_id": RUN}),
                    )
                return
            found = self.gates.get(gid, (404, "not_found", "no such gate"))
            self._answer(route, found if isinstance(found, (tuple, str)) else None, found)
        elif path.startswith("/api/commands/"):
            harness._json(
                route,
                {
                    "id": 7,
                    "kind": "gate_decision",
                    "status": self.command_status,
                    "run_id": RUN,
                    "created_at": "2026-11-18T09:00:00Z",
                    "done_at": "2026-11-18T09:00:01Z",
                    "withheld": [],
                    "result": {"ok": True, "code": "applied", "message": "ok", "run_id": RUN, "candidates": []},
                },
            )
        elif path.startswith("/api/artifacts/"):
            ref = path[len("/api/artifacts/") :]
            if path.endswith("/download"):
                kind, body = self.files.get(ref.removesuffix("/download"), ("text/plain", b""))
                if self.download_status != 200:
                    harness._refuse(route, (self.download_status, "expired", "the link expired"))
                else:
                    route.fulfill(status=200, content_type=kind, body=body)
            elif path.endswith("/send"):
                self.sends.append(request.headers.get("idempotency-key"))
                route.fulfill(
                    status=202,
                    content_type="application/json",
                    body=json.dumps({"command_id": 9, "kind": "send_artifact", "run_id": RUN}),
                )
            elif path.endswith("/preview"):
                found = self.previews.get(ref.removesuffix("/preview"), (404, "not_found", "no preview"))
                self._answer(route, found if isinstance(found, (tuple, str)) else None, found)
            else:
                found = self.artifacts.get(ref, (404, "not_found", "no such artifact"))
                self._answer(route, found if isinstance(found, (tuple, str)) else None, found)
        elif path.startswith("/api/evidence/"):
            found = self.evidence.get(path[len("/api/evidence/") :], (404, "not_found", "no such evidence"))
            self._answer(route, found if isinstance(found, (tuple, str)) else None, found)
        else:
            super().__call__(route)


@pytest.fixture
def lab(chromium, console, local_init_data, monkeypatch):
    monkeypatch.setattr(harness, "OWN", (*harness.OWN, "gate", "artifact", "evidence"))
    monkeypatch.setattr(harness, "_faked", lambda path: harness_faked(path))
    yield from harness.make_lab(chromium, console, local_init_data)


def harness_faked(path: str) -> bool:
    return path.startswith(
        ("/api/studio", "/api/runs", "/api/gates", "/api/commands", "/api/artifacts", "/api/evidence")
    ) or path in (harness.HOME, harness.HOME_STREAM, "/api/projects")


def open_gate(lab, api: Fake, route: str | None = None, **options: Any):
    view = lab(api, route or f"/run/{RUN}/gate/{GATE}", **options)
    view.until(lambda: view.page.locator("#view .gate-body, #view [data-panel]").count() >= 1, "the gate screen")
    return view


def no_scroll(view, width: int) -> None:
    scroll, client = view.get(WIDTHS)
    assert client == width and scroll <= client, (scroll, client)


def posted(view, api: Fake, n: int = 1) -> None:
    view.until(lambda: len(api.posts) >= n, f"{n} POST(s)")


def settled(view) -> None:
    view.until(lambda: view.page.locator("[data-name=gate-note]").count() == 1, "the outcome note")


# --- Gate ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
@pytest.mark.parametrize("size", [PHONE, SMALL, WIDE], ids=["390x844", "360x640", "1280x800"])
def test_the_plan_gate_shows_the_plan_and_approves_through_the_main_button(lab, tmp_path, size, theme):
    """M7-5b: a plan gate shows its steps, budget and time, side effects, critic notes, the revision diff and the
    pre-registration card; MainButton "Approve plan" sends {approve, tag} once with one Idempotency-Key, polls the command and
    reads the gate again, which shows it decided and no action. No horizontal scroll, no CSP violation."""
    api = Fake()
    api.gates[GATE] = gate()
    view = open_gate(lab, api, size=size, theme=theme)
    page = view.page
    assert view.text(".gate-title") == "The plan gate"
    assert [t.strip() for t in view.texts(".gate-steps .run-t")] == ["Welch's t-test", "Write the report to the warehouse"]
    prereg = page.locator("[data-name=preregistration]")
    assert prereg.get_attribute("data-kind") == "why"
    assert "The new button converts better" in prereg.text_content() and "conversion" in prereg.text_content()
    assert "writes the summary table" in view.text(".callout[data-kind=trap]")
    assert "Alpha is not corrected." in view.text(".callout[data-kind=mech]")
    assert view.texts(".gate-diff li") == ["alpha: 0.05 -> 0.01"]
    assert "rough estimate" in view.text(".run-facts")
    assert view.text("#main-action") == "Approve plan"
    assert page.get_by_role("button", name="Edit").is_visible() and page.get_by_role("button", name="Reject").is_visible()
    no_scroll(view, size[0])
    page.screenshot(path=str(harness.shots(tmp_path) / f"gate-plan-{theme}-{size[0]}x{size[1]}.png"), full_page=True)
    api.post_plan.append(
        (None, lambda: api.gates.update({GATE: gate(status="approved", decided_by="owner:5", decided_at="2026-11-18T09:05:00Z")}))
    )
    page.locator("#main-action").click()
    posted(view, api)
    settled(view)
    assert api.posts == [(GATE, {"action": "approve", "payload_sha256": TAG}, api.posts[0][2])]
    assert re.fullmatch(r"[A-Za-z0-9_-]{16,64}", api.posts[0][2])
    assert "approved by owner:5" in view.text("[data-code=decided]") and "Decision recorded" in view.text("[data-name=gate-note]")
    assert page.locator("#main-action").count() == 0 and page.get_by_role("button", name="Reject").count() == 0
    view.clean()


@pytest.mark.parametrize("kind", ["approve_l2", "approve_l3", "deviation", "report", "review", "phase", "argus_plan"])
def test_every_gate_kind_has_one_main_button_and_approves_with_its_tag(lab, kind):
    api = Fake()
    api.gates[GATE] = gate(kind)
    view = open_gate(lab, api)
    assert view.text("#main-action") == PRIMARY[kind]
    assert view.page.locator("#main-action").count() == 1
    view.page.locator("#main-action").click()
    posted(view, api)
    assert api.posts[0][1] == {"action": "approve", "payload_sha256": TAG}
    view.clean()


def test_bodies_show_what_each_kind_decides(lab):
    """Spot checks of the kinds' bodies: L3's writes, a review's links to its outputs and failed checks, a deviation's locked
    beside proposed."""
    api = Fake()
    api.gates["gate_01JBBBBBBBBBBBBBBBBBBBBBBB"] = gate("approve_l3")
    api.gates["gate_01JCCCCCCCCCCCCCCCCCCCCCCC"] = gate("review")
    api.gates["gate_01JDDDDDDDDDDDDDDDDDDDDDDD"] = gate("deviation")
    view = open_gate(lab, api, f"/run/{RUN}/gate/gate_01JBBBBBBBBBBBBBBBBBBBBBBB")
    assert view.texts(".gate-list li") == ["warehouse.sales_summary, 1200 rows", "reports/q3, 2 files"]
    view.go(f"/run/{RUN}/gate/gate_01JCCCCCCCCCCCCCCCCCCCCCCC")
    view.until(lambda: view.page.locator("[data-kind=review]").count() == 1, "the review gate")
    assert view.page.locator(".gate-list a").get_attribute("href") == f"#/artifact/demo-proj/{RUN}/analyst.test/result"
    assert "fig.readable failed" in view.text(".callout[data-kind=trap]")
    view.go(f"/run/{RUN}/gate/gate_01JDDDDDDDDDDDDDDDDDDDDDDD")
    view.until(lambda: view.page.locator("[data-kind=deviation]").count() == 1, "the deviation gate")
    assert view.texts(".gate-json") == ['{"alpha":0.05}', '{"alpha":0.1}']
    view.clean()


def test_a_confirm_l4_gate_echoes_every_object_and_says_it_rejects_if_unanswered(lab, tmp_path):
    api = Fake()
    api.gates[GATE] = gate("confirm_l4")
    view = open_gate(lab, api, size=SMALL)
    assert view.texts(".gate-objects li") == BODIES["confirm_l4"]["objects"]
    assert "Reject if unanswered." in view.text(".gate-default")
    assert view.text("#main-action") == "Confirm"
    no_scroll(view, 360)
    view.page.screenshot(path=str(harness.shots(tmp_path) / "gate-l4-360x640.png"), full_page=True)
    view.clean()


def test_a_method_choice_preselects_its_default_and_sends_the_chosen_option(lab):
    api = Fake()
    api.gates[GATE] = gate("method_choice", deadline_at="2026-11-19T09:00:00Z")
    view = open_gate(lab, api)
    page = view.page
    assert page.locator("input[name=option]:checked").get_attribute("value") == "welch"
    assert "choose welch" in view.text(".gate-default") and "needs a rank assumption" in view.text(".gate-options")
    assert view.text("#main-action") == "Choose method"
    page.get_by_label("Mann-Whitney U").check()
    page.locator("#main-action").click()
    posted(view, api)
    assert api.posts[0][1] == {"action": "choose", "payload_sha256": TAG, "option": "mwu"}
    view.clean()


def test_reject_asks_first_and_edit_sends_params_as_changes(lab):
    api = Fake()
    api.gates[GATE] = gate()
    view = open_gate(lab, api)
    page = view.page
    page.get_by_role("button", name="Reject").click()
    dialog = page.get_by_role("dialog")
    assert dialog.is_visible() and len(api.posts) == 0
    dialog.locator("textarea").fill("The test is wrong")
    dialog.get_by_role("button", name="Reject").click()
    posted(view, api)
    assert api.posts[0][1] == {"action": "reject", "payload_sha256": TAG, "feedback": "The test is wrong"}
    settled(view)
    page.get_by_role("button", name="Edit").click()
    dialog = page.get_by_role("dialog")
    dialog.locator("textarea").first.fill("[1]")
    dialog.get_by_role("button", name="Send the edit").click()
    assert dialog.locator(".err").first.is_visible() and len(api.posts) == 1  # not an object: nothing sent
    dialog.locator("textarea").first.fill('{"alpha": 0.01}')
    dialog.get_by_role("button", name="Send the edit").click()
    posted(view, api, 2)
    assert api.posts[1][1] == {"action": "edit", "payload_sha256": TAG, "changes": {"params": {"alpha": 0.01}}}
    view.clean()


def test_a_hidden_gate_or_batch_says_the_plan_changed_and_offers_no_action(lab):
    api = Fake()
    api.gates[GATE] = gate(hidden=True)
    api.gates[BATCH] = batch(question("alpha", hidden=True))
    view = open_gate(lab, api)
    assert view.text("[data-code=hidden]") == "No longer needed: the plan changed"
    assert (
        view.page.locator("#main-action").count() == 0 and view.page.get_by_role("button").filter(has_text="Reject").count() == 0
    )
    view.go(f"/run/{RUN}/gate/{BATCH}")
    view.until(lambda: view.page.locator("[data-kind=questions]").count() == 1, "the batch")
    assert (
        view.text("[data-code=hidden]") == "No longer needed: the plan changed" and view.page.locator("#main-action").count() == 0
    )
    view.clean()


def test_withheld_fields_show_the_pc_banner(lab):
    api = Fake()
    api.gates[GATE] = gate(body={**BODIES["plan"], "preregistration": None}, withheld=["body.preregistration"])
    view = open_gate(lab, api)
    assert "open it on the PC" in view.text("[data-name=pc-banner]") and "body.preregistration" in view.text(
        "[data-name=pc-banner]"
    )
    assert view.page.locator("[data-name=preregistration]").count() == 0
    assert view.text("#main-action") == "Approve plan"  # the decision itself is still the owner's
    view.clean()


def test_questions_send_values_keyed_by_name_with_free_text_converted(lab, tmp_path):
    """ "Send answers" sends `values` keyed by each item's name: an option item's id, a free-text item's typed value converted by
    GateActionIn's rule: 0.05 the number, true the boolean, 1e999 and abc and an integer past 2^53 the strings as typed."""
    api = Fake()
    api.gates[BATCH] = batch(FREE, CHOICE)
    view = open_gate(lab, api, f"/run/{RUN}/gate/{BATCH}", size=SMALL)
    page = view.page
    assert view.text("#main-action") == "Send answers" and page.locator("#main-action").is_disabled()  # the free item is empty
    assert page.locator("input[value=two]").is_checked()  # the default is preselected
    no_scroll(view, 360)
    page.screenshot(path=str(harness.shots(tmp_path) / "questions-360x640.png"), full_page=True)
    cases = [
        ("0.05", 0.05),
        ("true", True),
        ("1e999", "1e999"),
        ("abc", "abc"),
        ("9007199254740993", "9007199254740993"),
        ("[9007199254740993]", "[9007199254740993]"),
        ('{"a": 9007199254740993}', '{"a": 9007199254740993}'),
        (" 12 ", 12),
    ]
    for n, (text, want) in enumerate(cases, start=1):
        page.locator("input[name=alpha]").fill(text)
        page.locator("input[value=one]").check()
        page.locator("#main-action").click()
        posted(view, api, n)
        assert api.posts[n - 1][1] == {"action": "answer", "values": {"alpha": want, "2": "one"}}, text
        assert type(api.posts[n - 1][1]["values"]["alpha"]) is type(want), text
        settled(view)  # the outcome; the gate is then read again
    assert page.get_by_role("button", name="Use the defaults").count() == 0  # the free item has no default
    view.clean()


def test_a_failed_send_of_answers_keeps_what_was_typed(lab):
    api = Fake()
    api.gates[BATCH] = batch(FREE, CHOICE)
    api.post_plan.append(((500, "internal", "the api hit an error"), None))
    view = open_gate(lab, api, f"/run/{RUN}/gate/{BATCH}")
    view.page.locator("input[name=alpha]").fill("0.01")
    view.page.locator("#main-action").click()
    settled(view)
    assert "Not sent" in view.text("[data-name=gate-note]")
    assert view.page.locator("input[name=alpha]").input_value() == "0.01" and view.page.locator("#main-action").is_enabled()
    view.page.locator("#main-action").click()
    posted(view, api, 2)
    assert api.posts[0][2] == api.posts[1][2]
    view.clean(BATCH)


def test_questions_with_defaults_offer_them_and_closed_items_read_as_answered(lab):
    api = Fake()
    api.gates[BATCH] = batch(CHOICE, question("3", text="Which seed?", status="answered", answer=42))
    view = open_gate(lab, api, f"/run/{RUN}/gate/{BATCH}")
    assert "answered: 42" in view.text("[data-name='3']")
    view.page.get_by_role("button", name="Use the defaults").click()
    posted(view, api)
    assert api.posts[0][1] == {"action": "answer", "use_defaults": True}
    view.clean()


def test_a_409_shows_its_message_reads_the_gate_again_and_decides_with_the_new_tag(lab):
    """A decision answered 409 shows the message and reads the gate again, which is open with a new tag: the next tap decides
    with that tag, and under a new Idempotency-Key (the action is a new one)."""
    api = Fake()
    api.gates[GATE] = gate()
    api.post_plan.append(
        ((409, "conflict", "this page is out of date: reload"), lambda: api.gates.update({GATE: gate(payload_sha256=NEW_TAG)}))
    )
    view = open_gate(lab, api)
    page = view.page
    page.locator("#main-action").click()
    posted(view, api)
    settled(view)
    assert view.text("[data-name=gate-note]") == "this page is out of date: reload"
    assert page.locator("#main-action").is_enabled()
    page.locator("#main-action").click()
    posted(view, api, 2)
    assert api.posts[1][1]["payload_sha256"] == NEW_TAG and api.posts[0][2] != api.posts[1][2]
    view.clean("/api/gates/" + GATE)


def test_a_409_for_a_gate_that_was_decided_elsewhere_shows_it_decided(lab):
    api = Fake()
    api.gates[GATE] = gate()
    api.post_plan.append(
        (
            (409, "conflict", "already decided or closed: reload"),
            lambda: api.gates.update({GATE: gate(status="rejected", decided_by="owner:5")}),
        )
    )
    view = open_gate(lab, api)
    view.page.locator("#main-action").click()
    settled(view)
    assert "rejected by owner:5" in view.text("[data-code=decided]") and view.page.locator("#main-action").count() == 0
    view.clean(GATE)


def test_a_review_gate_with_its_findings_withheld_still_opens(lab):
    api = Fake()
    api.gates[GATE] = gate("review", body={**BODIES["review"], "findings": None}, withheld=["body.findings"])
    view = open_gate(lab, api)
    view.until(lambda: view.page.locator("#main-action").count() == 1, "the main action")
    assert view.page.locator("[data-name=pc-banner]").count() == 1 and view.page.locator("[data-panel]").count() == 0
    view.clean(GATE)


def test_a_command_still_pending_keeps_the_screen_locked_and_sends_nothing_twice(lab):
    api = Fake()
    api.gates[GATE] = gate()
    api.command_status = "new"
    view = open_gate(lab, api)
    view.page.locator("#main-action").click()
    view.page.locator("[data-name=gate-note]").wait_for(timeout=30_000)  # after the 12 polls
    assert "not applied it yet" in view.text("[data-name=gate-note]")
    assert view.page.locator("#main-action").is_disabled() and view.page.get_by_role("button", name="Reject").is_disabled()
    assert len(api.posts) == 1
    view.clean(GATE)


def test_a_failed_send_keeps_its_idempotency_key_for_the_retry(lab):
    api = Fake()
    api.gates[GATE] = gate()
    api.post_plan.append(((500, "internal", "the api hit an error"), None))
    view = open_gate(lab, api)
    view.page.locator("#main-action").click()
    settled(view)
    assert "Not sent" in view.text("[data-name=gate-note]")
    view.page.locator("#main-action").click()
    posted(view, api, 2)
    assert api.posts[0][2] == api.posts[1][2]
    view.clean(GATE)


@pytest.mark.parametrize("case", ["loading", "error", "expired", "missing"])
def test_every_state_of_the_gate_screen(lab, case):
    api = Fake()
    api.gates[GATE] = {
        "loading": "hold",
        "error": (500, "internal", "the gate hit an error"),
        "expired": (401, "expired", "The session has ended."),
    }.get(case, (404, "not_found", "no such gate"))
    view = lab(api, f"/run/{RUN}/gate/{GATE}")
    page = view.page
    if case == "loading":
        view.until(lambda: page.locator("#view .skel").count() > 0, "the skeleton")
        api.take(view, f"/api/gates/{GATE}").fulfill(status=200, content_type="application/json", body=json.dumps(gate()))
        view.until(lambda: page.locator(".gate-title").count() == 1, "the gate")
        view.clean()
    elif case == "expired":
        view.until(lambda: page.locator("[data-panel=expired]").count() == 1, "the expired panel")
        view.clean(GATE)
    else:
        view.until(lambda: page.locator("#view [data-panel=problem]").count() == 1, "the problem panel")
        assert page.get_attribute("#view [data-panel=problem]", "data-code") == ("internal" if case == "error" else "not_found")
        view.clean(GATE)


def test_with_the_sdk_the_primary_action_is_telegrams_main_button_and_the_page_has_none(lab, telegram_stub, telegram_init_data):
    api = Fake()
    api.gates[GATE] = gate()
    view = open_gate(lab, api, sdk=telegram_stub(telegram_init_data))
    view.until(lambda: ["MainButton.setText", "Approve plan"] in view.get("window.__sdk.calls"), "MainButton set")
    assert view.page.locator("#main-action").count() == 0
    view.get("window.__sdk.click('MainButton')")
    posted(view, api)
    assert api.posts[0][1]["action"] == "approve"
    view.clean()


# --- Artifact -----------------------------------------------------------------------------------------------------------------


def open_artifact(lab, api: Fake, **options: Any):
    view = lab(api, f"/artifact/{REF}", **options)
    view.until(lambda: view.page.locator("#view .art-page, #view [data-panel]").count() >= 1, "the artifact screen")
    return view


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
@pytest.mark.parametrize("size", [PHONE, WIDE], ids=["390x844", "1280x800"])
def test_a_table_shows_its_rows_and_its_columns_with_masked_cells(lab, tmp_path, size, theme):
    api = Fake()
    api.artifacts[REF] = artifact("table", card=card("dataset.tabular", "text/csv"))
    api.previews[REF] = preview()
    view = open_artifact(lab, api, size=size, theme=theme)
    page = view.page
    view.until(lambda: page.locator(".art-viewer table").count() >= 1, "the preview")
    assert view.texts(".art-viewer .tw:not([hidden]) tbody tr:first-child td") == ["2026-01", "***", "12.5"]
    assert view.text(".art-viewer caption") == "3 of 1200 rows"
    assert view.texts(".art-viewer .tw:not([hidden]) tbody th") == ["1", "2", "1200"]               # the row numbers
    assert view.text(".art-viewer .tw:not([hidden]) tbody tr.gap") == "…"                            # head, a gap, the tail
    assert view.texts(".art-viewer .tw:not([hidden]) tbody tr:last-child td") == ["2026-12", "***", "31.0"]
    assert view.text("[data-name=data-card]") == (
        "1,200 rows × 3 columns · 1 number, 2 text · 2 columns have gaps (worst <1 %) · "
        "1 column looks like personal data (masked) · some checks not run for this file")
    assert "flagged in the profile sample or in the rows shown are ***" in view.text("[data-name=masked-note]")
    page.screenshot(path=str(harness.shots(tmp_path) / f"artifact-table-{theme}-{size[0]}x{size[1]}.png"), full_page=True)
    page.get_by_role("button", name="Columns").click()
    assert page.locator(".art-viewer .tw:not([hidden]) tbody tr").count() == 3
    assert "PII, masked" in view.text(".art-viewer .tw:not([hidden]) tbody tr:nth-child(2)")
    assert "has gaps (<1 %)" in view.text(".art-viewer .tw:not([hidden]) tbody tr:nth-child(2)")
    assert "not checked for this file" in view.text(".art-viewer .tw:not([hidden]) tbody tr:nth-child(2)")
    no_scroll(view, size[0])
    assert page.locator("#main-action").count() == 0
    view.clean()


@pytest.mark.parametrize(
    "withheld, text",
    [
        ("redacted", "not shown under this project"),
        ("not_profiled", "no profile yet"),
        ("no_preview", "No preview was written"),
        ("unsupported:text/x", "No viewer"),
    ],
)
def test_a_withheld_table_preview_says_why(lab, withheld, text):
    api = Fake()
    api.artifacts[REF] = artifact("table", card=card("dataset.tabular", "text/csv"))
    api.previews[REF] = preview(withheld=withheld, head=[], tail=[], columns=[], flags=None)
    view = open_artifact(lab, api)
    view.until(lambda: view.page.locator("[data-code=withheld]").count() == 1, "the named state")
    assert text in view.text("[data-code=withheld]")
    assert (view.page.locator("[data-name=pc-banner]").count() == 1) == (withheld == "redacted")
    view.clean()


def test_a_preview_without_a_tail_has_no_gap_and_a_withheld_one_keeps_its_data_card(lab):
    api = Fake()
    api.artifacts[REF] = artifact("table", card=card("dataset.tabular", "text/csv"))
    api.previews[REF] = preview(tail=[], n_rows=2)
    view = open_artifact(lab, api)
    view.until(lambda: view.page.locator(".art-viewer table").count() >= 1, "the preview")
    assert view.page.locator(".art-viewer tbody tr.gap").count() == 0 and view.text(".art-viewer caption") == "2 of 2 rows"
    api.previews[REF] = preview(withheld="no_preview", head=[], tail=[])
    view = open_artifact(lab, api)
    view.until(lambda: view.page.locator("[data-code=withheld]").count() == 1, "the named state")
    assert view.text("[data-name=data-card]").startswith("1,200 rows × 3 columns")
    view.clean()


def test_a_failed_preview_is_a_problem_panel_with_a_retry(lab):
    api = Fake()
    api.artifacts[REF] = artifact("table", card=card("dataset.tabular", "text/csv"))
    api.previews[REF] = (500, "internal", "the preview hit an error")
    view = open_artifact(lab, api)
    view.until(lambda: view.page.locator(".art-viewer [data-panel=problem]").count() == 1, "the panel")
    api.previews[REF] = preview()
    view.page.get_by_role("button", name="Try again").click()
    view.until(lambda: view.page.locator(".art-viewer table").count() >= 1, "the rows")
    view.clean("/preview")


@pytest.mark.parametrize("media, body, ok", [("image/png", PNG, True), ("image/svg+xml", SVG.encode(), True)])
def test_a_figures_signed_url_loads_in_an_img_under_the_csp_svg_with_inline_styles_included(lab, tmp_path, media, body, ok):
    api = Fake()
    url = f"/api/artifacts/{REF}/download?exp=9999999999&sig=c2ln&inline=1"
    api.artifacts[REF] = artifact("figure", content_url=url, card=card(media_type=media))
    api.files[REF] = (media, body)
    view = open_artifact(lab, api)
    view.until(lambda: view.get("(document.querySelector('.art-figure')?.complete ?? false)"), "the image")
    assert view.get("document.querySelector('.art-figure').naturalWidth") > 0
    assert view.csp == []
    if media == "image/svg+xml":
        view.page.screenshot(path=str(harness.shots(tmp_path) / "artifact-figure-svg-390x844.png"), full_page=True)
    view.clean()


def test_a_figure_that_cannot_load_is_a_named_state(lab):
    api = Fake()
    api.artifacts[REF] = artifact("figure", content_url="/api/artifacts/nothing/download?inline=1")
    api.files[REF] = ("image/png", b"")
    view = open_artifact(lab, api)
    view.until(lambda: view.page.locator("[data-code=figure_failed]").count() == 1, "the named state")
    view.clean("download?inline=1")


def test_a_report_is_tap_to_verify_each_claim_shows_its_cell_and_output_or_its_quote(lab, tmp_path):
    html = (
        '<h1>Report</h1><p>Conversion rose by 0.42 points<sup class="claim"><a href="#claim-c1" data-claim="c1">c1</a></sup>; '
        'larger buttons help<sup class="claim"><a href="#claim-c2" data-claim="c2">c2</a></sup>.</p>'
    )
    api = Fake()
    api.artifacts[REF] = artifact("report", card=card("report.md", "text/markdown"), html=html, verify=verify())
    view = open_artifact(lab, api, size=PHONE)
    page = view.page
    before = view.hash
    page.locator("a[data-claim=c1]").click()
    assert view.hash == before  # "#claim-c1" is no route
    panel = page.locator(".verify-panel")
    assert panel.get_attribute("data-claim") == "c1" and "0.42" in panel.text_content() and "cell-3" in panel.text_content()
    assert panel.locator("a").get_attribute("href") == f"#/artifact/{REF}"
    page.locator(".claim-row[data-claim=c2]").click()
    assert "Larger buttons raised clicks in every trial." in view.text(".verify-panel blockquote")
    page.locator(".claim-row[data-claim=c3]").click()
    assert (
        "Source unresolved" in view.text(".verify-panel") and page.locator(".verify-panel").get_attribute("data-kind") == "trap"
    )
    assert "c3" in view.text("[data-name=untraced]") and "figure_unavailable" in view.text("[data-name=figure_unavailable]")
    page.locator(".claim-row[data-claim=c1]").scroll_into_view_if_needed()
    page.screenshot(path=str(harness.shots(tmp_path) / "artifact-report-390x844.png"), full_page=True)
    no_scroll(view, 390)
    view.clean()


def test_rendered_html_never_runs_script_from_the_report(lab):
    api = Fake()
    api.artifacts[REF] = artifact("notebook", card=card("notebook.ipynb", "application/json"), html="<p>cell</p>")
    view = open_artifact(lab, api)
    assert view.text(".art-html") == "cell"
    api.artifacts[REF] = artifact(
        "notebook", card=card("notebook.ipynb", "application/json"), html="<p>cell</p><script>window.__ran = 1</script>"
    )
    view.get("document.getElementById('refresh').click()")  # hidden on a phone
    view.until(lambda: view.page.locator(".art-html p").count() == 1, "the sanitised report")
    view.page.wait_for_timeout(300)
    assert view.get("window.__ran") is None  # the server sanitises; the client never executes what it is given
    view.clean()


@pytest.mark.parametrize(
    "viewer, kind, body, shown",
    [
        ("json", "result.json", b'{"a":1,"b":[2]}', '{\n  "a": 1,\n  "b": [\n    2\n  ]\n}'),
        ("text", "ddl.sql", b"create table t (id int);", "create table t (id int);"),
    ],
)
def test_json_and_text_are_read_from_the_signed_download_as_text(lab, viewer, kind, body, shown):
    api = Fake()
    api.artifacts[REF] = artifact(viewer, card=card(kind, "application/octet-stream"))
    api.files[REF] = ("text/plain", body)
    view = open_artifact(lab, api)
    view.until(lambda: view.page.locator(".art-text").count() == 1, "the text")
    assert view.text(".art-text") == shown
    view.clean()


def test_an_artifact_with_no_viewer_a_withheld_one_and_a_large_one(lab):
    api = Fake()
    api.artifacts[REF] = artifact("none", card=card("model.sklearn", "application/octet-stream", published_path="runs/r1"))
    view = open_artifact(lab, api)
    assert "no viewer" in view.text("[data-code=no_viewer]") and "Published: runs/r1" in view.text(".art-page")
    api.artifacts[REF] = artifact(
        "report", card=card("report.md", "text/markdown"), download_url=None, withheld=["html", "verify", "download_url"]
    )
    view.get("document.getElementById('refresh').click()")  # hidden on a phone
    view.until(lambda: view.page.locator("[data-name=pc-banner]").count() == 1, "the banner")
    assert (
        view.page.locator("[data-code=withheld]").count() == 1
        and view.page.get_by_role("button", name="Send to chat").count() == 0
    )
    api.artifacts[REF] = artifact("json", card=card("result.json", "application/json", size_bytes=2_000_000))
    view.get("document.getElementById('refresh').click()")  # hidden on a phone
    view.until(lambda: view.page.locator("[data-code=too_large]").count() == 1, "the named state")
    view.clean()


def test_send_to_chat_uses_one_key_and_download_is_the_signed_link(lab):
    api = Fake()
    api.artifacts[REF] = artifact("none", card=card("model.sklearn", "application/octet-stream"))
    view = open_artifact(lab, api)
    assert view.page.get_by_role("link", name="Download").get_attribute("href").startswith(f"/api/artifacts/{REF}/download?exp=")
    view.page.get_by_role("button", name="Send to chat").click()
    view.until(lambda: len(api.sends) == 1, "the send")
    assert re.fullmatch(r"[A-Za-z0-9_-]{16,64}", api.sends[0])
    assert "Sent to the chat" in view.text(".toast")
    assert view.page.get_by_role("link", name="Evidence").get_attribute("href") == f"#/evidence/{REF}"
    view.clean()


@pytest.mark.parametrize("case", ["loading", "error", "expired", "missing"])
def test_every_state_of_the_artifact_screen(lab, case):
    api = Fake()
    api.artifacts[REF] = {
        "loading": "hold",
        "error": (500, "internal", "the artifact hit an error"),
        "expired": (401, "expired", "The session has ended."),
    }.get(case, (404, "not_found", "no such artifact"))
    view = lab(api, f"/artifact/{REF}")
    page = view.page
    if case == "loading":
        view.until(lambda: page.locator("#view .skel").count() > 0, "the skeleton")
        api.take(view, f"/api/artifacts/{REF}").fulfill(
            status=200, content_type="application/json", body=json.dumps(artifact("none"))
        )
        view.until(lambda: page.locator(".art-page").count() == 1, "the card")
        view.clean()
    elif case == "expired":
        view.until(lambda: page.locator("[data-panel=expired]").count() == 1, "the expired panel")
        view.clean(REF.rsplit("/", 1)[1])
    else:
        view.until(lambda: page.locator("#view [data-panel=problem]").count() == 1, "the problem panel")
        assert page.get_attribute("#view [data-panel=problem]", "data-code") == ("internal" if case == "error" else "not_found")
        view.clean(REF.rsplit("/", 1)[1])


# --- Evidence -----------------------------------------------------------------------------------------------------------------


def open_evidence(lab, api: Fake, **options: Any):
    view = lab(api, f"/evidence/{REF}", **options)
    view.until(lambda: view.page.locator("#view .evidence-page, #view [data-panel]").count() >= 1, "the evidence screen")
    return view


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
@pytest.mark.parametrize("size", [PHONE, WIDE], ids=["390x844", "1280x800"])
def test_the_bundle_shows_route_coverage_conflicts_and_items_and_never_a_generated_one(lab, tmp_path, size, theme):
    api = Fake()
    api.evidence[REF] = evidence()
    view = open_evidence(lab, api, size=size, theme=theme)
    page = view.page
    assert "Which test fits two groups" in view.text(".gate-prompt")
    assert [t.strip() for t in view.texts(".art-checks .status")] == ["coverage: partial", "confidence: medium"]
    assert "disagree" in view.text("[data-conflict=k1]") and "Default offered: e1" in view.text("[data-conflict=k1]")
    assert page.locator(".evidence-item").count() == 3 and page.locator("[data-item=e4]").count() == 0  # generated: never shown
    assert "generated text is never evidence" in view.text("[data-name=generated]")
    assert "only one source" in view.text("[data-name=warning]")
    assert view.text("[data-item=e1] .cred .num") == "0.85" and "capped at 0.5" in page.locator(
        "[data-item=e3] .cred"
    ).get_attribute("title")
    page.locator("[data-item=e1] summary").click()
    assert "Welch's test does not assume equal variances." in view.text("[data-item=e1] blockquote")
    assert "Quote verified" in view.text("[data-item=e1] .evidence-body")
    page.locator("[data-item=e2] summary").click()
    assert page.locator("[data-item=e2] a").get_attribute("href") == f"#/artifact/{REF}"
    assert page.locator("#main-action").count() == 0
    no_scroll(view, size[0])
    page.screenshot(path=str(harness.shots(tmp_path) / f"evidence-{theme}-{size[0]}x{size[1]}.png"), full_page=True)
    view.clean()


def test_a_withheld_bundle_shows_the_pc_banner_and_no_items(lab):
    api = Fake()
    api.evidence[REF] = evidence(bundle=None, withheld=["bundle"])
    view = open_evidence(lab, api)
    assert "open it on the PC" in view.text("[data-name=pc-banner]") and view.page.locator("[data-code=withheld]").count() == 1
    assert view.page.locator(".evidence-item").count() == 0
    view.clean()


def test_an_empty_bundle_says_so(lab):
    api = Fake()
    api.evidence[REF] = evidence(bundle={**bundle(), "items": [], "conflicts": [], "warnings": []})
    view = open_evidence(lab, api)
    assert view.text(".evidence-page .empty") == "No evidence items in this bundle"
    view.clean()


@pytest.mark.parametrize("case", ["loading", "error", "expired", "missing"])
def test_every_state_of_the_evidence_screen(lab, case):
    api = Fake()
    api.evidence[REF] = {
        "loading": "hold",
        "error": (500, "internal", "the evidence hit an error"),
        "expired": (401, "expired", "The session has ended."),
    }.get(case, (404, "not_found", "no such evidence"))
    view = lab(api, f"/evidence/{REF}")
    page = view.page
    if case == "loading":
        view.until(lambda: page.locator("#view .skel").count() > 0, "the skeleton")
        api.take(view, f"/api/evidence/{REF}").fulfill(status=200, content_type="application/json", body=json.dumps(evidence()))
        view.until(lambda: page.locator(".evidence-page").count() == 1, "the bundle")
        view.clean()
    elif case == "expired":
        view.until(lambda: page.locator("[data-panel=expired]").count() == 1, "the expired panel")
        view.clean(REF.rsplit("/", 1)[1])
    else:
        view.until(lambda: page.locator("#view [data-panel=problem]").count() == 1, "the problem panel")
        assert page.get_attribute("#view [data-panel=problem]", "data-code") == ("internal" if case == "error" else "not_found")
        view.clean(REF.rsplit("/", 1)[1])


def test_a_signed_download_that_answers_401_names_the_expired_link(lab):
    api = Fake()
    api.artifacts[REF] = artifact("text", card=card("ddl.sql", "application/octet-stream"))
    api.download_status = 401
    view = open_artifact(lab, api)
    view.until(lambda: view.page.locator("[data-code=link_expired]").count() == 1, "the named state")
    assert view.page.locator(".art-viewer .skel").count() == 0 and view.page.get_by_role("button", name="Reload").count() == 1
    view.clean("/download")
