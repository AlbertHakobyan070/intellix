"""M5-7p: the ML profile fields and the `none` layout (docs/contracts/M5b.md section 7.1, Revisions 6-8). Hermetic."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from ds_agents.cli_cookbook import _descend
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.tables import evaluate_table
from ds_agents.policy.data_policy import validate_profile
from ds_agents.services import profiler as pf
from tests.engine.test_runtime import make  # noqa: F401  (the rig's fixture)
from tests.services.test_profiler import (  # noqa: F401
    GOLDEN,
    LONG,
    ROOT,
    _fake_pii,
    go,
    prepare_world,
    profiler_body,
    run_profile,
    world,  # noqa: F401
    write,
)

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
pytest.importorskip("scipy")
import dsa_kernel.design as design  # noqa: E402
import dsa_kernel.profile as kprofile  # noqa: E402

ML = {"target": "y", "time_column": None, "group_column": None}
NEW_KEYS = {"n_features", "target", "time_index", "groups", "categoricals", "text"}


def _frame(n: int = 1200, seed: int = 0, **cols: Any) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    return pd.DataFrame({"x1": rng.normal(size=n), "y": rng.binomial(1, 0.4, n), **cols})


def _csv(frame: pd.DataFrame) -> str:
    return frame.to_csv(index=False)


def trap5(n: int = 1200) -> pd.DataFrame:
    days = pd.date_range("2022-01-01", periods=n, freq="D").strftime("%Y-%m-%d")
    return _frame(n, event_time=days)


def trap7(n: int = 1200) -> pd.DataFrame:
    return _frame(n, 1, customer_id=[f"c{i % (n // 4)}" for i in range(n)])


def plain(n: int = 1200) -> pd.DataFrame:
    return _frame(n, 2, x2=np.arange(n) % 7)


def prof(tmp_path: Path, frame: pd.DataFrame, **args: Any) -> dict[str, Any]:
    return run_profile(tmp_path, write(tmp_path, _csv(frame)), **{**ML, **args})


def ml(frame: pd.DataFrame, **args: Any) -> dict[str, Any]:
    frame = frame.copy()
    frame.columns = [str(c) for c in frame.columns]
    return kprofile.ml_fields(frame, kprofile._columns(frame, set(), 200), {**ML, **args})


# --- the models -----------------------------------------------------------------------------------------------------------------


def test_a_profile_without_the_new_fields_validates_and_dumps_them_as_none():
    raw = json.loads(GOLDEN.read_text(encoding="ascii"))
    assert {k: raw[k] for k in NEW_KEYS} == dict.fromkeys(NEW_KEYS)
    dumped = pf.DataProfile.model_validate({k: v for k, v in raw.items() if k not in NEW_KEYS}).model_dump(mode="json")
    assert dumped == raw


def test_a_profile_with_the_new_fields_validates():
    raw = json.loads(GOLDEN.read_text(encoding="ascii"))
    raw.update(n_features=3, target={"column": "y", "type": "binary", "class_min_share": 0.4},
               time_index={"present": True, "column": "event_time"}, groups={"present": False, "column": None},
               categoricals={"high_cardinality": False}, text={"count": 0})
    assert pf.DataProfile.model_validate(raw).model_dump(mode="json") == raw
    validate_profile(raw)


@pytest.mark.parametrize("bad", [{"column": "y", "type": "ordinal", "class_min_share": 0.5},
                                 {"column": "y", "type": "binary", "class_min_share": 1.5},
                                 {"column": "y", "type": "binary", "class_min_share": 0.5, "extra": 1}])
def test_target_profile_refuses_bad_values(bad):
    with pytest.raises(ValidationError):
        pf.TargetProfile.model_validate(bad)


def test_presence_profile_accepts_a_free_text_column_name():
    assert pf.PresenceProfile(present=True, column="Customer ID").column == "Customer ID"


def test_profile_args_accept_the_ml_args_and_still_forbid_extras():
    a = pf.ProfileArgs.model_validate({"dataset": "events", **ML, "group_column": "g", "time_column": "t"})
    assert (a.target, a.time_column, a.group_column) == ("y", "t", "g")
    with pytest.raises(ValidationError):
        pf.ProfileArgs.model_validate({"dataset": "events", "extra": 1})


# --- the layout -----------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("args", [ML, {}, {"paired": False}, {"outcome_column": None, "value_columns": None}])
def test_the_none_layout(args):
    assert design.check_layout(args) == "none"
    assert design.check_layout(pf.ProfileArgs(dataset="events", **args)) == "none"


@pytest.mark.parametrize("args", [{"paired": True}, {"unit_column": "u"}, {"declared_outcome_type": "binary"},
                                  {"arm_column": "arm"},
                                  {"arm_column": "arm", "outcome_column": "y", "target": "y"}, {"value_columns": []},
                                  {"target": "y", "paired": True}, {"time_column": "t", "outcome_column": "y"}])
def test_every_other_combination_is_profile_args(args):
    with pytest.raises(ValueError, match="profile_args"):
        design.check_layout(args)


def test_the_ml_args_with_an_outcome_say_the_none_layout_is_needed():
    with pytest.raises(ValueError, match="need the none layout"):
        design.check_layout({"outcome_column": "y", "target": "y"})


def test_design_loaded_by_path_gives_no_outcome_and_no_arms_for_the_ml_args():
    path = ROOT / "images" / "ds-py" / "dsa_kernel" / "design.py"
    spec = importlib.util.spec_from_file_location("design_by_path_m5", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.outcome_and_arms(trap5(), {"dataset": "events", **ML}) == (None, None)


# --- the goldens of section 7.1 -------------------------------------------------------------------------------------------------


def test_golden_a_an_iso_date_column_is_the_time_index(tmp_path):
    p = prof(tmp_path, trap5(50))
    assert p["time_index"] == {"present": True, "column": "event_time"} and p["groups"] == {"present": False, "column": None}


def test_golden_b_a_repeated_id_is_the_group(tmp_path):
    p = prof(tmp_path, trap7(100))
    assert p["groups"] == {"present": True, "column": "customer_id"} and p["time_index"] == {"present": False, "column": None}


def test_golden_c_neither(tmp_path):
    p = prof(tmp_path, plain(100))
    assert p["time_index"] == {"present": False, "column": None} and p["groups"] == {"present": False, "column": None}
    assert p["outcome"] is None and p["arms"] is None and p["outcome_blind"] is True
    pf.DataProfile.model_validate(p)
    validate_profile(p)


def test_golden_d_an_int_income_and_str_order_refs_are_no_time_index():
    n = 40
    refs = pd.Series([f"{20240100 + i}" for i in range(n)], dtype="str")
    frame = pd.DataFrame({"income": np.arange(n) * 1000, "order_ref": refs, "y": [0, 1] * (n // 2)})
    assert frame["order_ref"].dtype == "str"
    assert ml(frame)["time_index"] == {"present": False, "column": None}


# --- detection edges ------------------------------------------------------------------------------------------------------------


def _t(**cols: Any) -> dict[str, Any]:
    return ml(pd.DataFrame({"y": [0, 1, 0, 1], **cols}))["time_index"]


def test_a_tz_aware_datetime_is_detected():
    assert _t(ts=pd.date_range("2024-01-01", periods=4, tz="UTC")) == {"present": True, "column": "ts"}


def test_an_object_column_of_dates_is_detected():
    d = dt.date(2024, 1, 1)
    assert _t(d=pd.Series([d + dt.timedelta(i) for i in range(4)], dtype=object)) == {"present": True, "column": "d"}


def test_one_non_matching_string_blocks_detection():
    assert _t(s=["2024-01-01", "2024-01-02", "2024-01-03", "soon"])["present"] is False


def test_a_single_distinct_value_is_not_detected():
    assert _t(s=["2024-01-01"] * 4)["present"] is False


@pytest.mark.parametrize("value", ["20240101", "2024-W05"])
def test_compact_and_week_forms_are_not_detected(value):
    assert _t(s=[value, value[:-1] + "2", value[:-1] + "3", value[:-1] + "4"])["present"] is False


def test_datetime_strings_with_time_and_offset_are_detected():
    s = ["2024-01-01T10:00:00Z", "2024-01-01 11:00", "2024-01-02T10:00:00.123+02:00", "2024-01-03T10:00:00-0500"]
    assert _t(s=s) == {"present": True, "column": "s"}


def test_nulls_are_ignored_by_detection():
    assert _t(s=["2024-01-01", None, "2024-01-03", None])["present"] is True


def test_the_param_wins_and_a_missing_param_column_is_profile_args():
    f = trap5(20)
    assert ml(f, time_column="x1")["time_index"] == {"present": True, "column": "x1"}
    assert ml(trap7(20), group_column="y")["groups"] == {"present": True, "column": "y"}
    for bad in ({"time_column": "nope"}, {"group_column": "nope"}, {"target": "nope"}):
        with pytest.raises(ValueError, match="profile_args"):
            ml(f, **bad)


def test_the_first_in_file_order_wins():
    f = pd.DataFrame({"y": [0, 1] * 5, "b": [f"2024-01-0{i}" for i in range(1, 6)] * 2,
                      "a": [f"2023-01-0{i}" for i in range(1, 6)] * 2, "k_id": list(range(5)) * 2, "a_id": list(range(5)) * 2})
    r = ml(f)
    assert r["time_index"]["column"] == "b" and r["groups"]["column"] == "k_id"


def test_a_target_named_like_an_id_is_never_the_group():
    f = pd.DataFrame({"order_id": [0, 1] * 5, "x": range(10)})
    assert ml(f, target="order_id")["groups"] == {"present": False, "column": None}


def test_the_distinct_share_bounds_the_group():
    y = [0, 1] * 50
    assert ml(pd.DataFrame({"y": y, "u_id": range(100)}))["groups"]["present"] is False           # all distinct
    assert ml(pd.DataFrame({"y": y, "u_id": [1] * 100}))["groups"]["present"] is False            # one value
    assert ml(pd.DataFrame({"y": y, "u_id": [i % 90 for i in range(100)]}))["groups"]["present"] is True       # 0.9 n
    assert ml(pd.DataFrame({"y": y, "u_id": [i % 91 for i in range(100)]}))["groups"]["present"] is False


@pytest.mark.parametrize("name,hit", [("id", True), ("cust_id", True), ("cust_key", True), ("ID", False), ("idx", False),
                                      ("userid", False)])
def test_group_names_are_matched_as_written(name, hit):
    assert ml(pd.DataFrame({"y": [0, 1] * 5, name: [i % 3 for i in range(10)]}))["groups"]["present"] is hit


# --- the target -----------------------------------------------------------------------------------------------------------------


def _y(values: list[Any]) -> dict[str, Any] | None:
    return ml(pd.DataFrame({"y": values, "x": range(len(values))}))["target"]


def test_binary_share_is_the_minority_over_non_null():
    assert _y([0] * 7 + [1] * 3 + [None]) == {"column": "y", "type": "binary", "class_min_share": 0.3}
    assert _y([True, False, False, False])["class_min_share"] == 0.25


def test_one_level_is_binary_with_share_zero():
    assert _y([1, 1, 1]) == {"column": "y", "type": "binary", "class_min_share": 0.0}


def test_multiclass_and_continuous():
    assert _y([0, 1, 2, 2, 2, 1]) == {"column": "y", "type": "multiclass", "class_min_share": 1 / 6}
    assert _y(["a", "b", "c", "c"])["type"] == "multiclass"
    assert _y([0.5, 1.0, 2.0]) == {"column": "y", "type": "continuous", "class_min_share": None}
    assert _y(list(range(21)))["type"] == "continuous" and _y([float(i) for i in range(21)])["type"] == "continuous"
    assert _y(list(range(20)))["type"] == "multiclass"


def test_an_all_null_target_is_outcome_constant():
    with pytest.raises(ValueError, match="outcome_constant: the target has no values"):
        _y([None, None, None])


def test_no_target_arg_gives_target_null():
    f = pd.DataFrame({"y": [0, 1], "x": [1, 2]})
    assert kprofile.ml_fields(f, kprofile._columns(f, set(), 200), {"target": None})["target"] is None


# --- the other fields -----------------------------------------------------------------------------------------------------------


def test_n_features_excludes_target_time_and_group():
    f = trap5(30).assign(customer_id=[i % 5 for i in range(30)], extra=1)
    assert ml(f)["n_features"] == 2            # x1, extra; y, event_time, customer_id are not features
    assert ml(pd.DataFrame({"y": [0, 1], "a": [1, 2], "b": [3, 4]}))["n_features"] == 2
    assert ml(pd.DataFrame({"y": [0, 1], "a": [1, 2]}), group_column="y", time_column="y")["n_features"] == 1


def test_categoricals_and_text():
    n = 120
    f = pd.DataFrame({"y": [0, 1] * (n // 2), "city": [f"c{i % 60}" for i in range(n)], "few": ["a", "b", "c"] * 40,
                      "note": ["long text " * 6 + str(i % 7) for i in range(n)],
                      "note2": ["w" * 45 + str(i % 4) for i in range(n)]})
    r = ml(f)
    assert r["categoricals"] == {"high_cardinality": True} and r["text"] == {"count": 2}
    assert ml(f.drop(columns=["city"]))["categoricals"] == {"high_cardinality": False}
    assert ml(f.drop(columns=["note", "note2"]))["text"] == {"count": 0}
    assert ml(f.assign(city=f["city"].str[:2]))["categoricals"] == {"high_cardinality": False}


# --- byte stability -------------------------------------------------------------------------------------------------------------


def test_a_long_layout_profile_has_exactly_the_m4_keys(tmp_path):
    p = run_profile(tmp_path, ROOT / "tests" / "fixtures" / "stats" / "trap15.csv", **LONG)
    assert not NEW_KEYS & set(p)
    assert set(p) == {"schema_v", "input", "sha256", "media_type", "n_rows", "columns", "outcome_blind", "outcome", "arms",
                      "profiler", "image_digest"}
    assert p["profiler"] == kprofile.PROFILER == "dsa_kernel.profile 1.3.0"


def test_the_none_layout_profile_is_deterministic(tmp_path):
    prof(tmp_path, trap7())
    a = (tmp_path / "profile.json").read_bytes()
    prof(tmp_path, trap7())
    assert (tmp_path / "profile.json").read_bytes() == a


# --- the cookbook's paths -------------------------------------------------------------------------------------------------------


def _inputs(step_id: str, profile: dict[str, Any]) -> dict[str, Any]:
    catalogue = load_catalogue(ROOT)
    step = next(s for s in catalogue.cookbooks["ml.tabular_classification"].spec.steps if s.id == step_id)

    def sub(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: sub(x) for k, x in v.items()}
        if isinstance(v, str) and v.startswith("$profile."):
            return _descend(profile, v[len("$profile."):].split("."), v)
        return v
    return sub(dict(step.args["inputs"]))


@pytest.mark.parametrize("make_frame,rule", [(trap5, "time"), (trap7, "group"), (plain, "default")])
def test_cv_select_and_family_select_resolve_and_cv_picks_the_trap_rule(tmp_path, make_frame, rule):
    p = prof(tmp_path, make_frame())
    got = evaluate_table(load_catalogue(ROOT).tables["cv_scheme.csv"], _inputs("cv_select", p))
    assert got["missing_inputs"] == [] and got["rule_id"] == rule
    # model_family.csv ships with M5-7: only the path resolution of family_select is checked here
    fam = _inputs("family_select", p)
    assert fam["profile"]["n_features"] == p["n_features"] and fam["task"]["target_type"] == "binary"
    assert fam["profile"]["high_cardinality_categoricals"] is False and fam["profile"]["text_columns"] == 0


# --- through the tool -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("make_frame", [trap5, trap7])
async def test_the_ml_profile_step_succeeds_with_no_outcome_and_no_arms(world, tmp_path, make_frame):  # noqa: F811
    rig, _, _ = prepare_world(world, tmp_path, _csv(make_frame()), dataset="events", **ML)
    result = await go(world, rig)
    assert result.status == "succeeded"
    p = pf.DataProfile.model_validate_json(profiler_body(rig)["text"])
    assert p.outcome is None and p.arms is None and p.target is not None and p.target.type == "binary"


async def test_an_m4_ab_step_cell_carries_no_ml_arg(world, tmp_path):  # noqa: F811
    rig, _, _ = prepare_world(world, tmp_path)
    assert (await go(world, rig)).status == "succeeded"
    code = world.sd.requests[0]["code"]
    assert "target" not in code and "time_column" not in code and "group_column" not in code


def test_ml_fields_survive_column_names_over_256_characters():
    import pandas as pd
    gid, tcol = "x" * 300 + "_id", "d" * 300
    frame = pd.DataFrame({gid: ["a", "b"] * 50, tcol: pd.date_range("2024-01-01", periods=100).strftime("%Y-%m-%d")})
    frame.columns = [str(c) for c in frame.columns]
    out = kprofile.ml_fields(frame, kprofile._columns(frame, set(), 100), {})
    assert out["groups"]["column"] == gid[:256] and out["time_index"]["column"] == tcol[:256]
    assert out["n_features"] == 0
