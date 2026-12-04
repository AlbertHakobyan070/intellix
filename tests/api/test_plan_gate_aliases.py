"""A plan gate's view of plan params under `redacted` (docs/contracts/M7.md §32.15 B.3; UX-9).

`GET /api/gates/gate_...` of a plan gate shows each flagged column of its revision's inputs (the names the gate fields alias,
`core._hidden_names`) as its `column_alias` in `body.preregistration` and `body.diff`; the plan route passes the same set to
its `gate` as to its `ir`. Other policies read no profile. §32.16 C.9 (UX-8): the gate's `body.params` is its revision's current
params (the plan Edit's values), read with the inputs (`core._GATE_INPUTS`), aliased as above under `redacted`, and
withheld unread under `local_only`; the stored payload and its tag do not change. Hermetic: test_routes_core's `Db` cans
every statement and `preview.profile_of` is test_routes_gates' fake."""
from __future__ import annotations

import json

from ds_agents.api import policy
from ds_agents.api.routes import core
from ds_agents.engine.gates import GatePayload, PlanBody, PlanStepLine
from ds_agents.policy.data_policy import column_alias
from tests.api.support import NOW, client_for, make_deps
from tests.api.test_routes_core import GATE_DIGEST, RUN, Db, gate_id, get
from tests.api.test_routes_gates import FLAGGED, INPUT, profiles, watch  # noqa: F401  (fixtures, used by name)

STEP = "stats.ab_test.analyze"
PARAMS = {"stats.ab_test": {"alpha": 0.05, "metric": FLAGGED}}                 # the gate revision's ir.params


def gate_row(run_policy: str) -> tuple:
    body = PlanBody(steps=(PlanStepLine(id=STEP, title="Analyze", level="L1", usd=0.2),), side_effects=(), budget_usd=1.0,
                    diff=(f'param stats.ab_test.metric: "converted" -> "{FLAGGED}"',),
                    preregistration={"primary_metric": FLAGGED, "hypotheses": [{"id": "H1", "claim": f"on {FLAGGED} not 0"}]},
                    cookbooks=("stats.ab_test",))
    payload = GatePayload(kind="plan", title="Plan", prompt="Approve?", run_id=RUN, revision=2, step_id=None, body=body)
    return (gate_id(1), RUN, "plan", "open", False, payload.model_dump(mode="json"), GATE_DIGEST, "reject", None, NOW, None, None,
            "demo", run_policy)


def answers(policy_: str) -> dict:
    return {core._GATE_ROW: [gate_row(policy_)], policy._PROJECT: [(policy_,)], policy._RUN: [(policy_,)],
            core._GATE_INPUTS: [([INPUT], "demo", PARAMS)]}


async def test_a_plan_gate_under_redacted_shows_the_flagged_column_as_its_alias(profiles):  # noqa: F811
    db = Db(answers("redacted"))
    async with client_for(make_deps(db)) as client:
        status, body = await get(client, f"/api/gates/{gate_id(1)}")
    alias = column_alias(FLAGGED)
    assert status == 200 and FLAGGED not in json.dumps(body)
    assert body["payload"]["body"]["preregistration"]["primary_metric"] == alias
    assert body["payload"]["body"]["diff"] == [f'param stats.ab_test.metric: "converted" -> "{alias}"']
    assert body["payload"]["body"]["params"] == {"stats.ab_test": {"alpha": 0.05, "metric": alias}}
    assert core._GATE_INPUTS in db.queries()


async def test_a_plan_gate_under_cloud_ok_is_shown_as_stored_with_its_params_and_reads_no_profile(profiles):  # noqa: F811
    db = Db(answers("cloud_ok"))
    async with client_for(make_deps(db)) as client:
        status, body = await get(client, f"/api/gates/{gate_id(1)}")
    stored = gate_row("cloud_ok")[5]
    assert status == 200 and body["payload"] == {**stored, "body": {**stored["body"], "params": PARAMS}}
    assert body["withheld"] == [] and profiles["calls"] == []
    assert "params" not in stored["body"]                                    # the stored payload (and its digest) unchanged


async def test_a_plan_gate_under_local_only_withholds_its_params_unread(profiles):  # noqa: F811
    db = Db(answers("local_only"))
    async with client_for(make_deps(db)) as client:
        status, body = await get(client, f"/api/gates/{gate_id(1)}")
    assert status == 200 and "params" not in body["payload"]["body"] and "body.params" in body["withheld"]
    assert core._GATE_INPUTS not in db.queries() and profiles["calls"] == []


async def test_the_hidden_set_is_the_flagged_columns_under_redacted_only(profiles):  # noqa: F811
    assert await core._hidden_names(None, "demo", [INPUT], "redacted") == frozenset({FLAGGED})
    assert await core._hidden_names(None, "demo", [INPUT], "cloud_ok") == frozenset()
    assert profiles["calls"] == [("demo", INPUT["sha256"])]                     # read once, for redacted


# --- the recorded selection (`<run>/intake.t0/selection`, spec.json): its params hold the real names --------------------------


def artifact(name: str):
    from datetime import UTC, datetime

    from ds_agents.artifacts.registry import ArtifactRow
    return ArtifactRow(alias=f"art://demo/{RUN}/intake.t0/{name}", sha256="e" * 64, project_id="demo", run_id=RUN, revision=1,
                       attempt=1, kind="spec.json", media_type="application/json", size_bytes=10, storage="cas", location="x",
                       contract=None, meta={}, lineage={}, checks_passed=(), published_path=None,
                       created_at=datetime(2026, 1, 1, tzinfo=UTC), bound_at=datetime(2026, 1, 1, tzinfo=UTC))


async def test_the_intake_selection_is_not_served_under_redacted_and_the_other_spec_json_is(monkeypatch):
    from ds_agents.api.routes import artifacts

    async def blob_flags(conn, *, project_id, sha256):
        return policy.BlobFlags(profiled=False, flagged=False, run_input=False)
    monkeypatch.setattr(policy, "blob_flags", blob_flags)
    assert await artifacts._allowed(None, artifact("selection"), "redacted") is False         # card nulls, download 403 policy
    assert await artifacts._allowed(None, artifact("selection"), "cloud_ok") is True
    assert await artifacts._allowed(None, artifact("classification"), "redacted") is True
