"""Pinning a cookbook from the console, and the compile preview with files (docs/contracts/M7.md §32.4, §32.6, §32.7;
ADR-0018 3.2, 3.4; UX-7).

- `POST /api/runs` and `POST /api/requests/dry_run`: `cookbook` names a `stable`, `tier_min: T1` cookbook of the mounted
  catalogue, else 400 naming `cookbook`; `params` without `cookbook` is 400 naming `params`; a `tier` other than null or `T1`
  with a cookbook is 400 naming `tier`. Nothing is written on a refusal. `StartRunIn.params` pass §32.4's mapping over the named
  uploads' profiles (under `redacted` only). A pinned dry run runs no rules: `cookbooks` is the pin, `confidence` null.
- `POST /api/cookbooks/{id}/compile_preview` with `uploads` binds the requires entries to the uploads' `RunFile`s as intake
  would (kind by `kind_for`, the real sha256); a file that cannot bind is `invalid` with `cookbook_unbindable: <C005 message>`.
  The answer carries the plan's compile-time `choices` and its `late_choices`.
- The agreement test: for `stats.hypothesis_test` and a two-arm CSV upload, the preview and the pinned run's first plan have
  equal step ids, equal choices and equal late slots (`select` is late).

Hermetic: `test_routes_core.Db` cans every statement; the catalogue is the repository's tree as section 8.1 mounts it;
`preview.profile_of` is `test_routes_gates`' fake."""
from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from ds_agents.agents import intake
from ds_agents.agents.intake import IntakeProgram, T1Support
from ds_agents.api import policy, uploads
from ds_agents.api.models import CompilePreviewOut, DryRunOut
from ds_agents.api.routes import catalogue as routes_catalogue
from ds_agents.api.routes import core
from ds_agents.artifacts import rows_viewed
from ds_agents.budget.kinds import load_ledger_kinds
from ds_agents.cli_cookbook import IMAGE, _context, _snapshot
from ds_agents.payloads import Ingest, StartRun
from ds_agents.plan.compiler import late_choices
from ds_agents.policy import data_policy
from ds_agents.policy.data_policy import column_alias
from tests.agents.test_intake import Fake, snap
from tests.agents.test_intake_t1 import T1Ctx, stored
from tests.api import support, test_routes_core, test_routes_gates
from tests.api.support import OWNER_ID, client_for, make_deps
from tests.api.test_routes_core import IDEM, MS, SENTINEL, TOKEN, Db, message, post
from tests.api.test_routes_gates import COLUMNS, FLAGGED, SHA
from tests.engine.support import MemoryBlobs

HYP = "stats.hypothesis_test"
UPLOAD = "up_01JAAAAAAAAAAAAAAAAAAAAAAA"
catalogue = test_routes_core.catalogue                                   # the fixtures, by their names
profiles = test_routes_gates.profiles
TWO_ARMS = {"paired": False, "layout": "long", "outcome_type": "continuous", "arm_column": "arm", "outcome_column": "revenue"}


@pytest.fixture(autouse=True)
def watch(caplog) -> Iterator[list[str]]:
    caplog.set_level(logging.DEBUG)
    values: list[str] = [TOKEN, SENTINEL, FLAGGED]
    yield values
    assert support.leaks(caplog, values) == []


def ingest(media_type: str = "text/csv", name: str = "sales.csv", sha: str = SHA) -> dict:
    return Ingest(inbox_path=f"uploads/{UPLOAD}/{name}", file_name=name, size_bytes=120, sha256=sha, media_type=media_type,
                  source="upload", project_id="demo").model_dump(mode="json")


def upload_reads(policy_: str = "redacted", **more: Any) -> dict[str, list]:
    return {uploads._INGEST: [("done", ingest())], policy._PROJECT: [(policy_,)], core.SQL_DEDUPE: [],
            core.SQL_INSERT: [(7, MS)], **more}


@pytest.fixture
def mounted(catalogue, profiles, monkeypatch) -> dict[str, Any]:
    """`profiles` with the catalogue still mounted (`profiles` moves DS_AGENTS_HOME to a CAS under the test's tmp_path)."""
    async def mounted_catalogue():
        return catalogue
    monkeypatch.setattr(core, "_mounted", mounted_catalogue)
    return profiles


async def start(db: Db, body: dict) -> tuple[int, Any]:
    async with client_for(make_deps(db)) as client:
        return await post(client, "/api/runs", body, idem=IDEM)


# --- POST /api/runs (§32.6) ---------------------------------------------------------------------------------------------------


async def test_a_pinned_start_run_carries_the_cookbook_and_params_into_the_command(catalogue):
    db = Db({core.SQL_DEDUPE: [], core.SQL_INSERT: [(7, MS)]})
    body = {"text": "compare the arms", "project_id": "demo", "cookbook": HYP, "params": {"alpha": 0.05, "paired": False}}
    assert (await start(db, body))[0] == 202
    kind, _, written, actor, _ = db.calls[-1][1]
    assert (kind, written.obj, actor) == ("start_run", StartRun(
        text="compare the arms", project_id="demo", cookbook=HYP, params={"alpha": 0.05, "paired": False}).model_dump(
        mode="json"), f"console:{OWNER_ID}")
    assert db.queries() == [core.SQL_DEDUPE, core.SQL_INSERT]                    # no alias posted: nothing more is read
    tiered = Db({core.SQL_DEDUPE: [], core.SQL_INSERT: [(8, MS)]})
    assert (await start(tiered, body | {"tier": "T1"}))[0] == 202


@pytest.mark.parametrize(("body", "field"), [
    ({"params": {"alpha": 0.05}}, "params"),
    ({"cookbook": "nope.nope"}, "cookbook"),
    ({"cookbook": "db.select_engine"}, "cookbook"),                             # a draft
    ({"cookbook": "ml.tabular_classification"}, "cookbook"),                    # a draft with tier_min T2
    ({"cookbook": "Not An Id"}, "cookbook"),
    ({"cookbook": HYP, "tier": "T2"}, "tier"),
    ({"cookbook": HYP, "tier": "T0"}, "tier"),
])
async def test_a_pin_that_is_not_a_stable_t1_cookbook_is_400_naming_its_field_and_writes_nothing(catalogue, body, field):
    db = Db({core.SQL_DEDUPE: [], core.SQL_INSERT: [(7, MS)]})
    assert message(await start(db, {"text": "go", "project_id": "demo", **body})) == (
        400, "bad_request", f"invalid or unknown field: {field}")
    assert db.queries() == []


async def test_a_deprecated_pin_is_400_naming_cookbook_and_writes_nothing(catalogue, monkeypatch):
    loaded = catalogue.cookbooks[HYP]
    deprecated = replace(catalogue, cookbooks={
        **catalogue.cookbooks, HYP: loaded.model_copy(update={"spec": loaded.spec.model_copy(update={"status": "deprecated"})})})

    async def mounted_catalogue():
        return deprecated
    monkeypatch.setattr(core, "_mounted", mounted_catalogue)
    db = Db({core.SQL_DEDUPE: [], core.SQL_INSERT: [(7, MS)]})
    assert message(await start(db, {"text": "go", "project_id": "demo", "cookbook": HYP})) == (
        400, "bad_request", "invalid or unknown field: cookbook")
    assert db.queries() == []


async def test_a_posted_alias_of_a_flagged_column_param_is_stored_as_the_real_name(mounted):
    alias = column_alias(FLAGGED)
    db = Db(upload_reads())
    params = {"arm_column": alias, "outcome_column": "revenue", "outcome_name": alias, "layout": "long"}
    body = {"text": "go", "project_id": "demo", "uploads": [UPLOAD], "cookbook": HYP, "params": params}
    assert (await start(db, body))[0] == 202
    written = db.calls[-1][1][2].obj
    assert written["params"] == params | {"arm_column": FLAGGED}                # a string param keeps what was typed
    assert written["files"][0]["ref"] == f"art://demo/sha256/{SHA}" and mounted["calls"] == [("demo", SHA)]


async def test_an_ambiguous_alias_is_400_naming_the_param_and_writes_nothing(mounted, monkeypatch):
    monkeypatch.setattr(data_policy, "_hash8", lambda s: "deadbeef")
    mounted[SHA] = ({"sha256": SHA, "columns": list(COLUMNS)}, frozenset({FLAGGED, "arm"}), True)
    db = Db(upload_reads())
    body = {"text": "go", "project_id": "demo", "uploads": [UPLOAD], "cookbook": HYP, "params": {"arm_column": "col_deadbeef"}}
    assert message(await start(db, body)) == (400, "bad_request", "column_ref_ambiguous: params.arm_column")
    assert core.SQL_INSERT not in db.queries() and core.SQL_DEDUPE not in db.queries()


@pytest.mark.parametrize(("policy_", "binders"), [("cloud_ok", []), ("cloud_ok", [("cloud_ok",)]), ("local_only", [])])
async def test_nothing_is_mapped_unless_the_project_or_a_run_binding_the_file_is_redacted(mounted, policy_, binders):
    alias = column_alias(FLAGGED)
    db = Db(upload_reads(policy_, **{policy._BINDERS: binders}))
    body = {"text": "go", "project_id": "demo", "uploads": [UPLOAD], "cookbook": HYP, "params": {"arm_column": alias}}
    assert (await start(db, body))[0] == 202
    assert db.calls[-1][1][2].obj["params"] == {"arm_column": alias} and mounted["calls"] == []


async def test_an_alias_is_mapped_in_a_cloud_ok_project_when_a_redacted_run_binds_the_file(mounted):
    """M7 §32.11 (2026-11-26): GET /api/uploads/{id} aliases a file's columns under file.ref's judge (the strictest of the
    project and every run binding the file), so the start maps them back under that same judge, not the project's alone."""
    alias = column_alias(FLAGGED)
    db = Db(upload_reads("cloud_ok", **{policy._BINDERS: [("redacted",)]}))
    body = {"text": "go", "project_id": "demo", "uploads": [UPLOAD], "cookbook": HYP, "params": {"arm_column": alias}}
    assert (await start(db, body))[0] == 202
    assert db.calls[-1][1][2].obj["params"] == {"arm_column": FLAGGED} and mounted["calls"] == [("demo", SHA)]


# --- POST /api/requests/dry_run (§32.6) ---------------------------------------------------------------------------------------


async def test_a_pinned_dry_run_runs_no_rules_and_names_the_pin(catalogue, monkeypatch):
    def no_rules(*args, **kwargs):
        raise AssertionError("a pinned dry run ran the rules")
    monkeypatch.setattr(core, "rules_classification", no_rules)
    db = Db({policy._PROJECT: [("cloud_ok",)]})
    async with client_for(make_deps(db)) as client:
        status, body = await post(client, "/api/requests/dry_run", {"text": "anything", "project_id": "demo", "cookbook": HYP})
        out = DryRunOut.model_validate(body)
        assert status == 200 and (out.tier, out.confidence, out.cookbooks, out.missing_params) == ("T1", None, (HYP,), ())
        assert out.estimate.cap_usd == float(load_ledger_kinds()["llm_usd"].caps["T1"])
        for bad in ("nope.nope", "db.select_engine"):
            assert message(await post(client, "/api/requests/dry_run", {"text": "x", "project_id": "demo", "cookbook": bad})) == (
                400, "bad_request", "invalid or unknown field: cookbook")


# --- POST /api/cookbooks/{id}/compile_preview (§32.7) -------------------------------------------------------------------------


async def preview(db: Db, cookbook: str, body: dict) -> tuple[int, Any]:
    async with client_for(make_deps(db)) as client:
        return await post(client, f"/api/cookbooks/{cookbook}/compile_preview", body)


async def test_a_preview_with_uploads_binds_the_real_files_and_lists_the_late_choice(catalogue, monkeypatch):
    seen = []
    real = routes_catalogue.compile_plan

    def spy(request, *args):
        seen.append(request)
        return real(request, *args)
    monkeypatch.setattr(routes_catalogue, "compile_plan", spy)
    db = Db({uploads._INGEST: [("done", ingest())], rows_viewed._SEEN: []})
    status, body = await preview(db, HYP, {"params": TWO_ARMS, "project_id": "demo", "uploads": [UPLOAD]})
    out = CompilePreviewOut.model_validate(body)
    assert status == 200 and out.status == "compiled", body
    ((name, kind, sha),) = [(i.name, i.kind, i.sha256) for i in seen[0].inputs]
    assert (name, kind, sha) == ("sales", "dataset.tabular", SHA)
    assert out.choices == ()
    ((late),) = out.late_choices
    assert (late.step_id, late.table) == (f"{HYP}.select", "test_selector.csv") and late.candidates
    assert db.queries() == [uploads._INGEST, rows_viewed._SEEN]                     # reads only: nothing is written
    assert seen[0].rows_seen_before_lock == ()


async def test_a_preview_with_uploads_whose_rows_were_viewed_carries_the_fact(catalogue, monkeypatch):
    # M7 section 32.9: the compile preview reads the fact with no run (any view of the blob counts)
    seen = []
    real = routes_catalogue.compile_plan
    monkeypatch.setattr(routes_catalogue, "compile_plan", lambda request, *a: seen.append(request) or real(request, *a))
    db = Db({uploads._INGEST: [("done", ingest())], rows_viewed._SEEN: [(SHA,)]})
    status, _ = await preview(db, HYP, {"params": TWO_ARMS, "project_id": "demo", "uploads": [UPLOAD]})
    assert status == 200 and seen[0].rows_seen_before_lock == ("sales",)
    assert db.calls[-1] == (rows_viewed._SEEN, ([SHA], None))


async def test_a_preview_without_uploads_is_todays_and_shows_a_compile_time_choice(catalogue):
    db = Db()
    params = {"workload_kind": "oltp", "data_shape": "relational", "volume_gb": 5.0, "concurrency": 10, "consistency": "strong"}
    _, body = await preview(db, "db.select_engine", {"params": params, "tier": "T2"})         # a draft T2 plan, params only
    out = CompilePreviewOut.model_validate(body)
    assert out.status == "compiled" and out.late_choices == ()
    assert [(c.choice_id, c.rule_id, c.decided_by) for c in out.choices] == [
        ("db.select_engine.select:db_selection.csv", "oltp", "table")]
    assert db.queries() == []


async def test_uploads_that_cannot_bind_are_invalid_with_the_text_intake_would_fail_with(catalogue):
    db = Db({uploads._INGEST: [("done", ingest("application/pdf", "notes.pdf"))], rows_viewed._SEEN: []})
    _, body = await preview(db, HYP, {"params": TWO_ARMS, "project_id": "demo", "uploads": [UPLOAD]})
    out = CompilePreviewOut.model_validate(body)
    assert out.status == "invalid" and out.digest is None and out.steps == () and out.late_choices == ()
    assert out.messages[0].startswith(f"cookbook_unbindable: {HYP}: requires data (dataset.tabular) is unbound: ")


async def test_preview_uploads_keep_the_run_files_refusals(catalogue):
    assert message(await preview(Db(), HYP, {"uploads": [UPLOAD]})) == (
        400, "bad_request", "invalid or unknown field: project_id")
    assert message(await preview(Db({uploads._INGEST: []}), HYP, {"project_id": "demo", "uploads": [UPLOAD]})) == (
        400, "bad_request", "invalid or unknown field: uploads.0")


async def test_the_preview_and_the_pinned_runs_first_plan_agree(catalogue, monkeypatch):
    """§32.7's agreement test: steps, compile-time choices (choice_id, rule_id) and late slots (step_id, table)."""
    _, body = await preview(Db({uploads._INGEST: [("done", ingest())], rows_viewed._SEEN: []}), HYP,
                            {"params": TWO_ARMS, "project_id": "demo", "uploads": [UPLOAD]})
    out = CompilePreviewOut.model_validate(body)
    context = _context()

    async def resolve(cfg, profile):
        return _snapshot(context)
    monkeypatch.setattr(intake.registry, "resolve_snapshot", resolve)
    monkeypatch.setattr(intake.registry, "current_config", lambda: None)
    program = IntakeProgram(acomplete=Fake(), t1=T1Support(catalogue=catalogue, policy=context, images=lambda: {"ds-py": IMAGE}))
    blobs = MemoryBlobs()
    file = {"ref": f"art://demo/sha256/{SHA}", "file_name": "sales.csv", "media_type": "text/csv", "size_bytes": 120}
    first = snap(request={"text": "compare the arms", "files": [file], "cookbook": HYP, "params": TWO_ARMS})
    boot = await program.bootstrap(first, blobs)
    ctx = T1Ctx(replace(first, engines_snapshot=boot.engines_snapshot, revision=boot.revision), blobs)
    result = await program.run_step(ctx)
    assert result.status == "succeeded" and stored(ctx, result, "selection")["rationale"] == "owner_pinned"
    plans = []

    async def open_plan_gate(conn, run, plan, *, tier, parent):
        plans.append(plan)
        return "opened"

    async def nothing(*args, **kwargs):
        return None
    monkeypatch.setattr(intake.gates, "open_plan_gate", open_plan_gate)
    monkeypatch.setattr(intake.artifacts, "register", nothing)
    monkeypatch.setattr(intake, "append_event", nothing)

    class Conn:
        async def execute(self, sql, params=()):
            return None
    await result.finish(Conn(), 1)
    (plan,) = plans
    assert [s.step_id for s in out.steps] == [s.id for s in plan.steps]
    assert [(c.choice_id, c.rule_id) for c in out.choices] == [(c.choice_id, c.rule_id) for c in plan.choices]
    assert [(c.step_id, c.table) for c in out.late_choices] == [(s, t) for s, t, _ in late_choices(plan, catalogue)] == [
        (f"{HYP}.select", "test_selector.csv")]
