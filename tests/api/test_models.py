"""The api's models, configuration and route stubs (docs/contracts/M7.md §2.1, §3.1, §3.3, §5.3; W0g).

- `api/models.py` declares exactly §3.3's code block: the same aliases and classes, in its order, with the same fields,
  annotations and defaults. The block is cut from the contract and compared as an AST, so an edit of either side fails here.
- Each model has `contracts/schemas/api_<snake name>.v1.json`, its own schema serialised as in M1 §2.7, and each answer
  model (the body of a §3.2 route's answer) has `contracts/golden/api_<snake name>.v1.json`: one example body, written by
  hand below, serialised the same way. Both are regenerated and compared as bytes; `DSA_WRITE_SCHEMAS=1` rewrites the files
  instead (ADR-0007). Each golden reads back to its example and validates against its schema file.
- The validators' refusals, `ApiConfig` and `ApiDeps` (§2.1; neither key in a repr, C10-5), and the stubs: `add_routes`
  mounts §3.1's eight modules, each with an empty table, `home_view` has §5.3's signature, and nothing under `src` outside
  `api/` imports the api package."""
import ast
import dataclasses
import inspect
import json
import os
import re
import typing
from pathlib import Path

import pytest
from aiohttp import web
from jsonschema import Draft202012Validator
from psycopg import AsyncConnection
from pydantic import ValidationError

from ds_agents import api
from ds_agents.api import models as m
from ds_agents.api import policy, routes
from ds_agents.engine.gates import GatePayload
from ds_agents.plan.ir import Frozen
from ds_agents.render.data_card import data_card

ROOT = Path(__file__).resolve().parent.parent.parent
SCHEMAS = ROOT / "contracts" / "schemas"
GOLDEN = ROOT / "contracts" / "golden"
SRC = ROOT / "src" / "ds_agents"

RUN = "run_01JAAAAAAAAAAAAAAAAAAAAAAA"
GATE = "gate_01JAAAAAAAAAAAAAAAAAAAAAAA"
BATCH = "b_01JAAAAAAAAAAAAAAAAAAAAAAA"
UPLOAD = "up_01JAAAAAAAAAAAAAAAAAAAAAAA"
SHA = "a" * 64
T0 = "2026-11-18T09:00:00Z"
T1 = "2026-11-18T09:05:00Z"

# the body of each §3.2 answer; every other model is a request body, a part of one of these, or the kernel's document
ANSWERS = ("ApiError", "SessionOut", "MeOut", "HomeView", "RunPage", "EventPage", "RunDetail", "GateView", "QuestionBatchView",
           "PlanView", "StepDetail", "CommandView", "Accepted", "DryRunOut", "ProjectList", "ProjectDetail", "CookbookList",
           "CookbookDetail", "CompilePreviewOut", "EvidenceView", "EnginesView", "OpsView", "SettingsView", "ArtifactView",
           "TablePreview", "UploadOut", "RecipeList", "RecipeView")


def snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def serialise(document: dict) -> bytes:
    return (json.dumps(document, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def models() -> dict[str, type[Frozen]]:
    return {name: value for name, value in vars(m).items()
            if isinstance(value, type) and issubclass(value, Frozen) and value.__module__ == m.__name__}


# --- the module is the contract's block --------------------------------------------------------------------------------------


def declarations(source: str) -> tuple[dict[str, str], dict[str, tuple]]:
    """The aliases (name -> expression) and classes (name -> bases, fields with annotation and default) of a module's text."""
    tree = ast.parse(source)
    aliases = {t.id: ast.unparse(n.value) for n in tree.body if isinstance(n, ast.Assign) for t in n.targets}
    classes = {n.name: ([ast.unparse(b) for b in n.bases],
                        [(s.target.id, ast.unparse(s.annotation), s.value and ast.unparse(s.value))
                         for s in n.body if isinstance(s, ast.AnnAssign)])
               for n in tree.body if isinstance(n, ast.ClassDef)}
    aliases.pop("__all__", None)
    return aliases, classes


def contract_block(file: str = "M7.md", start: str = "### 3.3 Models", end: str = "### 3.4 ") -> str:
    text = (ROOT / "docs" / "contracts" / file).read_text(encoding="utf-8")
    section = text[text.index(start):text.index(end)]
    (block,) = re.findall(r"```python\n(.*?)```", section, flags=re.DOTALL)
    return block


def amended_by_32_8(classes: dict[str, tuple]) -> dict[str, tuple]:
    """M7 section 32.8 (Revision 14) replaces section 3.3's `TablePreview` and `TablePreviewDoc` with its first block's classes
    (`PreviewRow`, `TablePreviewDoc`, `PreviewRowView`, `TablePreview`), in the block's order, where `TablePreview` stood."""
    text = (ROOT / "docs" / "contracts" / "M7.md").read_text(encoding="utf-8")
    section = text[text.index("### 32.8 "):text.index("### 32.9 ")]
    _, new = declarations(re.findall(r"```python\n(.*?)```", section, flags=re.DOTALL)[0])
    assert list(new) == ["PreviewRow", "TablePreviewDoc", "PreviewRowView", "TablePreview"]
    out: dict[str, tuple] = {}
    for name, value in classes.items():
        if name == "TablePreview":
            out |= new
        elif name != "TablePreviewDoc":
            out[name] = value
    return out


def amended_by_32_3(classes: dict[str, tuple]) -> dict[str, tuple]:
    """M7 section 32.3 (Revision 14) puts its block's `ValueChoice`, `ColumnChoice` and `FieldView` before section 3.3's
    `QuestionView`, which gains the block's `field` last (every existing field unchanged)."""
    text = (ROOT / "docs" / "contracts" / "M7.md").read_text(encoding="utf-8")
    section = text[text.index("### 32.3 "):text.index("### 32.4 ")]
    _, new = declarations(re.findall(r"```python\n(.*?)```", section, flags=re.DOTALL)[0])
    assert list(new) == ["ValueChoice", "ColumnChoice", "FieldView", "QuestionView"]
    out: dict[str, tuple] = {}
    for name, value in classes.items():
        if name == "QuestionView":
            out |= {added: new[added] for added in ("ValueChoice", "ColumnChoice", "FieldView")}
            value = (value[0], value[1] + new["QuestionView"][1])
        out[name] = value
    return out


def amended_by_32_6_and_32_7(classes: dict[str, tuple]) -> dict[str, tuple]:
    """M7 sections 32.6 and 32.7 (Revision 14, UX-7): `StartRunIn` and `DryRunIn` gain 32.6's fields last; 32.7's
    `CompilePreviewIn` is written out whole, its new `LateChoice` stands before `CompilePreviewOut`, which gains its fields
    last."""
    text = (ROOT / "docs" / "contracts" / "M7.md").read_text(encoding="utf-8")
    _, pin = declarations(re.findall(r"```python\n(.*?)```", text[text.index("### 32.6 "):text.index("### 32.7 ")],
                                     flags=re.DOTALL)[0])
    _, preview = declarations(re.findall(r"```python\n(.*?)```", text[text.index("### 32.7 "):text.index("### 32.8 ")],
                                         flags=re.DOTALL)[0])
    assert list(preview) == ["CompilePreviewIn", "LateChoice", "CompilePreviewOut"]
    out: dict[str, tuple] = {}
    for name, value in classes.items():
        if name in ("StartRunIn", "DryRunIn"):
            value = (value[0], value[1] + pin[name][1])
        elif name == "CompilePreviewIn":
            value = preview[name]
        elif name == "CompilePreviewOut":
            out["LateChoice"] = preview["LateChoice"]
            value = (value[0], value[1] + preview[name][1])
        out[name] = value
    return out


def contract_declarations() -> tuple[dict[str, str], dict[str, tuple]]:
    """M7 section 3.3's block as sections 32.3, 32.6, 32.7 and 32.8 amend it, then M8 section 4.2's, whose trailing
    `# <Class> gains (additive): ...` comments add a field."""
    aliases, classes = declarations(contract_block())
    classes = amended_by_32_8(amended_by_32_6_and_32_7(amended_by_32_3(classes)))
    m8_block = contract_block("M8.md", "### 4.2 `OpsView` additions", "### 4.3 ")
    m8_aliases, m8_classes = declarations(m8_block)
    aliases, classes = aliases | m8_aliases, classes | m8_classes
    gains = re.findall(r"^# (\w+) gains \(additive\): (\w+): (.+?) = (.+)$", m8_block, flags=re.MULTILINE)
    assert len(gains) == 2
    for name, field, annotation, default in gains:
        classes[name][1].append((field, annotation, default))
    return aliases, classes


def test_the_module_declares_exactly_the_contracts_block():
    want_aliases, want_classes = contract_declarations()
    aliases, classes = declarations(Path(m.__file__).read_text(encoding="utf-8"))
    assert list(aliases) == list(want_aliases) and list(classes) == list(want_classes)
    assert aliases == want_aliases
    for name, want in want_classes.items():
        assert classes[name] == want, name
    assert set(models()) == set(want_classes) and set(ANSWERS) | set(OPS_EXAMPLES) <= set(want_classes)
    assert list(aliases)[-1] == "OpsBanner"
    assert set(m.__all__) == set(want_aliases) | set(want_classes)


def test_every_model_is_frozen_and_refuses_an_unknown_field():
    for name, model in models().items():
        assert model.model_config["frozen"] is True and model.model_config["extra"] == "forbid", name
    with pytest.raises(ValidationError, match="surprise"):
        m.CancelIn(mode="now", surprise=1)
    with pytest.raises(ValidationError):
        m.CancelIn().mode = "now"


# --- schemas and goldens (ADR-0007) ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(models()))
def test_schema_file_is_the_generated_one(name):
    path = SCHEMAS / f"api_{snake(name)}.v1.json"
    expected = serialise(models()[name].model_json_schema())
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    # git on Windows may check text files out with CRLF (core.autocrlf); the committed file has LF line ends
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


def run_card(**over) -> dict:
    return {"run_id": RUN, "title": "Is the mean of A different from B", "tier": "T1", "project_id": "sales-2026",
            "status": "running", "status_label": "running", "origin": "console", "data_policy": "cloud_ok", "created_at": T0,
            "updated_at": T1, "finished_at": None, "usd": 0.12, "reserved_usd": 0.03, "cap_usd": 0.5, "needs_you": 0,
            "eta_p50_s": 120.0, "eta_p80_s": 300.0, "eta_source": "prior"} | over


WAITING = {"object": "gate", "id": GATE, "run_id": RUN, "gate_kind": "plan", "title": "Approve the plan",
           "step_id": None, "opened_at": T0, "deadline_at": None}
HEALTH = ({"name": "orchestrator", "state": "up", "age_s": 3.5},
          {"name": "api", "state": "up", "age_s": 1.0, "detail": "live_polling:ios=37"},
          {"name": "probe:noetrix", "state": "absent", "age_s": None})
STEP = {"step_id": "analyst.test", "title": "Welch's t-test", "kind": "agent_task", "agent": "analyst", "desk": "analyst.stats",
        "skills": ["stats.welch"], "inputs": ["run.data", "data_engineer.load.table"], "engine": "claude-sonnet",
        "depends_on": ["data_engineer.load"], "depth": 1, "side_effect_max": "L1", "gated": False, "state": "succeeded",
        "attempt": 1, "started_at": T0, "finished_at": T1, "usd": 0.04, "degradation": None,
        "outputs": [{"name": "result", "ref": f"sales-2026/{RUN}/analyst.test/result", "kind": "result.json", "sha256": SHA}]}
# the same step under local_only: no output hash, the artifact is addressed by its alias (§4, C6-1)
LOCAL_STEP = STEP | {"outputs": [STEP["outputs"][0] | {"sha256": None}]}
# under redacted: a check event's detail is blanked and named (§4; FC-4)
EVENT = {"id": 41, "seq": 7, "ts": T1, "kind": "check.fail", "step_id": "analyst.test", "attempt": 1, "call_seq": None,
         "actor": "orchestrator", "level": "warn", "summary": "stat.assumptions failed",
         "data": {"revision": 1, "attempt": 1, "check_id": "stat.assumptions", "detail": ""},
         "cost": None, "withheld": ["data.detail"]}
LOCAL_EVENT = EVENT | {"summary": "", "data": {}, "withheld": ["summary", "data"]}
# a plan gate under local_only: gate_payload_view's answer, the pre-registration null and named inside the payload (§16.32)
GATE_VIEW = {"gate_id": GATE, "run_id": RUN, "kind": "plan", "status": "open", "hidden": False,
             "payload": {"kind": "plan", "title": "Approve the plan", "prompt": "Approve this plan?", "run_id": RUN,
                         "revision": 2, "step_id": None,
                         "body": {"kind": "plan", "steps": [{"id": "analyst.test", "title": "Welch's t-test", "level": "L1",
                                                             "usd": 0.04, "eta_s": 120.0}],
                                  "side_effects": [], "budget_usd": 0.5, "eta_s": 120.0, "eta_p80_s": 300.0,
                                  "eta_source": "prior", "critic_notes": [], "diff": ["alpha: 0.05 -> 0.01"],
                                  "preregistration": None, "cookbooks": ["stats.hypothesis_test"], "critic_status": "pass"}},
             "payload_sha256": "b" * 64, "default_action": "approve", "deadline_at": None, "created_at": T0,
             "decided_by": None, "decided_at": None, "withheld": ["body.preregistration"]}
PROJECT = {"project_id": "sales-2026", "title": "Sales 2026", "goal": "Monthly sales questions", "data_policy": "cloud_ok",
           "created_at": T0, "runs": 1, "last_run_at": T1, "default": True}
COOKBOOK = {"cookbook_id": "stats.hypothesis_test", "title": "Hypothesis test", "area": "stats", "version": "1.2.0",
            "status": "stable", "tier_min": "T1"}
RECIPE = {"area": "stats", "recipe": {"id": "welch_t", "title": "Welch's t-test", "fit": ["two groups", "unequal variance"]}}
ALIAS = f"sales-2026/{RUN}/analyst.test/result"
# TablePreview.flags (M7 section 32.8): render.data_card's card of the example's three columns
TABLE_FLAGS = data_card({
    "schema_v": 1, "input": "data", "sha256": SHA, "media_type": "text/csv", "n_rows": 1200, "outcome_blind": True,
    "profiler": "dsa_kernel.profile 1.1.0", "image_digest": "sha256:" + "1" * 64, "columns": [
        {"name": "month", "dtype": "string", "role": "categorical", "n_non_null": 1200, "n_null": 0, "n_unique": 12,
         "numeric": None, "pii": []},
        {"name": "email", "dtype": "string", "role": "text", "n_non_null": 1197, "n_null": 3, "n_unique": None, "numeric": None,
         "pii": ["EMAIL_ADDRESS"]},
        {"name": "amount", "dtype": "float", "role": "numeric", "n_non_null": 1199, "n_null": 1, "n_unique": 1100,
         "numeric": {"q25": 10.0, "q50": 20.5, "q75": 31.0, "mean": 21.2, "std": 9.9, "min": 0.5, "max": 99.0}, "pii": []}]},
).model_dump(mode="json")

# one OpsMetrics body (M8 section 4.2) holding one instance of every nested model
OPS_METRICS = {
    "days": 7, "since": T0, "window_usd": 1.25, "month_usd": 4.5,
    "cost": [{"group": "provider", "name": "anthropic", "usd": 1.0, "estimated": True}],
    "latency": [{"role": "analyst", "model": "claude-sonnet", "agent": "analyst", "calls": 40, "ok_calls": 39,
                 "p50_ms": 1800.0, "p95_ms": 6200.0}],
    "cache": [{"provider": "anthropic", "model": "claude-sonnet", "prompt_tokens": 9000, "cache_read_tokens": 6000,
               "cache_write_tokens": 1000, "ratio": 0.67}],
    "errors": [{"name": "provider_timeout", "n": 2}],
    "degradations": [{"name": "noetrix_unavailable", "n": 1}],
    "checks": [{"check_id": "stat.assumptions", "passed": 12, "warned": 1, "failed": 0}],
    "gates": [{"gate_kind": "plan", "opened": 5, "by_owner": 3, "automatic": 1, "timed_out": 0, "rejected": 1, "open_now": 0,
               "p50_wait_s": 120.0, "p90_wait_s": 900.0}],
    "eta": [{"family": "stats.hypothesis_test", "n": 30, "coverage_50": 0.52, "coverage_80": 0.8, "log_error": 0.3,
             "sharpness": 0.9, "prior_share": 0.1}],
    "eta_gate": {"n": 200, "coverage_80": 0.79, "in_band": True},
    "sandbox": [{"profile": "batch", "executions": 50, "oom_kills": 0, "timeouts": 1, "p50_ms": 900.0, "p95_ms": 4000.0,
                 "p50_queued_ms": 20.0}],
    "knowledge": [{"tool": "knowledge.noetrix", "calls": 10, "errors": 1, "p50_ms": 700.0, "p95_ms": 2100.0}],
    "coverage": [{"route": "noetrix", "covered": 8, "partial": 1, "gap": 1}],
    "signals": [{"name": "leakage_suspect", "n": 1}],
    "banners": ["eta_out_of_band"],
    "links": [{"name": "phoenix", "url": "http://127.0.0.1:6006"}],
}
# each M8 section 4.2 model's example: its part of OPS_METRICS
OPS_EXAMPLES: dict[str, dict] = {
    "OpsCost": OPS_METRICS["cost"][0], "OpsLatency": OPS_METRICS["latency"][0], "OpsCache": OPS_METRICS["cache"][0],
    "OpsCount": OPS_METRICS["errors"][0], "OpsCheck": OPS_METRICS["checks"][0], "OpsGate": OPS_METRICS["gates"][0],
    "OpsEta": OPS_METRICS["eta"][0], "OpsEtaGate": OPS_METRICS["eta_gate"], "OpsSandbox": OPS_METRICS["sandbox"][0],
    "OpsKnowledge": OPS_METRICS["knowledge"][0], "OpsCoverage": OPS_METRICS["coverage"][0], "OpsLink": OPS_METRICS["links"][0],
    "OpsMetrics": OPS_METRICS}

# one example body per answer model, as the route would send it
EXAMPLES: dict[str, dict] = {
    "ApiError": {"error": {"code": "conflict", "message": "this page is out of date: reload"}},
    "SessionOut": {"token": "A" * 43, "expires_at": T1},
    "MeOut": {"user_id": 5, "version": "0.7.0", "public_url": None, "session_expires_at": T1,
              "appearance": {"mode": "pinned", "pinned": "noetrix-ink"}, "local": False, "upload_max_bytes": 4294967296},
    "HomeView": {"at": T1, "active": [run_card(status="awaiting_gate", status_label="waiting for your approval", needs_you=1)],
                 "recent": [run_card(status="completed", status_label="completed", finished_at=T1, reserved_usd=0.0)],
                 "waiting": [WAITING], "spend": {"today_usd": 0.15, "cap_usd": 5.0, "warn": False}, "health": list(HEALTH)},
    "RunPage": {"runs": [run_card()], "next_before": RUN},
    "EventPage": {"events": [EVENT, EVENT | {"id": 42, "seq": 8, "kind": "step.completed", "level": "info",
                                             "summary": "analyst.test completed", "data": {"revision": 1},
                                             "withheld": []}], "last_seq": 8},
    "RunDetail": {"run": run_card(), "request_text": "Is the mean of A different from B?", "current_revision": 1,
                  "checks": {"passed": 4, "warned": 1, "failed": 0}, "steps": [STEP], "waiting": [WAITING],
                  "banners": ["noetrix_unavailable"], "published_path": None, "last_seq": 8},
    "GateView": GATE_VIEW | {"status": "edited", "decided_by": "owner:5", "decided_at": T1},
    "QuestionBatchView": {"batch_id": BATCH, "run_id": RUN, "step_id": None, "deadline_at": T1, "open": True, "items": [
        {"question_id": "q_alpha", "name": "alpha", "text": "Which significance level?", "options": [], "default_option": None,
         "consequence": "the default 0.05 is used", "status": "open", "hidden": False, "answer": None},
        {"question_id": "q_tail", "name": "2", "text": "One or two tails?", "default_option": "two",
         "options": [{"id": "one", "label": "One tail"}, {"id": "two", "label": "Two tails"}],
         "consequence": "two tails", "status": "answered", "hidden": False, "answer": "two",
         "field": {"kind": "param", "label": "Tails", "plain": "Whether a difference in either direction counts.",
                   "technical": "sided: two-sided or one-sided alternative.", "note": None, "param": "stats.ab_test.sided",
                   "type": "enum", "min": None, "max": None,
                   "values": [{"value": "one", "label": "One tail"}, {"value": "two", "label": "Two tails"}],
                   "default": "two", "default_label": "Two tails", "columns": [], "columns_state": None}}]},
    "PlanView": {"revision": 2, "parent_revision": 1, "digest": None, "status": "gated", "reason": "the owner's edit",
                 "created_at": T0, "approved_by": None, "locked_at": None, "steps": [LOCAL_STEP], "gate": GATE_VIEW,
                 "ir": None, "withheld": ["digest", "ir", "steps[*].outputs[*].sha256"]},
    "StepDetail": {"step": LOCAL_STEP, "events": [LOCAL_EVENT],
                   "attempts": [{"attempt": 1, "status": "succeeded", "started_at": T0, "finished_at": T1,
                                 "degradation": None, "error_code": None}],
                   "calls": [{"call_seq": 1, "kind": "llm", "name": "analyst", "side_effect": "L0", "status": "ok",
                              "started_at": T0, "finished_at": T1, "usd": 0.04, "model": "claude-sonnet",
                              "tokens": {"prompt": 1200, "completion": 300, "cache": 0, "reasoning": 0}}],
                   "checks": [{"id": "stat.assumptions", "status": "fail", "detail": None}],
                   "cells": [{"call_seq": 2, "code": None, "output": None, "status": "ok", "ms": 840}],
                   "withheld": ["step.outputs[*].sha256", "checks[*].detail", "cells[*].code", "cells[*].output"]},
    "CommandView": {"id": 17, "kind": "start_run", "status": "done", "run_id": RUN, "created_at": T0, "done_at": T1,
                    "result": {"ok": True, "code": "applied", "message": "started", "run_id": RUN}},
    "Accepted": {"command_id": 17, "kind": "start_run", "run_id": RUN},
    "DryRunOut": {"tier": "T1", "confidence": 0.8, "cookbooks": ["stats.hypothesis_test"], "missing_params": [],
                  "estimate": {"cap_usd": 0.5, "eta_p50_s": 120.0, "eta_p80_s": 300.0, "eta_source": "prior"},
                  "data_policy": "cloud_ok"},
    "ProjectList": {"projects": [PROJECT]},
    "ProjectDetail": {"project": PROJECT, "runs": [run_card()], "published_path": "projects/sales-2026"},
    "CookbookList": {"cookbooks": [COOKBOOK]},
    "CookbookDetail": {"card": COOKBOOK, "params": [{"name": "alpha", "type": "float", "default": 0.05}],
                       "steps": [{"id": "analyst.test", "kind": "agent_task"}], "body_html": "<h1>Hypothesis test</h1>"},
    "CompilePreviewOut": {"status": "needs_answers", "digest": None, "steps": [], "messages": ["alpha is missing"]},
    "EvidenceView": {"ref": ALIAS, "bundle": None, "withheld": ["bundle"]},
    "EnginesView": {"profile": "default", "profiles": ["default", "local"], "tiers": {"cheap": ["haiku"], "strong": ["sonnet"]},
                    "roles": {"analyst": "strong"}, "warnings": ["the judge shares a provider with the analyst"]},
    "OpsView": {"at": T1, "health": list(HEALTH), "commands_new": 1, "commands_oldest_s": 0.4, "outbox_pending": 0,
                "outbox_failed": 0, "outbox_oldest_s": None, "runs_active": 1, "steps_running": 2, "metrics": OPS_METRICS},
    "SettingsView": {"values": {"budget.daily_usd": 5, "projects.default": "sales-2026"},
                     "applies_at_restart": ["gates.auto_approve", "questions.timeout_s"]},
    "ArtifactView": {"card": {"ref": ALIAS, "identity": f"sales-2026/sha256/{SHA}", "kind": "figure.png",
                              "media_type": "image/png", "size_bytes": 20480, "run_id": RUN, "step": "analyst.test",
                              "name": "result", "created_at": T1, "published_path": None, "checks_passed": ["fig.readable"]},
                     "viewer": "figure", "content_url": f"/api/artifacts/{ALIAS}/download?exp=1763457000&sig=c2ln&inline=1",
                     "download_url": f"/api/artifacts/{ALIAS}/download?exp=1763457000&sig=c2ln", "html": None, "verify": None},
    "TablePreview": {"ref": ALIAS, "n_rows": 1200, "head": [{"n": 1, "cells": ["2026-01", "***", None]}],
                     "tail": [{"n": 1200, "cells": ["2026-12", "***", "31.0"]}], "flags": TABLE_FLAGS, "columns": [
        {"name": "month", "dtype": "string", "pii": False, "masked": False, "n_null": 0, "n_unique": 12, "numeric": None},
        {"name": "email", "dtype": "string", "pii": True, "masked": True, "n_null": 3, "n_unique": None, "numeric": None},
        {"name": "amount", "dtype": "float64", "pii": False, "masked": False, "n_null": 1, "n_unique": 1100,
         "numeric": {"q25": 10.0, "q50": 20.5, "q75": 31.0, "mean": 21.2, "std": 9.9, "min": 0.5, "max": None}}]},
    "UploadOut": {"upload_id": UPLOAD, "file_name": "sales 2026.csv", "size_bytes": 1048576, "received": 1048576,
                  "status": "finished", "expires_at": T1, "command_id": 18, "withheld": ["file.ref"],
                  "file": {"ref": None, "file_name": "sales 2026.csv", "media_type": "text/csv", "size_bytes": 1048576},
                  "columns_state": "withheld:local_only"},
    "RecipeList": {"recipes": [RECIPE]},
    "RecipeView": RECIPE | {"body_html": "<h2>When to use</h2>"},
}


def test_every_answer_model_has_an_example_and_no_other_file_is_there():
    assert tuple(EXAMPLES) == ANSWERS
    assert {p.name for p in SCHEMAS.glob("api_*.v1.json")} == {f"api_{snake(name)}.v1.json" for name in models()}
    assert {p.name for p in GOLDEN.glob("api_*.v1.json")} == {f"api_{snake(name)}.v1.json"
                                                              for name in ANSWERS + tuple(OPS_EXAMPLES)}


def example_of(name: str) -> dict:
    return EXAMPLES[name] if name in EXAMPLES else OPS_EXAMPLES[name]


@pytest.mark.parametrize("name", ANSWERS + tuple(OPS_EXAMPLES))
def test_golden_file_is_the_generated_one_reads_back_and_fits_its_schema(name):
    model = models()[name]
    example = model.model_validate(example_of(name))
    path = GOLDEN / f"api_{snake(name)}.v1.json"
    expected = serialise(example.model_dump(mode="json"))
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected
    document = json.loads(path.read_text(encoding="ascii"))
    assert model.model_validate(document) == example
    schema = json.loads((SCHEMAS / f"api_{snake(name)}.v1.json").read_text(encoding="ascii"))
    Draft202012Validator(schema).validate(document)


def at(document, path: str) -> list:
    """The values a `withheld` path names (§4): `a.b` descends, `[*]` stands for every index of a list."""
    values = [document]
    for part in path.split("."):
        values = [value[part.removesuffix("[*]")] for value in values]
        if part.endswith("[*]"):
            values = [item for value in values for item in value]
    return values


def withholders(value):
    if isinstance(value, dict):
        if isinstance(value.get("withheld"), list):         # TablePreview.withheld is a reason, not paths
            yield value
        value = list(value.values())
    for item in value if isinstance(value, list) else ():
        yield from withholders(item)


@pytest.mark.parametrize("name", ANSWERS)
def test_every_withheld_path_of_an_example_names_blank_fields_as_section_4_spells_them(name):
    """§4 (:1348-1350): a withheld field is null, `""` or `{}`; inside a list it is named once with `[*]`; a `GateView`
    names paths inside its payload. The goldens are what M7-4 and M7-5 build their notices against."""
    document = models()[name].model_validate(EXAMPLES[name]).model_dump(mode="json")
    for holder in withholders(document):
        root = holder["payload"] if "gate_id" in holder else holder
        for path in holder["withheld"]:
            values = at(root, path)
            assert values and all(value in (None, "", {}) for value in values), (name, path)


def test_the_gate_example_is_what_the_policy_shows_and_a_local_only_example_holds_no_plain_hash():
    for gate in (EXAMPLES["GateView"], EXAMPLES["PlanView"]["gate"]):
        shown = policy.gate_payload_view(gate["payload"], "local_only", run_policy="local_only")
        assert shown == (gate["payload"], tuple(gate["withheld"])) and gate["withheld"]
        assert GatePayload.model_validate(gate["payload"]).model_dump(mode="json") == gate["payload"]
    for name in ("PlanView", "StepDetail"):                 # C6-1; a gate's payload_sha256 is the keyed tag, not SHA
        assert SHA not in json.dumps(EXAMPLES[name]), name
    # AR1: a local_only example names everything section 4 withholds (the walker above checks each named path is blank)
    assert EXAMPLES["PlanView"]["withheld"] == ["digest", "ir", "steps[*].outputs[*].sha256"]
    assert EXAMPLES["StepDetail"]["withheld"] == ["step.outputs[*].sha256", "checks[*].detail", "cells[*].code",
                                                  "cells[*].output"]
    assert all(event["withheld"] == ["summary", "data"] for event in EXAMPLES["StepDetail"]["events"])
    policies = {tuple(event["withheld"]) == ("summary", "data") for event in EXAMPLES["EventPage"]["events"]}
    assert len(policies) == 1                               # one page is one run under one policy


# --- defaults and refusals ---------------------------------------------------------------------------------------------------


def refused(model, **fields):
    with pytest.raises(ValidationError):
        model(**fields)


def test_appearance_defaults_and_theme_ids():
    assert m.Appearance().model_dump() == {"mode": "follow_telegram", "light": "lab-day", "dark": "lab-night", "pinned": None,
                                           "studio_quality": "auto"}
    for theme in ("", "Ledger", "a b", "x" * 41, "../x"):
        refused(m.Appearance, light=theme)
    refused(m.Appearance, mode="auto")
    refused(m.Appearance, studio_quality="ultra")


def test_error_body_takes_a_known_code_and_500_characters():
    assert m.ApiErrorBody(code="busy", message="x" * 500).code == "busy"
    refused(m.ApiErrorBody, code="teapot", message="x")
    refused(m.ApiErrorBody, code="busy", message="x" * 501)


def test_start_run_in_refuses_a_21st_upload_and_takes_uploads_without_a_project():
    ids = tuple(f"up_{n:026d}" for n in range(21))
    assert m.StartRunIn(text="go", uploads=ids[:20]).project_id is None          # the route checks project_id (R3-6)
    assert m.StartRunIn(text="go").uploads == ()
    refused(m.StartRunIn, text="go", uploads=ids)
    refused(m.StartRunIn, text="go", uploads=("up_short",))
    refused(m.StartRunIn, text="go", uploads=(f"art://sales-2026/sha256/{SHA}",))
    refused(m.StartRunIn, text="go", tier="T9")
    refused(m.StartRunIn, text="go", project_id="Sales 2026")


def test_start_run_in_takes_params_only_with_a_cookbook_and_the_refusal_names_params():
    pinned = m.StartRunIn(text="go", cookbook="stats.hypothesis_test", params={"alpha": 0.05})
    assert (pinned.cookbook, pinned.params) == ("stats.hypothesis_test", {"alpha": 0.05})
    assert m.StartRunIn(text="go").params == {} and m.StartRunIn(text="go").cookbook is None
    with pytest.raises(ValidationError) as err:
        m.StartRunIn(text="go", params={"alpha": 0.05})
    assert [e["loc"] for e in err.value.errors()] == [("params",)]                 # the route's 400 names `params`
    refused(m.StartRunIn, text="go", cookbook="Not An Id")
    refused(m.StartRunIn, text="go", cookbook="stats.hypothesis_test", params={"Bad-Name": 1})
    assert m.DryRunIn(text="go", cookbook="stats.hypothesis_test").cookbook == "stats.hypothesis_test"
    refused(m.CompilePreviewIn, uploads=tuple(f"up_{n:026d}" for n in range(21)))


@pytest.mark.parametrize("text", ["", "   \n", "x" * 4097])
def test_start_run_in_keeps_start_runs_text_rule(text):
    refused(m.StartRunIn, text=text)
    assert m.StartRunIn(text=" " + "x" * 4096 + " ").text.strip() == "x" * 4096


@pytest.mark.parametrize("fields", [
    {"action": "approve", "payload_sha256": SHA},
    {"action": "edit", "payload_sha256": SHA, "changes": {"alpha": 0.05}, "feedback": "use 0.05"},
    {"action": "reject", "payload_sha256": SHA, "feedback": "no"},
    {"action": "choose", "payload_sha256": SHA, "option": "welch"},
    {"action": "answer", "question_id": "q_tail", "option": "two"},
    {"action": "answer", "values": {"alpha": 0.05, "2": "two"}},
    {"action": "answer", "use_defaults": True},
])
def test_gate_action_in_accepts(fields):
    assert m.GateActionIn(**fields).action == fields["action"]


@pytest.mark.parametrize("fields", [
    {"action": "approve"},                                                       # a gate action needs the tag
    {"action": "choose", "option": "welch"},
    {"action": "approve", "payload_sha256": SHA, "question_id": "q_tail"},       # and none of the answer fields
    {"action": "approve", "payload_sha256": SHA, "values": {"alpha": 0.05}},
    {"action": "reject", "payload_sha256": SHA, "use_defaults": True},
    {"action": "approve", "payload_sha256": SHA, "option": "welch"},             # option is choose's, or an answer's
    {"action": "answer"},                                                        # an answer holds exactly one form
    {"action": "answer", "question_id": "q_tail"},
    {"action": "answer", "option": "two"},
    {"action": "answer", "values": {"alpha": 0.05}, "use_defaults": True},
    {"action": "answer", "question_id": "q_tail", "option": "two", "values": {"alpha": 0.05}},
    {"action": "answer", "question_id": "q_tail", "option": "two", "use_defaults": True},
    {"action": "answer", "question_id": "q_tail", "values": {"alpha": 0.05}},
    {"action": "answer", "question_id": "q_tail", "use_defaults": True},
    {"action": "answer", "use_defaults": True, "payload_sha256": SHA},           # and no gate field
    {"action": "answer", "use_defaults": True, "changes": {"alpha": 0.05}},
    {"action": "answer", "use_defaults": True, "feedback": "x"},
    {"action": "reject", "payload_sha256": SHA, "feedback": "x" * 501},
    {"action": "approve", "payload_sha256": "A" * 64},
    {"action": "defer", "payload_sha256": SHA},
    {"action": "answer", "values": {"alpha": float("nan")}},                     # Json: finite numbers only
])
def test_gate_action_in_refuses(fields):
    refused(m.GateActionIn, **fields)


def test_small_request_bodies():
    assert m.CancelIn().mode == "drain"
    refused(m.CancelIn, mode="hard")
    assert m.ForkIn(at_step="analyst.test").params == {}
    refused(m.ForkIn)
    assert m.DryRunIn(text="x", attachments=20).project_id is None and m.DryRunIn(text="x").attachments == 0
    refused(m.DryRunIn, text="x", attachments=21)
    refused(m.DryRunIn, text="x", attachments=-1)
    assert m.CompilePreviewIn().model_dump() == {"params": {}, "tier": "T1", "project_id": None, "uploads": ()}
    assert m.SettingIn(key="budget.daily_usd", value=5).value == 5
    refused(m.SettingIn, key="engines.profile", value="local")
    refused(m.SettingIn, key="budget.daily_usd", value=float("inf"))


def test_project_in_needs_a_field_and_keeps_the_bounds():
    refused(m.ProjectIn)
    assert m.ProjectIn(goal="").goal == ""                                       # an empty goal is a field given
    assert m.ProjectIn(title="x" * 120, goal="g" * 2000, data_policy="local_only").data_policy == "local_only"
    refused(m.ProjectIn, title="")
    refused(m.ProjectIn, title="x" * 121)
    refused(m.ProjectIn, goal="g" * 2001)
    refused(m.ProjectIn, data_policy="public")


@pytest.mark.parametrize("name", ["a/b.csv", "a\\b.csv", ".env", "..", "a\x00b", "a\nb.csv", "a\x7fb", "a\x85b", "", "x" * 256])
def test_upload_in_refuses_a_file_name(name):
    refused(m.UploadIn, file_name=name, size_bytes=1)


def test_upload_in_takes_a_plain_name_in_nfc_and_keeps_the_bounds():
    upload = m.UploadIn(file_name="café sales 2026.csv", size_bytes=1)
    assert upload.file_name == "café sales 2026.csv" and upload.sha256 is None and upload.request is None
    assert m.UploadIn(file_name="x" * 255, size_bytes=1, request="r" * 1024, sha256=SHA, project_id="sales-2026")
    refused(m.UploadIn, file_name="a.csv", size_bytes=0)
    refused(m.UploadIn, file_name="a.csv", size_bytes=1, request="r" * 1025)
    refused(m.UploadIn, file_name="a.csv", size_bytes=1, sha256="xyz")


def test_upload_out_defaults_and_id():
    out = m.UploadOut(upload_id=UPLOAD, file_name="a.csv", size_bytes=9, received=0, status="open", expires_at=T1)
    assert (out.chunk_bytes, out.command_id, out.file, out.withheld) == (8_388_608, None, None, ())
    refused(m.UploadOut, upload_id=RUN, file_name="a.csv", size_bytes=9, received=0, status="open", expires_at=T1)
    refused(m.UploadOut, upload_id=UPLOAD, file_name="a.csv", size_bytes=9, received=0, status="open",
            expires_at="2026-11-18T09:05:00")                                    # a time carries its zone


def rows(first: int, last: int, cells: tuple = ("x", None)) -> tuple[dict, ...]:
    return tuple({"n": n, "cells": cells} for n in range(first, last + 1))


def test_table_preview_doc_holds_a_head_and_a_tail_of_at_most_25_rows_of_cells_of_64_characters():
    doc = m.TablePreviewDoc(sha256=SHA, columns=("a", "b"), masked=("b",), n_rows=1000, head=rows(1, 25, ("x" * 64, "***")),
                            tail=rows(976, 1000))
    assert (len(doc.head), len(doc.tail), doc.tail[-1].n) == (25, 25, 1000)
    for fields in (dict(n_rows=1000, head=rows(1, 26), tail=()),                        # a head of 26
                   dict(n_rows=1000, head=rows(1, 10), tail=rows(975, 1000)),           # a tail of 26
                   dict(n_rows=5, head=rows(2, 5), tail=()),                            # a head not from 1
                   dict(n_rows=5, head=rows(1, 2) + rows(4, 4), tail=()),               # a head with a gap
                   dict(n_rows=5, head=rows(1, 6), tail=()),                            # a head past n_rows
                   dict(n_rows=20, head=rows(1, 10), tail=rows(11, 19)),                # a tail not ending at n_rows
                   dict(n_rows=20, head=rows(1, 10), tail=rows(10, 20)),                # a tail overlapping the head
                   dict(n_rows=20, head=rows(1, 10), tail=rows(12, 15) + rows(17, 20)),  # a tail with a gap
                   dict(n_rows=1, head=rows(1, 1, ("x" * 65, None)), tail=()),          # a 65-character cell
                   dict(n_rows=1, head=rows(1, 1, ("x",)), tail=()),                    # a row of another width
                   dict(n_rows=1, head=({"n": 0, "cells": ("x", None)},), tail=())):    # a row number below 1
        refused(m.TablePreviewDoc, sha256=SHA, columns=("a", "b"), masked=(), **fields)
    assert m.TablePreviewDoc(sha256=SHA, columns=("a",), masked=(), n_rows=0, head=(), tail=()).n_rows == 0
    split = m.TablePreviewDoc(sha256=SHA, columns=("a", "b"), masked=(), n_rows=21, head=rows(1, 10), tail=rows(12, 21))
    assert split.tail[0].n == 12


def test_views_refuse_an_unknown_status_and_a_malformed_id():
    refused(m.RunCard, **run_card(status="sleeping"))
    refused(m.RunCard, **run_card(run_id="run_1"))
    refused(m.RunCard, **run_card(origin="api"))
    refused(m.GateView, **GATE_VIEW | {"kind": "budget"})
    refused(m.GateView, **GATE_VIEW | {"gate_id": BATCH})
    refused(m.GateView, **GATE_VIEW | {"object": "questions"})
    refused(m.QuestionBatchView, batch_id=GATE, run_id=RUN, step_id=None, items=(), deadline_at=None, open=False)
    refused(m.EventView, **EVENT | {"level": "fatal"})
    assert m.GateView(**GATE_VIEW).object == "gate" and m.EventView(**EVENT | {"withheld": ()}).withheld == ()


# --- ApiConfig, ApiDeps, DEPS (§2.1) -----------------------------------------------------------------------------------------

INITDATA_KEY = bytes(range(32))
TAG_KEY = bytes(range(100, 132))


def config(**over) -> api.ApiConfig:
    return api.ApiConfig(**{"initdata_key": INITDATA_KEY, "tag_key": TAG_KEY, "owner_id": 5, "public_url": None} | over)


def test_api_config_has_the_contracts_fields_and_defaults_and_is_frozen():
    fields = {f.name: (f.type, f.default, f.repr) for f in dataclasses.fields(api.ApiConfig)}
    missing = dataclasses.MISSING
    assert fields == {
        "initdata_key": ("bytes", missing, False), "tag_key": ("bytes", missing, False),
        "owner_id": ("int", missing, True), "public_url": ("str | None", missing, True),
        "initdata_max_age_s": ("int", 3600, True), "session_ttl_s": ("int", 43200, True), "max_streams": ("int", 8, True),
        "upload_max_bytes": ("int", 4 * 1024**3, True), "upload_max_open": ("int", 4, True),
        "upload_ttl_s": ("int", 86400, True), "upload_disk_floor_gib": ("int", 5, True)}
    with pytest.raises(dataclasses.FrozenInstanceError):
        config().owner_id = 6
    assert callable(api.ApiConfig.from_env)  # M7-1's (FC-11)


def test_neither_key_is_in_a_repr_of_the_config_or_the_deps():
    """C10-5: not as hex, not as a bytes repr."""
    deps = api.ApiDeps(config=config(), pool=None, conninfo="dbname=x")
    for text in (repr(config()), repr(deps)):
        for key in (INITDATA_KEY, TAG_KEY):
            assert key.hex() not in text and repr(key) not in text and repr(key)[2:-1] not in text
        assert "initdata_key" not in text and "tag_key" not in text and "owner_id=5" in text


def test_api_deps_fields_and_the_app_key():
    assert [(f.name, f.type) for f in dataclasses.fields(api.ApiDeps)] == [
        ("config", "ApiConfig"), ("pool", "AsyncConnectionPool"), ("conninfo", "str"), ("counters", "dict[str, int]")]
    one, two = (api.ApiDeps(config=config(), pool=None, conninfo="") for _ in range(2))
    assert one.counters == {} and one.counters is not two.counters
    with pytest.raises(dataclasses.FrozenInstanceError):
        one.conninfo = "x"
    assert isinstance(api.DEPS, web.AppKey)
    app = web.Application()
    app[api.DEPS] = one
    assert app[api.DEPS] is one


def imports_of(path: Path, root: Path = SRC) -> list[str]:
    """Every module (`import a.b`) and name (`from a import b` gives `a.b`) a file imports, absolute: a relative import is
    resolved against the file's package under `root`."""
    package = ".".join(path.relative_to(root.parent).with_suffix("").parts[:-1])
    names = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = ".".join(package.split(".")[:len(package.split(".")) - node.level + 1]) if node.level else ""
            module = ".".join(part for part in (base, node.module) if part)
            names += [f"{module}.{alias.name}" for alias in node.names]
    return names


def test_the_package_module_imports_no_route_module_and_no_server():
    """FC-11: the stubs and M7-1's server import `ApiConfig`, `ApiDeps` and `DEPS` without a cycle."""
    names = imports_of(SRC / "api" / "__init__.py")
    assert not [n for n in names if n.startswith("ds_agents.api.")]


def api_imports(root: Path) -> list[str]:
    """`file: name` for each import of the api package outside `api/`, less the one module §11 names: `ds_agents.api.policy`
    (M7-13's send_artifact handler reads `effective_policy` and `blob_flags` there; §4, O1-SEND). The two commands that
    are the api's own are skipped: `cli_serve.py` (§2.1: `dsa serve api` runs `ds_agents.api.server.serve(ApiConfig.from_env())`)
    and `cli_console.py` (§2.8: it signs with the api's own recipe, one copy)."""
    return [f"{path.relative_to(root).as_posix()}: {name}"
            for path in sorted(root.rglob("*.py")) if "api" not in path.relative_to(root).parts[:1]
            if path.relative_to(root).as_posix() not in ("cli_serve.py", "cli_console.py")
            for name in imports_of(path, root) if name == "ds_agents.api" or name.startswith("ds_agents.api.")
            if name != "ds_agents.api.policy" and not name.startswith("ds_agents.api.policy.")]


def test_nothing_under_src_outside_the_api_package_imports_it_but_its_policy_module(tmp_path):
    assert api_imports(SRC) == []
    engine = tmp_path / "ds_agents" / "engine"
    engine.mkdir(parents=True)
    (engine / "console_commands.py").write_bytes(b"from ds_agents.api.policy import blob_flags\nfrom ..api import policy\n")
    (engine / "other.py").write_bytes(b"import ds_agents.api\nfrom ds_agents.api import models\nfrom ..api.routes import core\n")
    assert api_imports(tmp_path / "ds_agents") == [
        "engine/other.py: ds_agents.api", "engine/other.py: ds_agents.api.models", "engine/other.py: ds_agents.api.routes.core"]


# --- the route stubs (§3.1, §5.3) --------------------------------------------------------------------------------------------

MODULES = ("ds_agents.api.routes.core", "ds_agents.api.routes.catalogue", "ds_agents.api.routes.admin",
           "ds_agents.api.routes.artifacts", "ds_agents.api.routes.recipes", "ds_agents.api.sse", "ds_agents.api.uploads",
           "ds_agents.api.studio")


# The packages that own these modules fill their tables and may add a `setup` hook (the lead's W0g ruling 10), so these
# tests pin the shape and `add_routes`, not the stubs' emptiness (the lead's pre-step before M7-2a and M7-3, 2026-11-18).
def test_the_route_modules_are_listed_in_the_contracts_order_each_with_a_table_and_at_most_a_callable_hook():
    assert tuple(module.__name__ for module in routes.MODULES) == MODULES
    for module in routes.MODULES:
        assert isinstance(module.routes, web.RouteTableDef), module.__name__
        assert callable(getattr(module, "setup", print)), module.__name__


def test_add_routes_mounts_nothing_but_the_tables(monkeypatch):
    for module in routes.MODULES:
        monkeypatch.setattr(module, "routes", web.RouteTableDef())
    app = web.Application()
    assert routes.add_routes(app) is None
    assert list(app.router.routes()) == [] and list(app.router.resources()) == []


def test_add_routes_adds_the_tables_in_order(monkeypatch):
    """Once a package fills its table, `add_routes` mounts it: here two tables each get one route, restored afterwards."""
    async def handler(request):
        raise AssertionError("never called")

    for module in routes.MODULES:
        monkeypatch.setattr(module, "routes", web.RouteTableDef())
    first, last = routes.MODULES[0], routes.MODULES[-1]
    for module, path in ((first, "/api/first"), (last, "/api/last")):
        table = web.RouteTableDef()
        table.get(path)(handler)
        monkeypatch.setattr(module, "routes", table)
    app = web.Application()
    routes.add_routes(app)
    assert [r.resource.canonical for r in app.router.routes() if r.method == "GET"] == ["/api/first", "/api/last"]


def test_home_view_has_the_frozen_signature():
    from ds_agents.api.routes import core

    assert inspect.iscoroutinefunction(core.home_view)
    assert list(inspect.signature(core.home_view).parameters) == ["conn", "deps"]
    assert typing.get_type_hints(core.home_view) == {"conn": AsyncConnection, "deps": api.ApiDeps, "return": m.HomeView}


# --- M8 additions: the M7 bodies still validate, the ops_metrics stub ---------------------------------------------------------


def test_m7_bodies_still_validate():
    ops_body = {k: v for k, v in EXAMPLES["OpsView"].items() if k != "metrics"}
    view, card = m.OpsView.model_validate(ops_body), m.RunCard.model_validate(run_card())
    assert view.metrics is None and card.eta_owner_wait is False
    for model, body, name in ((m.OpsView, ops_body, "ops_view"), (m.RunCard, run_card(), "run_card")):
        schema = json.loads((SCHEMAS / f"api_{name}.v1.json").read_text(encoding="ascii"))
        Draft202012Validator(schema).validate(json.loads(model.model_validate(body).model_dump_json()))
        Draft202012Validator(schema).validate(body)


def test_ops_metrics_keeps_the_frozen_signature_refuses_a_bad_window_and_is_no_route_module():
    import asyncio

    from ds_agents.api.routes import ops_data
    assert inspect.iscoroutinefunction(ops_data.ops_metrics) and ops_data not in routes.MODULES
    params = inspect.signature(ops_data.ops_metrics).parameters
    assert list(params) == ["conn", "days", "health"]
    assert params["days"].kind is params["health"].kind is inspect.Parameter.KEYWORD_ONLY
    with pytest.raises(ValueError):                       # M8-2: days is checked before conn is used
        asyncio.run(ops_data.ops_metrics(None, days=0, health=()))
