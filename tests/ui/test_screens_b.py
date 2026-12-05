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

from ds_agents.api.models import (  # noqa: E402
    ArtifactView,
    CookbookDetail,
    EvidenceView,
    GateView,
    QuestionBatchView,
    TablePreview,
)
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


NOT_SURE = "I don't know: stop the run here"            # §32.2's label of `not_sure`
HYP = "stats.hypothesis_test"
HIDDEN = "personal-data column (name hidden)"
COLUMNS = [{"input": "sales", "value": "arm", "label": "arm", "dtype": "string"},
           {"input": "sales", "value": "col_1a2b3c4d", "label": HIDDEN, "dtype": "string"},
           {"input": "sales", "value": "revenue", "label": "revenue", "dtype": "float"}]


def fv(type_: str, **changes: Any) -> dict[str, Any]:
    """A `FieldView` (M7 §32.3) of a param ask of `type_`; QuestionBatchView validates it in batch()."""
    base = {"kind": "param", "label": f"The {type_} value", "plain": f"What the {type_} value means.",
            "technical": f"The {type_} value, technically.", "note": None, "param": f"{HYP}.p_{type_}", "type": type_,
            "min": None, "max": None, "values": [], "default": None, "default_label": None, "columns": [], "columns_state": None}
    return {**base, **changes}


def asked(name: str, field_: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """An item as intake stores it: options and default from the field, the stored text `<cookbook>.<param>: ...`."""
    options = [{"id": v["value"], "label": v["label"]} for v in field_["values"]]
    base = {"question_id": f"q_{name}", "text": f"{field_['param'] or 'step'}: stored text of {name}", "options": options,
            "default_option": field_["default"], "field": field_}
    return question(name, **{**base, **changes})


def yes_no(default: str = "not_sure") -> list[dict[str, str]]:
    return [{"value": "true", "label": "Yes"}, {"value": "false", "label": "No"}, {"value": "not_sure", "label": NOT_SURE}]


LAYOUT = asked("layout", fv(
    "enum", label="Table shape", plain="How your table is laid out.", technical="long: an arm column; wide: value_columns.",
    param=f"{HYP}.layout", default="long", default_label="One row per measurement",
    values=[{"value": "long", "label": "One row per measurement"}, {"value": "wide", "label": "One column per group"},
            {"value": "not_sure", "label": NOT_SURE}]))
TYPED = (                                                   # one item per control (ADR-0018 1.2)
    LAYOUT,
    asked("paired", fv("bool", label="Same units in each group?", values=yes_no(), default="not_sure", default_label=NOT_SURE)),
    asked("arm_column", fv("column_ref", label="Group column", default="not_sure", default_label="not_sure", columns=COLUMNS,
                           columns_state="listed")),
    asked("value_columns", fv("column_list", label="Group columns", default="not_sure", default_label="not_sure",
                              columns=COLUMNS, columns_state="listed")),
    asked("rows", fv("int", label="Rows to sample", min=1, max=9, default="5", default_label="5")),
    asked("alpha", fv("float", label="Significance level", min=0.001, max=0.2, default="0.05", default_label="0.05")),
    asked("start", fv("date", label="First day", default="not_sure", default_label="not_sure")),
    asked("outcome_name", fv("string", label="Name of the measure", default='"primary outcome"',
                             default_label='"primary outcome"')),
)
FAILED = asked("1", {"kind": "step_failed", "label": "Fit the model", "plain": "It ran out of memory.", "technical": "oom",
                     "note": None, "param": None, "type": "choice", "min": None, "max": None,
                     "values": [{"value": "retry", "label": "Try the step again"},
                                {"value": "skip", "label": "Skip this step and go on without it"},
                                {"value": "abort", "label": "Stop the run here"}],
                     "default": "abort", "default_label": "Stop the run here", "columns": [], "columns_state": None},
               text="Step t.fit failed (oom): retry, skip or abort?")
# what the SDK adds past the conftest stub: SecondaryButton (7.10), showConfirm and closing confirmation (6.2)
SDK_FORM = """
(() => {
  const w = window.Telegram.WebApp, sdk = window.__sdk, own = {};
  const note = (name) => (...args) => { sdk.calls.push([name, ...args.filter((a) => typeof a !== "function")]); };
  w.SecondaryButton = Object.fromEntries(["setText", "show", "hide", "enable", "disable"]
    .map((m) => [m, note(`SecondaryButton.${m}`)]));
  w.SecondaryButton.onClick = (fn) => { sdk.calls.push(["SecondaryButton.onClick"]); (own.SecondaryButton ||= []).push(fn); };
  w.SecondaryButton.offClick = (fn) => {
    sdk.calls.push(["SecondaryButton.offClick"]);
    own.SecondaryButton = (own.SecondaryButton || []).filter((x) => x !== fn);
  };
  w.enableClosingConfirmation = note("enableClosingConfirmation");
  w.disableClosingConfirmation = note("disableClosingConfirmation");
  sdk.confirm = true;
  w.showConfirm = (message, done) => { sdk.calls.push(["showConfirm", message]); setTimeout(() => done(sdk.confirm), 0); };
  const click = sdk.click;
  sdk.click = (name) => { if (own[name]) { for (const fn of [...own[name]]) fn(); } else { click(name); } };
})();
"""
COOKBOOK = {    # GET /api/cookbooks/stats.hypothesis_test, a subset of its params as written (CookbookDetail validates it)
    "card": {"cookbook_id": HYP, "title": "Hypothesis test", "area": "stats", "version": "1.9.1", "status": "stable",
             "tier_min": "T1"},
    "params": [
        {"name": "paired", "type": "bool", "required": True, "label": "Same units measured in each group?",
         "explain": {"plain": "Yes when the same people are measured under each condition.", "technical": "A paired design."}},
        {"name": "layout", "type": "enum", "values": ["long", "wide"], "required": True, "label": "Table shape",
         "explain": {"plain": "How your table is laid out.", "technical": "long: an arm column; wide: value_columns."},
         "value_labels": {"long": "One row per measurement", "wide": "One column per group"}},
        {"name": "arm_column", "type": "column_ref", "required_if": "params.layout == 'long'", "label": "Group column",
         "explain": {"plain": "The column that says which group each row belongs to.", "technical": "Long layout: the arm."}},
        {"name": "alpha", "type": "float", "default": 0.05, "min": 0.001, "max": 0.2, "label": "Significance level",
         "explain": {"plain": "The false-alarm rate you accept.", "technical": "The two-sided significance level."}},
        {"name": "outcome_name", "type": "string", "default": "primary outcome", "label": "Name of the measure"},
    ],
    "steps": [],
    "body_html": "<p>x</p>",
}


def with_form_sdk(stub: str) -> str:
    return stub + SDK_FORM


def sdk_calls(view, name: str) -> list[list[Any]]:
    return [c for c in view.get("window.__sdk.calls") if c[0] == name]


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
        self.cookbooks: dict[str, Any] = {}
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
        elif path.startswith("/api/cookbooks/"):
            found = self.cookbooks.get(path[len("/api/cookbooks/") :], (404, "not_found", "no such cookbook"))
            if isinstance(found, dict):
                found = CookbookDetail.model_validate(found).model_dump(mode="json")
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
        ("/api/studio", "/api/runs", "/api/gates", "/api/commands", "/api/artifacts", "/api/evidence", "/api/cookbooks")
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


def test_reject_asks_first(lab):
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
    view.clean()


def open_edit(view) -> None:
    view.page.get_by_role("button", name="Edit").click()
    view.until(lambda: view.page.locator("[data-name='stats.hypothesis_test.alpha']").count() == 1, "the edit fields")


def test_the_plan_gates_edit_is_typed_fields_over_the_cookbooks_params_and_sends_them_per_cookbook(lab):
    """UX-4: Edit shows the plan's cookbooks' params (GET /api/cookbooks/{id}) as the form's typed fields, each kept as planned
    until changed; Send the edit is MainButton and sends `changes: {params: {<cookbook>: {<param>: value}}}` with only the
    changed ones, typed (engine/gates.py's edit rule); Cancel goes back to the gate's own action."""
    api = Fake()
    api.gates[GATE] = gate()
    api.cookbooks[HYP] = COOKBOOK
    view = open_gate(lab, api)
    page = view.page
    open_edit(view)
    assert view.text("#main-action") == "Send the edit" and page.locator("#main-action").is_disabled()   # nothing changed yet
    assert page.get_by_role("button", name="Reject").count() == 0
    layout = page.locator(f"[data-name='{HYP}.layout']")
    assert layout.locator("legend").text_content() == "Table shape"
    assert [t.strip() for t in layout.locator(".gate-opt").all_text_contents()] == [
        "Keep as planned", "One row per measurement", "One column per group"]
    assert layout.locator("input:checked + span").text_content() == "Keep as planned"
    assert page.locator(f"[data-name='{HYP}.paired'] .gate-opt").all_text_contents() == ["Keep as planned", "Yes", "No"]
    alpha = page.locator(f"[data-name='{HYP}.alpha'] input")
    assert (alpha.get_attribute("type"), alpha.get_attribute("min"), alpha.get_attribute("max")) == ("number", "0.001", "0.2")
    assert "0.05" in view.text(f"[data-name='{HYP}.alpha'] .gate-default")
    assert page.locator(f"[data-name='{HYP}.alpha'] details").get_attribute("open") is None
    alpha.fill("0.5")                                                        # past max: not a value to send
    assert page.locator("#main-action").is_disabled() and alpha.get_attribute("aria-invalid") == "true"
    alpha.fill("0.01")
    layout.get_by_label("One column per group").check()
    page.locator(f"[data-name='{HYP}.paired']").get_by_label("Yes").check()
    page.locator(f"[data-name='{HYP}.outcome_name'] input").fill("revenue per user")
    page.locator("[data-name=edit-feedback] textarea").fill("Stricter")
    page.locator("#main-action").click()
    posted(view, api)
    assert api.posts[0][1] == {"action": "edit", "payload_sha256": TAG, "feedback": "Stricter", "changes": {"params": {
        HYP: {"alpha": 0.01, "layout": "wide", "paired": True, "outcome_name": "revenue per user"}}}}
    settled(view)
    assert view.text("#main-action") == "Approve plan"                       # read again: the gate's own action
    open_edit(view)
    page.get_by_role("button", name="Cancel").click()
    assert view.text("#main-action") == "Approve plan" and page.get_by_role("button", name="Reject").count() == 1
    view.clean()


PLANNED = {HYP: {"paired": True, "layout": "wide", "alpha": 0.01, "arm_column": "col_1a2b3c4d"}}   # body.params (C.9)


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
@pytest.mark.parametrize("size", [SMALL, WIDE], ids=["360x640", "1280x800"])
def test_the_edit_starts_each_param_at_its_planned_value_and_sends_only_what_differs(lab, tmp_path, size, theme):
    """M7 section 32.16 C.9 (the lead's note of 2026-11-26): a param with a planned value (`body.params`) starts at it, offers
    no "Keep as planned" and names it ("Planned: <value>"); one without keeps "Keep as planned". Send the edit sends only the
    values that differ from the planned ones (a value set back to its planned one is not sent)."""
    api = Fake()
    api.gates[GATE] = gate(body={**BODIES["plan"], "params": PLANNED})
    api.cookbooks[HYP] = COOKBOOK
    view = open_edit_at(lab, api, size=size, theme=theme)
    page = view.page
    layout = page.locator(f"[data-name='{HYP}.layout']")
    assert view.texts(f"[data-name='{HYP}.layout'] .gate-opt span") == ["One row per measurement", "One column per group"]
    assert layout.locator("input:checked + span").text_content() == "One column per group"
    assert view.text(f"[data-name='{HYP}.layout'] .gate-planned") == "Planned: One column per group"
    assert view.texts(f"[data-name='{HYP}.paired'] .gate-opt span") == ["Yes", "No"]
    assert view.text(f"[data-name='{HYP}.paired'] .gate-planned") == "Planned: Yes"
    alpha = page.locator(f"[data-name='{HYP}.alpha'] input")
    assert alpha.input_value() == "0.01" and alpha.get_attribute("placeholder") is None
    assert view.text(f"[data-name='{HYP}.alpha'] .gate-planned") == "Planned: 0.01"
    arm = page.locator(f"[data-name='{HYP}.arm_column'] input")
    assert arm.input_value() == "col_1a2b3c4d"                               # the alias the api shows under redacted
    outcome = page.locator(f"[data-name='{HYP}.outcome_name'] input")        # no planned value: kept as planned
    assert outcome.input_value() == "" and outcome.get_attribute("placeholder") == "Keep as planned"
    assert page.locator(f"[data-name='{HYP}.outcome_name'] .gate-planned").count() == 0
    assert page.locator("#main-action").is_disabled()                        # nothing differs yet
    no_scroll(view, size[0])
    page.screenshot(path=str(harness.shots(tmp_path) / f"gate-edit-planned-{theme}-{size[0]}x{size[1]}.png"), full_page=True)
    alpha.fill("0.02")
    alpha.fill("0.01")                                                       # back to the planned value: nothing to send
    assert page.locator("#main-action").is_disabled()
    alpha.fill("0.02")
    layout.get_by_label("One row per measurement").check()
    page.locator("#main-action").click()
    posted(view, api)
    assert api.posts[0][1] == {"action": "edit", "payload_sha256": TAG,
                               "changes": {"params": {HYP: {"alpha": 0.02, "layout": "long"}}}}
    view.clean()


TEXT_COOKBOOK = {**COOKBOOK, "params": [*COOKBOOK["params"],             # text boxes that send typed() values
    {"name": "claims", "type": "json", "required": True, "label": "Claims"},
    {"name": "strict", "type": "json", "label": "Strict"},
    {"name": "horizon", "type": "duration", "label": "Horizon"},
    {"name": "bands", "type": "list[float]", "label": "Bands"}]}
TEXT_PLANNED = {HYP: {"claims": "42", "strict": "null", "horizon": "P1D",
                       "bands": [0.025, 0.975]}}


def test_an_untouched_text_box_whose_planned_string_parses_as_json_sends_nothing(lab):
    """C.9's "only values that differ from the planned one", for a text box that types what it holds (common.js typed()): a
    planned "42" or "null" reads back as something else, so an untouched param is compared with what
    its control reads, not with the raw planned value. Nothing is sent until one is edited, and then only that one."""
    api = Fake()
    api.gates[GATE] = gate(body={**BODIES["plan"], "params": TEXT_PLANNED})
    api.cookbooks[HYP] = TEXT_COOKBOOK
    view = open_edit_at(lab, api)
    page = view.page
    assert page.locator(f"[data-name='{HYP}.claims'] input").input_value() == "42"
    assert page.locator("#main-action").is_disabled()                        # nothing touched: nothing differs
    page.locator(f"[data-name='{HYP}.claims'] input").fill("43")
    page.locator("#main-action").click()
    posted(view, api)
    assert api.posts[0][1] == {"action": "edit", "payload_sha256": TAG, "changes": {"params": {HYP: {"claims": 43}}}}
    view.clean()


def test_with_the_params_withheld_the_edit_keeps_keep_as_planned(lab):
    """Under local_only the api lists "body.params" in `withheld` and sends none: every param offers "Keep as planned" and
    no planned line (a params object beside the name is not read)."""
    api = Fake()
    api.gates[GATE] = gate(body={**BODIES["plan"], "params": PLANNED}, withheld=["body.params"])
    api.cookbooks[HYP] = COOKBOOK
    view = open_edit_at(lab, api)
    page = view.page
    assert view.texts(f"[data-name='{HYP}.layout'] .gate-opt span")[0] == "Keep as planned"
    assert page.locator(f"[data-name='{HYP}.alpha'] input").get_attribute("placeholder") == "Keep as planned"
    assert page.locator(f"[data-name='{HYP}.alpha'] input").input_value() == "" and page.locator(".gate-planned").count() == 0
    view.clean()


def open_edit_at(lab, api: Fake, **options: Any):
    view = open_gate(lab, api, **options)
    open_edit(view)
    return view


def test_the_edit_shows_a_problem_panel_when_a_cookbook_cannot_be_read_and_retries(lab):
    api = Fake()
    api.gates[GATE] = gate()
    api.cookbooks[HYP] = (503, "unavailable", "the catalogue does not load")
    view = open_gate(lab, api)
    view.page.get_by_role("button", name="Edit").click()
    view.until(lambda: view.page.locator(".gate-edit [data-panel=problem]").count() == 1, "the panel")
    assert view.page.get_attribute(".gate-edit [data-panel=problem]", "data-code") == "unavailable"
    api.cookbooks[HYP] = COOKBOOK
    view.page.get_by_role("button", name="Try again").click()
    view.until(lambda: view.page.locator(f"[data-name='{HYP}.alpha']").count() == 1, "the fields")
    view.clean(HYP)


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


# --- the form (UX-4, M7 §32.11; ADR-0018 1.2) ----------------------------------------------------------------------------------


def open_batch(lab, api: Fake, *items: dict[str, Any], **options: Any):
    api.gates[BATCH] = batch(*items)
    view = open_gate(lab, api, f"/run/{RUN}/gate/{BATCH}", **options)
    view.until(lambda: view.page.locator("[data-kind=questions]").count() == 1, "the batch")
    return view


def target(view, selector: str) -> dict[str, float]:
    return view.page.locator(selector).first.bounding_box()


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
@pytest.mark.parametrize("size", [PHONE, SMALL, WIDE], ids=["390x844", "360x640", "1280x800"])
def test_a_param_item_shows_its_label_plain_line_default_and_a_closed_technical_toggle(lab, tmp_path, size, theme):
    """The label and the plain line first, the default selected and named by its label; under Technical, closed, the technical
    line, the stored text and the param id. No param id, `not_sure` or stored text outside the toggle. Each value names its
    served field; the radios and the toggle are 44 px targets; no horizontal scroll."""
    api = Fake()
    view = open_batch(lab, api, LAYOUT, size=size, theme=theme)
    page = view.page
    item = page.locator("[data-name=layout]")
    assert item.locator("legend").text_content() == "Table shape"
    assert item.locator("legend").get_attribute("title") == "FieldView.label"
    assert view.text("[data-name=layout] .gate-plain") == "How your table is laid out."
    assert item.locator("input:checked").get_attribute("value") == "long"
    assert [t.strip() for t in item.locator(".gate-opt").all_text_contents()] == [
        "One row per measurement", "One column per group", NOT_SURE]
    assert view.text("[data-name=layout] .gate-default") == "Default: One row per measurement"
    tech = item.locator("details")
    assert tech.get_attribute("open") is None and view.text("[data-name=layout] summary").strip() == "Technical"
    inside = tech.locator(".acc-b").text_content()
    assert "long: an arm column; wide: value_columns." in inside and LAYOUT["text"] in inside and f"{HYP}.layout" in inside
    shown = item.inner_text()                                              # what the closed toggle leaves visible
    assert f"{HYP}.layout" not in shown and "not_sure" not in shown and "stored text" not in shown
    assert target(view, "[data-name=layout] .gate-opt")["height"] >= 44
    assert target(view, "[data-name=layout] summary")["height"] >= 44
    page.locator("[data-name=layout] summary").focus()
    page.keyboard.press("Enter")                                           # keyboard reachable
    assert tech.get_attribute("open") == ""
    no_scroll(view, size[0])
    page.screenshot(path=str(harness.shots(tmp_path) / f"form-param-{theme}-{size[0]}x{size[1]}.png"), full_page=True)
    view.clean()


def test_each_type_gets_its_native_control_and_sends_its_typed_value(lab):
    """Enum radios with labels, bool Yes/No, a column select (multiple for column_list), int and float number boxes with min and
    max, a date box, a text box; Send answers sends each by its name, typed: option ids, numbers, the date and text as written,
    the column values (an alias as listed)."""
    api = Fake()
    view = open_batch(lab, api, *TYPED)
    page = view.page
    assert page.locator("[data-name=paired] .gate-opt").all_text_contents()[:2] == ["Yes", "No"]
    arm = page.locator("[data-name=arm_column] select")
    assert arm.get_attribute("multiple") is None
    assert arm.locator("option").all_text_contents() == ["Choose a column", "arm · string",
                                                         f"col_1a2b3c4d · string · {HIDDEN}", "revenue · float"]
    assert page.locator("[data-name=value_columns] select").get_attribute("multiple") is not None
    assert view.text("[data-name=value_columns] .hint") == "Pick one or more"          # an open list box, not a dropdown
    assert page.locator("[data-name=arm_column] .hint").count() == 0
    rows = page.locator("[data-name=rows] input")
    assert [rows.get_attribute(a) for a in ("type", "min", "max", "step")] == ["number", "1", "9", "1"]
    assert rows.input_value() == "5" and page.locator("[data-name=alpha] input").input_value() == "0.05"   # the defaults
    assert page.locator("[data-name=alpha] input").get_attribute("step") == "any"
    assert page.locator("[data-name=start] input[type=date]").count() == 1
    assert page.locator("[data-name=outcome_name] input").input_value() == "primary outcome"
    assert view.text("[data-name=outcome_name] .gate-default") == "Default: primary outcome"     # decoded, not the JSON
    assert page.locator("#main-action").is_disabled()                     # the column and date items wait for a value
    page.locator("[data-name=paired]").get_by_label("Yes").check()
    arm.select_option("col_1a2b3c4d")
    page.locator("[data-name=value_columns] select").select_option(["arm", "revenue"])
    rows.fill("12")
    assert page.locator("#main-action").is_disabled() and rows.get_attribute("aria-invalid") == "true"     # past max
    rows.fill("7")
    page.locator("[data-name=alpha] input").fill("0.01")
    page.locator("[data-name=start] input[type=date]").fill("2026-12-01")
    page.locator("[data-name=outcome_name] input").fill("123")
    page.locator("#main-action").click()
    posted(view, api)
    assert api.posts[0][1] == {"action": "answer", "values": {
        "layout": "long", "paired": "true", "arm_column": "col_1a2b3c4d", "value_columns": ["arm", "revenue"], "rows": 7,
        "alpha": 0.01, "start": "2026-12-01", "outcome_name": "123"}}
    view.clean()


@pytest.mark.parametrize("theme", ["lab-night", "lab-day"])
@pytest.mark.parametrize("size", [SMALL, WIDE], ids=["360x640", "1280x800"])
def test_each_hidden_column_reads_as_its_own_alias_in_the_servers_order(lab, tmp_path, size, theme):
    """F4 (the owner's session, 2026-11-26): two flagged columns used to read alike, "personal-data column (name hidden)".
    Each option names its alias (ColumnChoice.value, M7 §32.3 and §32.4) with the server's label, in the order the server
    sent, and sends that alias; a column shown as written keeps its name alone. No horizontal scroll at 360 px."""
    hidden = [{"input": "sales", "value": "col_99990000", "label": HIDDEN, "dtype": "string"},
              {"input": "sales", "value": "arm", "label": "arm", "dtype": "string"},
              {"input": "sales", "value": "col_1a2b3c4d", "label": HIDDEN, "dtype": "datetime"}]
    shown = [f"col_99990000 · string · {HIDDEN}", "arm · string", f"col_1a2b3c4d · datetime · {HIDDEN}"]
    api = Fake()
    view = open_batch(lab, api, asked("arm_column", fv("column_ref", label="Group column", default="not_sure",
                                                       default_label="not_sure", columns=hidden, columns_state="listed")),
                      asked("value_columns", fv("column_list", label="Group columns", default="not_sure",
                                                default_label="not_sure", columns=hidden, columns_state="listed")),
                      size=size, theme=theme)
    page = view.page
    arm, many = page.locator("[data-name=arm_column] select"), page.locator("[data-name=value_columns] select")
    assert arm.locator("option").all_text_contents() == ["Choose a column", *shown]
    assert many.locator("option").all_text_contents() == shown
    assert [o.get_attribute("value") for o in arm.locator("option").all()] == ["", "col_99990000", "arm", "col_1a2b3c4d"]
    no_scroll(view, size[0])
    page.screenshot(path=str(harness.shots(tmp_path) / f"form-columns-{theme}-{size[0]}x{size[1]}.png"), full_page=True)
    arm.select_option("col_1a2b3c4d")
    many.select_option(["col_99990000", "col_1a2b3c4d"])
    page.locator("#main-action").click()
    posted(view, api)
    assert api.posts[0][1] == {"action": "answer", "values": {"arm_column": "col_1a2b3c4d",
                                                              "value_columns": ["col_99990000", "col_1a2b3c4d"]}}
    view.clean()


def test_the_forms_boxes_and_column_select_are_44_px_targets_on_the_phone(lab):
    api = Fake()
    view = open_batch(lab, api, *TYPED, size=PHONE)
    for name in ("rows", "alpha", "start", "outcome_name"):
        assert target(view, f"[data-name={name}] input")["height"] >= 44, name
    assert target(view, "[data-name=arm_column] select")["height"] >= 44
    view.clean()


def test_an_int_past_the_safe_range_is_refused_not_rounded(lab):
    """An int with no max: 2^53 + 1 would reach the engine as 2^53 through Number(); the box is bounded by the safe range, so it
    reads as invalid and nothing is sent."""
    api = Fake()
    view = open_batch(lab, api, asked("rows", fv("int", label="Rows to sample", default="5", default_label="5")))
    page = view.page
    rows = page.locator("[data-name=rows] input")
    assert (rows.get_attribute("min"), rows.get_attribute("max")) == ("-9007199254740991", "9007199254740991")
    assert view.text("[data-name=rows] .hint") == "a whole number"                     # the hint names no invented limit
    rows.fill("9007199254740993")
    assert page.locator("#main-action").is_disabled() and rows.get_attribute("aria-invalid") == "true"
    rows.fill("9007199254740991")
    page.locator("#main-action").click()
    posted(view, api)
    assert api.posts[0][1] == {"action": "answer", "values": {"rows": 9007199254740991}}
    view.clean()


def test_abort_typed_into_a_free_param_is_text_and_does_not_ask_to_stop(lab):
    """`abort` stops the run only as a failed step's option; typed into a string param it is the value (intake reads only
    `not_sure` there)."""
    api = Fake()
    view = open_batch(lab, api, TYPED[7])
    page = view.page
    page.locator("[data-name=outcome_name] input").fill("abort")
    page.locator("#main-action").click()
    posted(view, api)
    assert page.get_by_role("dialog", name="Stop the run?").count() == 0
    assert api.posts[0][1] == {"action": "answer", "values": {"outcome_name": "abort"}}
    view.clean()


def test_a_free_item_without_a_default_offers_i_dont_know_which_asks_before_it_stops_the_run(lab):
    """A required free-typed param's default is `not_sure` (intake._item): the form offers it by its label, and an answer that
    stops the run (`not_sure`, a failed step's `abort`) asks first; Cancel sends nothing."""
    api = Fake()
    start = TYPED[6]
    view = open_batch(lab, api, start)
    page = view.page
    assert view.text("[data-name=start] .gate-default") == f"Default: {NOT_SURE}"
    page.locator("[data-name=start]").get_by_label(NOT_SURE).check()
    assert page.locator("[data-name=start] input[type=date]").is_disabled() and page.locator("#main-action").is_enabled()
    page.locator("#main-action").click()
    dialog = page.get_by_role("dialog", name="Stop the run?")
    assert dialog.is_visible() and "First day" in dialog.text_content()
    dialog.get_by_role("button", name="Cancel").click()
    assert api.posts == []
    page.locator("#main-action").click()
    page.get_by_role("dialog", name="Stop the run?").get_by_role("button", name="Send and stop").click()
    posted(view, api)
    assert api.posts[0][1] == {"action": "answer", "values": {"start": "not_sure"}}
    view.clean()


def test_a_failed_step_names_the_step_says_why_and_its_stop_default_asks_before_use_the_defaults(lab):
    api = Fake()
    view = open_batch(lab, api, FAILED)
    page = view.page
    item = page.locator("[data-name='1']")
    assert item.locator("legend").text_content() == "Fit the model"
    assert view.text("[data-name='1'] .gate-plain") == "It ran out of memory."
    assert [t.strip() for t in item.locator(".gate-opt").all_text_contents()] == [
        "Try the step again", "Skip this step and go on without it", "Stop the run here"]
    assert item.locator("input:checked").get_attribute("value") == "abort"
    inside = item.locator("details .acc-b").text_content()
    assert "oom" in inside and FAILED["text"] in inside and "Parameter" not in inside
    page.get_by_role("button", name="Use the defaults").click()
    dialog = page.get_by_role("dialog", name="Stop the run?")
    assert "Fit the model" in dialog.text_content() and api.posts == []
    dialog.get_by_role("button", name="Send and stop").click()
    posted(view, api)
    assert api.posts[0][1] == {"action": "answer", "use_defaults": True}
    view.clean()


@pytest.mark.parametrize("state, note", [("not_profiled", "not profiled yet"), ("withheld:local_only", "open it on the PC")])
def test_columns_not_listed_give_the_text_box_and_the_named_note(lab, state, note):
    api = Fake()
    item = asked("arm_column", fv("column_ref", label="Group column", default="not_sure", default_label="not_sure",
                                  columns_state=state))
    view = open_batch(lab, api, item)
    page = view.page
    assert page.locator("[data-name=arm_column] select").count() == 0
    assert note in view.text("[data-name=arm_column] .named-state")
    assert page.locator("[data-name=arm_column] .named-state").get_attribute("data-code") == state.split(":")[0]
    page.locator("[data-name=arm_column] input[type=text]").fill("group")
    page.locator("#main-action").click()
    posted(view, api)
    assert api.posts[0][1] == {"action": "answer", "values": {"arm_column": "group"}}               # a name, as written
    view.clean()


def test_a_draft_param_without_an_explanation_shows_its_name_and_the_named_note(lab):
    api = Fake()
    draft = asked("rows", fv("int", label="rows", plain=None, technical=None, note="no_plain_explanation", param="db.draft.rows",
                             min=1, max=9, default="5", default_label="5"))
    view = open_batch(lab, api, draft)
    assert view.page.locator("[data-name=rows] [data-code=no_plain_explanation]").count() == 1
    assert view.page.locator("[data-name=rows] .gate-plain").count() == 0
    view.clean()


def test_with_the_sdk_use_the_defaults_is_the_secondary_button_and_closing_asks_while_answers_are_unsent(
        lab, telegram_stub, telegram_init_data):
    """SecondaryButton "Use the defaults" (Bot API 7.10) when every open item has a default, and no page button; closing
    confirmation from the first change until the answers are sent; showConfirm before a stop, and "no" sends nothing."""
    api = Fake()
    api.gates[BATCH] = batch(LAYOUT, TYPED[4])
    view = open_gate(lab, api, f"/run/{RUN}/gate/{BATCH}", sdk=with_form_sdk(telegram_stub(telegram_init_data, version="7.10")))
    page = view.page
    view.until(lambda: ["SecondaryButton.setText", "Use the defaults"] in view.get("window.__sdk.calls"), "SecondaryButton set")
    assert ["SecondaryButton.show"] in view.get("window.__sdk.calls")
    assert page.get_by_role("button", name="Use the defaults").count() == 0
    assert ["MainButton.setText", "Send answers"] in view.get("window.__sdk.calls")
    assert sdk_calls(view, "enableClosingConfirmation") == []             # nothing typed yet
    page.locator("[data-name=rows] input").fill("6")
    view.until(lambda: sdk_calls(view, "enableClosingConfirmation") == [["enableClosingConfirmation"]], "closing confirmation")
    page.locator("[data-name=layout]").get_by_label(NOT_SURE).check()
    view.get("(window.__sdk.confirm = false)")
    view.get("window.__sdk.click('MainButton')")
    view.until(lambda: len(sdk_calls(view, "showConfirm")) == 1, "showConfirm")
    assert "Table shape" in sdk_calls(view, "showConfirm")[0][1] and len(sdk_calls(view, "showConfirm")[0][1]) <= 256
    page.wait_for_timeout(200)
    assert api.posts == []
    view.get("(window.__sdk.confirm = true)")
    view.get("window.__sdk.click('MainButton')")
    posted(view, api)
    assert api.posts[0][1] == {"action": "answer", "values": {"layout": "not_sure", "rows": 6}}
    view.until(lambda: len(sdk_calls(view, "disableClosingConfirmation")) >= 1, "closing confirmation off once sent")
    view.get("window.__sdk.click('SecondaryButton')")
    posted(view, api, 2)
    assert api.posts[1][1] == {"action": "answer", "use_defaults": True}  # the default "long" is no stop: no confirm
    assert len(sdk_calls(view, "showConfirm")) == 2              # the refused one and the sent one
    view.clean()


def test_with_an_older_client_or_an_item_without_a_default_there_is_no_secondary_button(lab, telegram_stub, telegram_init_data):
    api = Fake()
    api.gates[BATCH] = batch(LAYOUT)
    view = open_gate(lab, api, f"/run/{RUN}/gate/{BATCH}", sdk=with_form_sdk(telegram_stub(telegram_init_data, version="7.7")))
    view.until(lambda: view.page.get_by_role("button", name="Use the defaults").count() == 1, "the page button")
    assert sdk_calls(view, "SecondaryButton.show") == []
    api.gates[BATCH] = batch(LAYOUT, FREE)
    view = open_gate(lab, api, f"/run/{RUN}/gate/{BATCH}", sdk=with_form_sdk(telegram_stub(telegram_init_data, version="7.10")))
    view.until(lambda: ["MainButton.setText", "Send answers"] in view.get("window.__sdk.calls"), "MainButton set")
    assert sdk_calls(view, "SecondaryButton.show") == [] and view.page.get_by_role("button", name="Use the defaults").count() == 0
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


def test_the_outcome_columns_of_a_wide_table_show_name_type_and_nulls_and_one_note(lab):
    api = Fake()
    api.artifacts[REF] = artifact("table", card=card("dataset.tabular", "text/csv"))
    cols = [{"name": n, "dtype": "float", "pii": False, "masked": False, "n_null": 0, "n_unique": None, "numeric": None}
            for n in ("A", "B")]
    api.previews[REF] = preview(columns=cols, outcome_columns=["A", "B"], flags=None, head=[], tail=[])
    view = open_artifact(lab, api)
    view.until(lambda: view.page.locator(".art-viewer table").count() >= 1, "the preview")
    assert view.texts(".art-viewer .tw:not([hidden]) tbody tr:first-child td") == ["A", "float", "-", "0"]
    assert "not checked" not in view.text(".art-viewer .tw:not([hidden])")
    assert view.text("[data-name=outcome-note]").startswith("These columns hold the values being compared, one per group.")
    view.clean()


@pytest.mark.parametrize(
    "withheld, text",
    [
        ("redacted", "not shown under this project"),
        ("not_profiled", "no profile yet"),
        ("no_preview", "No preview was written"),
        ("before_lock", "Rows are hidden until the plan is approved, so the choices stay blind."),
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
    assert panel.get_attribute("data-claim") == "c1" and "0.42" in panel.text_content()
    source = panel.locator("a")                                   # c35: a readable label, the path in the title only
    assert source.text_content() == "Result · analyst test step · cell 3" and RUN not in panel.text_content()
    assert source.get_attribute("href") == f"#/artifact/{REF}" and source.get_attribute("title") == f"art://{REF} at cell-3"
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
    assert page.locator("[data-item=e2] a").text_content() == "Result · analyst test step"          # c35: no raw path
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
