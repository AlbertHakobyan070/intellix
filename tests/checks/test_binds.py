"""M5-2's N5: `resolve_binds`, the one public binding resolver (docs/contracts/M5a.md 6.2 with Revisions 6 and 7's floor rules),
called directly, as M5b's `SandboxChecks` will call it. The split step is tests/fixtures/checks/rig.py's."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from ds_agents.checks.binds import BindError, resolve_binds
from ds_agents.engine.runtime import PROFILE_MAX_BYTES, RefTooLarge
from ds_agents.plan.canonical import step_seed
from ds_agents.plan.ir import CheckSpec, InputBinding
from ds_agents.plan.skills import CheckEntry, load_pack
from tests.checks.support import Fixture, make_plan, make_step, out
from tests.fixtures.checks.rig import split

PIN = "0" * 64
ROOT = Path(__file__).resolve().parents[2]
FINGERPRINT_DIR = ROOT / "skills" / "ml.validation_design" / "checks"
CSV = b"a,b\n1,2\n"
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


# --- 6.2's bindings -------------------------------------------------------------------------------------------------------------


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


# --- Revision 18 t0 (F1): an optional input that resolve_inputs left unbound ----------------------------------------------------


def with_optional(step_id: str, *names: str, outputs: tuple = ()) -> Fixture:
    """Step `step_id` whose inputs `names` are `optional: true`, each from `fx.up.<name>` (a `table.parquet` for a `*_keys` name,
    else a `result.json`, of the upstream tool step `fx.up`, which has written only what a test `produce`s)."""
    up = make_step("fx.up", kind="tool", tool="fx.tool",
                   outputs=tuple(out(n, "table.parquet" if n.endswith("_keys") else "result.json") for n in names))
    step = make_step(step_id, outputs=outputs).model_copy(update={"inputs": tuple(
        InputBinding(name=n, source=f"fx.up.{n}", optional=True) for n in names)})
    return Fixture(make_plan([up, step]), step_id)


SELECT = entry(("candidates", "$artifact.candidate_backtest"), ("rows", "$dataset.scored_keys"),
               ("metric", "$artifact.candidate_backtest.metric"))


async def test_an_unbound_optional_input_resolves_to_null_for_artifact_and_dataset():
    fx = with_optional("ts.select", "candidate_backtest", "scored_keys")             # a degraded producer wrote neither
    assert await bind(fx, "fc.beats_seasonal_naive", SELECT) == {"candidates": None, "rows": None, "metric": None}


async def test_a_bound_optional_input_resolves_to_its_value():
    fx = with_optional("ts.select", "candidate_backtest", "scored_keys")
    fx.produce("fx.up", candidate_backtest={"metric": "mase"}, scored_keys=b"_row\n1\n")
    found = await bind(fx, "fc.beats_seasonal_naive", SELECT)
    assert (found["candidates"], found["metric"]) == ({"metric": "mase"}, "mase")
    assert found["rows"] == {"sha256": fx.blobs.put(b"_row\n1\n"), "kind": "table.parquet"}


async def test_a_bound_optional_input_with_a_missing_path_or_a_name_neither_input_nor_output_is_still_bind_error():
    fx = with_optional("ts.select", "candidate_backtest")
    fx.produce("fx.up", candidate_backtest={"other": 1})
    with pytest.raises(BindError, match="metric"):
        await bind(fx, "fc.beats_seasonal_naive", entry(("metric", "$artifact.candidate_backtest.metric")))
    with pytest.raises(BindError, match="baseline_backtest"):
        await bind(fx, "fc.beats_seasonal_naive", entry(("b", "$artifact.baseline_backtest")))
    with pytest.raises(BindError, match="series"):
        await bind(fx, "fc.beats_seasonal_naive", entry(("s", "$dataset.series")))


async def test_the_floor_cv_choice_rule_is_unchanged_by_the_optional_input_rule():
    fx = with_optional("ml.split", "cv_choice")                                    # unbound and optional: null, as before
    assert await bind(fx, "leak.split_disjoint", entry(("c", "$artifact.cv_choice"))) == {"c": None}
    fx.produce("fx.up", cv_choice=RECORD)                                    # bound, but `fx.up` is no tables.evaluate step
    assert await bind(fx, "leak.split_disjoint", entry(("c", "$artifact.cv_choice"))) == {"c": None}
    assert await bind(fx, "fx.other", entry(("c", "$artifact.cv_choice"))) == {"c": RECORD}


# --- F8 generalised: a registry entry's optional_binds --------------------------------------------------------------------------


def optional_entry(*pairs: tuple[str, str], optional: tuple[str, ...]) -> CheckEntry:
    return CheckEntry(entry="fingerprint:check_fingerprint_match", binds=dict(pairs), optional_binds=optional,
                      citation="a fixture citation")


MAYBE = optional_entry(("rows", "$dataset.rows"), ("scored", "$dataset.scored_keys"), ("extra", "$artifact.extra.x"),
                       optional=("scored", "extra"))


async def test_an_optional_registry_bind_the_step_neither_takes_nor_writes_resolves_to_null():
    fx = split(PIN)                                                  # ml.split has no scored_keys or extra, in or out
    found = await bind(fx, "fx.other", MAYBE, rows=CSV)
    assert (found["scored"], found["extra"]) == (None, None) and found["rows"]["kind"] == "dataset.tabular"


async def test_an_optional_registry_bind_the_step_has_resolves_to_its_value():
    step = make_step("ml.evaluate", outputs=(out("rows", "dataset.tabular"), out("scored_keys", "table.parquet"),
                                             out("extra", "result.json")))
    fx = Fixture(make_plan([step]), "ml.evaluate")
    found = await bind(fx, "fx.other", MAYBE, rows=CSV, scored_keys=b"_row\n1\n", extra={"x": 4})
    assert found["scored"] == {"sha256": fx.blobs.put(b"_row\n1\n"), "kind": "table.parquet"} and found["extra"] == 4


async def test_an_optional_registry_bind_declared_but_not_written_and_a_non_optional_absent_bind_are_bind_error():
    step = make_step("ml.evaluate", outputs=(out("rows", "dataset.tabular"), out("scored_keys", "table.parquet")))
    with pytest.raises(BindError, match="scored"):                  # declared, not written: the step owes it
        await bind(Fixture(make_plan([step]), "ml.evaluate"), "fx.other", MAYBE, rows=CSV)
    with pytest.raises(BindError, match="train"):
        await bind(split(PIN), "fx.other", optional_entry(("train", "$dataset.train_keys"), optional=()))
    step = make_step("ml.evaluate", outputs=(out("rows", "dataset.tabular"), out("extra", "result.json")))
    with pytest.raises(BindError, match="extra"):                   # present, but the path does not resolve
        await bind(Fixture(make_plan([step]), "ml.evaluate"), "fx.other", MAYBE, rows=CSV, extra={"y": 1})


def test_optional_binds_name_artifact_or_dataset_binds_of_the_entry_only():
    for pairs, optional in (((("a", "$artifact.x"),), ("b",)), ((("a", "$args.x"),), ("a",)), ((("a", "$run.seed"),), ("a",))):
        with pytest.raises(ValueError, match="optional_binds"):
            optional_entry(*pairs, optional=optional)


# --- model.holdout_fingerprint_match on the split step (Revision 17.4.1; F8) ----------------------------------------------------


def _fingerprint_module():
    spec = importlib.util.spec_from_file_location("fingerprint_t0", FINGERPRINT_DIR / "fingerprint.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("wrong", [False, True], ids=["matches", "another_hex"])
async def test_the_real_fingerprint_entry_on_a_split_step_binds_no_scored_or_train_keys_and_judges_the_fingerprint_alone(wrong):
    pd = pytest.importorskip("pandas")
    pack = load_pack(ROOT / "skills" / "ml.validation_design", root=ROOT)
    the_entry = next(c for c in pack.checks if c.id == "model.holdout_fingerprint_match").entry
    assert set(the_entry.optional_binds) == {"scored_keys", "train_keys"}
    case = json.loads((FINGERPRINT_DIR / "fixtures" / "fingerprint_golden.json").read_text(encoding="utf-8"))["cases"][0]
    spec = {"repeats": case["repeats"], "holdout_fingerprint": "0" * 64 if wrong else case["fingerprint"],
            "holdout_fingerprint_basis": case["holdout_fingerprint_basis"]}
    step = make_step("ml.split", outputs=(out("split_spec", "spec.json"), out("holdout_keys", "table.parquet"),
                                          out("purged_keys", "table.parquet")))
    fx = Fixture(make_plan([step]), "ml.split")
    found = await bind(fx, "model.holdout_fingerprint_match", the_entry, args=dict(the_entry.args), split_spec=spec,
                       holdout_keys=b"held", purged_keys=b"purged")
    assert (found["scored_keys"], found["train_keys"], found["expected"]) == (None, None, None)
    frames = {n: pd.DataFrame({c: v for c, v in case[n]}) for n in ("holdout_keys", "purged_keys")}
    got = _fingerprint_module().check_fingerprint_match(**{**found, **frames})            # nulls as the kernel passes them
    assert got["status"] == ("fail" if wrong else "pass"), got
    assert got["details"]["fingerprint_matches"] is not wrong and got["details"]["basis_matches"] is True
