"""M5-2's N5: `resolve_binds`, the one public binding resolver (docs/contracts/M5a.md 6.2 with Revisions 6 and 7's floor rules),
called directly, as M5b's `SandboxChecks` will call it. The split step is tests/fixtures/checks/rig.py's."""
from __future__ import annotations

import pytest

from ds_agents.checks.binds import BindError, resolve_binds
from ds_agents.engine.runtime import PROFILE_MAX_BYTES, RefTooLarge
from ds_agents.plan.canonical import step_seed
from ds_agents.plan.ir import CheckSpec
from ds_agents.plan.skills import CheckEntry
from tests.checks.support import Fixture, make_plan, make_step, out
from tests.fixtures.checks.rig import split

PIN = "0" * 64
RECORD = {"table": "cv_scheme.csv", "rule_id": "time", "selected": {"scheme": "expanding_window_forward_chaining"}}
SPLIT = {"scheme": "group_kfold", "train_keys": [1, 2], "test_keys": [3], "train_times": [1, 2], "test_times": [3]}


def entry(*pairs: tuple[str, str], args: dict | None = None) -> CheckEntry:
    return CheckEntry(entry="leakage:check_split_disjoint", binds=dict(pairs), args=args or {}, citation="a fixture citation")


DISJOINT = entry(("train_keys", "$artifact.split_spec.train_keys"), ("test_keys", "$artifact.split_spec.test_keys"),
                 ("cv_choice", "$artifact.cv_choice"))


async def bind(fx: Fixture, check_id: str, the_entry: CheckEntry, *, args: dict | None = None, **written) -> dict:
    return await resolve_binds(CheckSpec(id=check_id), the_entry, ctx=fx.ctx, outputs=fx.written(**written), args=args or {})


# --- Revisions 6 and 7: the floor's cv_choice -----------------------------------------------------------------------------------


async def test_a_floor_cv_choice_from_a_tables_evaluate_step_resolves_to_its_json():
    fx = split(PIN, cv_choice="ml.cv_select")
    fx.produce("ml.cv_select", cv_choice=RECORD)
    found = await bind(fx, "leak.split_disjoint", DISJOINT, split_spec=SPLIT)
    assert (found["cv_choice"], found["train_keys"], found["test_keys"]) == (RECORD, [1, 2], [3])
    path = entry(("scheme", "$artifact.cv_choice.selected.scheme"))
    assert await bind(fx, "leak.split_disjoint", path) == {"scheme": "expanding_window_forward_chaining"}


async def test_a_floor_cv_choice_from_an_agent_step_resolves_to_null_never_error():
    fx = split(PIN, cv_choice="ml.cv_agent")
    fx.produce("ml.cv_agent", cv_choice=RECORD)                     # an agent can collect a method_choice.json (7.7)
    found = await bind(fx, "leak.split_disjoint", DISJOINT, split_spec=SPLIT)
    assert found["cv_choice"] is None and found["train_keys"] == [1, 2]
    assert await bind(fx, "leak.split_disjoint", entry(("scheme", "$artifact.cv_choice.selected.scheme"))) == {"scheme": None}


async def test_a_split_step_with_no_cv_choice_input_resolves_the_floor_binding_to_null():
    fx = split(PIN)                                                  # Revision 7: outputs split_spec and holdout_keys only
    found = await bind(fx, "leak.split_disjoint", DISJOINT, split_spec=SPLIT, holdout_keys={"keys": [3]})
    assert found["cv_choice"] is None


async def test_the_cv_choice_rule_is_the_floors_only():
    fx = split(PIN, cv_choice="ml.cv_agent")
    fx.produce("ml.cv_agent", cv_choice=RECORD)
    assert await bind(fx, "fx.other", entry(("c", "$artifact.cv_choice"))) == {"c": RECORD}
    with pytest.raises(BindError, match="cv_choice"):
        await bind(split(PIN), "fx.other", entry(("c", "$artifact.cv_choice")))


# --- 6.2's bindings -----------------------------------------------------------------------------------------------------------


async def test_an_unresolved_binding_raises_bind_error_naming_it():
    fx = split(PIN)
    with pytest.raises(BindError, match="train_keys") as error:
        await bind(fx, "leak.split_disjoint", DISJOINT)                       # no split_spec written
    assert isinstance(error.value, ValueError)
    with pytest.raises(BindError, match="train_keys"):
        await bind(fx, "leak.split_disjoint", DISJOINT, split_spec={"test_keys": [3]})      # a missing path
    with pytest.raises(BindError, match="embargo"):
        await bind(fx, "leak.temporal_split", entry(("embargo", "$args.embargo")), args={"time_column": None})
    with pytest.raises(BindError, match="rows"):
        await bind(fx, "fx.sample_size", entry(("rows", "$dataset.rows")))     # declared, not written
    with pytest.raises(BindError, match="spec"):
        await bind(fx, "fx.sample_size", entry(("spec", "$dataset.split_spec")), split_spec=SPLIT)   # not tabular


async def test_args_run_seed_and_dataset_bindings():
    fx = split(PIN)
    the_entry = entry(("a", "$args.embargo"), ("s", "$run.seed"), ("d", "$dataset.rows"), ("n", "$args.none"))
    found = await bind(fx, "fx.sample_size", the_entry, args={"embargo": 7, "none": None}, rows=b"a,b\n1,2\n")
    (rows,) = fx.written(rows=b"a,b\n1,2\n")
    assert found == {"a": 7, "s": step_seed(fx.plan.pins.seed_root, "ml.split"), "d": {"sha256": rows.sha256,
                                                                                         "kind": "dataset.tabular"}, "n": None}


async def test_a_report_binds_as_its_text_and_other_kinds_do_not_bind():
    step = make_step("demo.analyze", outputs=(out("report", "report.md"), out("figure", "figure.png")))
    fx = Fixture(make_plan([step]), "demo.analyze")
    assert await bind(fx, "stat.assumptions_logged", entry(("r", "$artifact.report")), report="## Result\nx\n") == {
        "r": "## Result\nx\n"}
    with pytest.raises(BindError, match="figure"):
        await bind(fx, "fx.other", entry(("f", "$artifact.figure")), figure=b"\x89PNG")
    with pytest.raises(BindError, match=r"\(\$artifact\.report\.x\)"):
        await bind(fx, "fx.other", entry(("r", "$artifact.report.x")), report="text")              # no path into text


async def test_json_is_read_bounded_and_strictly():
    fx = split(PIN)
    with pytest.raises(RefTooLarge):
        await bind(fx, "leak.split_disjoint", DISJOINT, split_spec=b" " * PROFILE_MAX_BYTES + b"{}")
    refused = r"^binding train_keys \(\$artifact\.split_spec\.train_keys\): the artifact has no JSON value$"
    for raw in (b'{"train_keys": NaN, "test_keys": [3]}', b'{"train_keys": [1], "train_keys": [2], "test_keys": [3]}',
                b'{"train_keys": [1e999], "test_keys": [3]}', b"\xff"):     # refused by the reading, not a missing key
        with pytest.raises(BindError, match=refused):
            await bind(fx, "leak.split_disjoint", DISJOINT, split_spec=raw)


async def test_an_input_binds_from_its_producers_artifact():
    fx = split(PIN, profile="ml.profile")
    fx.produce("ml.profile", profile={"n_rows": 5})
    profile = entry(("n", "$artifact.profile.n_rows"))
    assert await bind(fx, "fx.other", profile) == {"n": 5}
