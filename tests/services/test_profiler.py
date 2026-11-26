# ruff: noqa: E501
"""M4-7p: the profiler (docs/contracts/M4b.md section 7): `dsa_kernel.design`, `dsa_kernel.profile`, the `DataProfile` models and
`profiler.profile`'s tool.

Hermetic. The kernel modules run on the host (pandas, numpy, scipy; `tests/policy/fake_pii.py` stands in for presidio) against the
seeded fixtures of `tests/fixtures/stats`. The tool runs in the runtime's rig of `tests/tools/test_sandbox_tools.py` (a fake sandboxd
behind `httpx.MockTransport`) with the profile bytes the real kernel module wrote.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from ds_agents.artifacts.cas import BlobCorrupt, BlobNotFound
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import ArtifactContract, Budget, InputBinding, RunInput
from ds_agents.policy.data_policy import validate_profile
from ds_agents.sandboxd.contract import ImagePinFile
from ds_agents.services import profiler as pf
from ds_agents.tools import registry as tools
from ds_agents.tools import sandbox_tools as st
from tests.engine.test_runtime import PROJECT, RUN, make, plan_of  # noqa: F401  (make: the rig's fixture)
from tests.policy import fake_pii
from tests.tools.test_sandbox_tools import IMAGE_DIGEST, PROF, FakeLedger, World, bodies, events_of, go, tool_step

np = pytest.importorskip("numpy")  # dsa_kernel.design and .profile need the `checks` extra; CI installs only `dev`
pd = pytest.importorskip("pandas")
pytest.importorskip("scipy")
import dsa_kernel.design as design  # noqa: E402
import dsa_kernel.profile as kprofile  # noqa: E402

ROOT = Path(__file__).parents[2]
FIX = ROOT / "tests" / "fixtures" / "stats"
SCHEMA = ROOT / "contracts" / "schemas" / "data_profile.v1.json"
GOLDEN = ROOT / "contracts" / "golden" / "data_profile.v1.json"
DIGEST = "sha256:" + "c" * 64


@pytest.fixture(autouse=True)
def _fake_pii(monkeypatch):
    fake_pii.install(monkeypatch)


def csv(name: str) -> pd.DataFrame:
    return pd.read_csv(FIX / f"{name}.csv")


def write(tmp_path: Path, text: str | bytes, name: str = "in") -> Path:
    path = tmp_path / name
    path.write_bytes(text.encode() if isinstance(text, str) else text)
    return path


def run_profile(tmp_path: Path, source: Path | str | bytes, sample_rows: int = 200, **args: Any) -> dict[str, Any]:
    """The kernel module on a file; returns the parsed profile.json."""
    path = source if isinstance(source, Path) else write(tmp_path, source)
    out = tmp_path / "profile.json"
    kprofile.profile(path, out=out, sample_rows=sample_rows, args={"dataset": "events", "image_digest": DIGEST, **args})
    return json.loads(out.read_text(encoding="utf-8"))


def of(name: str, tmp_path: Path, **args: Any) -> dict[str, Any]:
    return run_profile(tmp_path, FIX / f"{name}.csv", **args)


LONG = {"arm_column": "arm", "outcome_column": "y"}
WIDE = {"value_columns": ["A", "B"]}


def g1(values: Any) -> float:
    return round(float(design.g1_or_none(values)), 2)


# --- the models, the schema, the golden -----------------------------------------------------------------------------------------


def test_the_schema_file_is_the_generated_one():
    expected = (json.dumps(pf.DataProfile.model_json_schema(), indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    assert SCHEMA.read_bytes().replace(b"\r\n", b"\n") == expected


def test_the_golden_validates_with_null_min_and_max_and_round_trips():
    raw = json.loads(GOLDEN.read_text(encoding="ascii"))
    profile = pf.DataProfile.model_validate(raw)
    assert profile.model_dump(mode="json") == raw
    assert all(c["numeric"]["min"] is None and c["numeric"]["max"] is None for c in raw["columns"] if c["numeric"])
    assert any(c["numeric"] and c["numeric"]["std"] is None for c in raw["columns"])         # a one-value column
    validate_profile(raw)                                                                    # the filter's copy accepts it too


def test_the_golden_validates_against_the_json_schema_file():
    import jsonschema
    jsonschema.validate(json.loads(GOLDEN.read_text(encoding="ascii")), json.loads(SCHEMA.read_text(encoding="ascii")))


@pytest.mark.parametrize("change", [{"dtype": "VARCHAR(20)"}, {"role": "key"}, {"n_non_null": -1}, {"extra": 1}])
def test_a_column_outside_the_closed_vocabularies_is_refused(change):
    raw = json.loads(GOLDEN.read_text(encoding="ascii"))
    raw["columns"][0].update(change)
    with pytest.raises(ValidationError):
        pf.DataProfile.model_validate(raw)


def test_media_type_profiler_and_width_are_bounded():
    raw = json.loads(GOLDEN.read_text(encoding="ascii"))
    for change in ({"media_type": "Text/CSV; x"}, {"profiler": "dsa_kernel.profile 1"}, {"columns": [raw["columns"][0]] * 2001}):
        with pytest.raises(ValidationError):
            pf.DataProfile.model_validate({**raw, **change})


def test_profile_args_accept_nulls_forbid_extras_and_a_free_text_column_name():
    args = pf.ProfileArgs.model_validate({"dataset": "events", "arm_column": "Group", "outcome_column": "Revenue (USD)",
                                          "value_columns": None, "paired": None, "unit_column": None})
    assert args.value_columns is None and args.outcome_blind is True
    for bad in ({"dataset": "events", "extra": 1}, {"dataset": "events", "outcome_blind": False},
                {"dataset": "events", "declared_outcome_type": "time_to_event"}, {"dataset": "Events"}, {"dataset": "x", "arm_column": ""}):
        with pytest.raises(ValidationError):
            pf.ProfileArgs.model_validate(bad)


# --- the fixtures' statistics ---------------------------------------------------------------------------------------------------


def test_the_fixtures_have_the_contracts_statistics():
    p12, sd, sl, m0 = csv("paired12"), csv("paired_skewdiff20"), csv("paired_skewlevel20"), csv("paired_median0_20")
    assert round((p12.B - p12.A).mean(), 4) == 1.6442
    pooled = lambda d: np.r_[d.A, d.B]  # noqa: E731
    assert (g1(p12.B - p12.A), g1(pooled(p12))) == (0.44, 0.13)
    assert (g1(sd.B - sd.A), g1(pooled(sd))) == (2.07, -0.04)
    assert (g1(sl.B - sl.A), g1(pooled(sl))) == (-0.78, 3.87)
    assert (g1(m0.B - m0.A), g1(pooled(m0))) == (4.12, 0.06)
    assert g1(csv("revenue_int30").y) == 2.96
    trap = csv("trap15")
    assert trap.groupby("arm").y.count().to_dict() == {"a": 40, "b": 15}
    assert len(csv("paired12_long")) == 24 and len(csv("clustered_null")) == 400 and csv("clustered_null").unit.nunique() == 40
    assert csv("revenue_int30").y.dtype == np.int64


def test_a_regenerated_fixture_is_the_committed_bytes(tmp_path):
    """Each generator writes next to itself; run one against a copy and compare with the committed CSV."""
    for gen, names in (("gen_paired12.py", ("paired12.csv", "paired12_long.csv")), ("gen_revenue_int30.py", ("revenue_int30.csv",)),
                       ("gen_clustered_null.py", ("clustered_null.csv",)), ("gen_paired_const12.py", ("paired_const12.csv",)),
                       ("gen_revenue_int30_shifted.py", ("revenue_int30_shifted.csv",))):
        copy = tmp_path / gen
        copy.write_text((FIX / gen).read_text(encoding="utf-8"), encoding="utf-8")
        spec = importlib.util.spec_from_file_location(gen[:-3], copy)
        assert spec and spec.loader
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
        for name in names:
            assert (tmp_path / name).read_bytes() == (FIX / name).read_bytes(), name


# --- ADR-0013: the within-arm skew ----------------------------------------------------------------------------------------------


def tiny_skew5() -> pd.DataFrame:
    return pd.DataFrame({"arm": ["a"] * 5 + ["b"] * 5, "y": [1, 2, 3, 4, 5, 6, 7, 8, 9, 40]})


def flag_and_arms(frame: pd.DataFrame, **args: Any) -> tuple[Any, Any]:
    outcome, arms = design.outcome_and_arms(frame, {**LONG, **args})
    return outcome["skew_severe"], arms


@pytest.mark.parametrize("name", ["revenue_int30", "hetero_null55", "contk_spreads", "tiny_skew5"])
@pytest.mark.parametrize("c", [1e-3, 50, 1000])
def test_skew_severe_and_arms_do_not_move_when_a_constant_is_added_to_one_arm(name, c):
    frame = tiny_skew5() if name == "tiny_skew5" else csv(name)
    base = flag_and_arms(frame)
    assert base[0] is not None
    for level in frame.arm.unique():
        shifted = frame.assign(y=frame.y.astype(float) + np.where(frame.arm == level, c, 0.0))
        assert flag_and_arms(shifted) == base, (name, level, c)


def test_the_shift_that_moved_the_pooled_flag_does_not_move_the_within_arm_flag():
    a, b = np.linspace(-1, 1, 80), np.linspace(-1, 1, 10)
    for c in (0, 10):
        frame = pd.DataFrame({"arm": ["a"] * 80 + ["b"] * 10, "y": np.r_[a, b + c]})
        assert flag_and_arms(frame)[0] is False
        assert abs(g1(frame.y)) > 2 or c == 0                       # the pooled G1 does cross the cut at c = 10


def test_one_level_arm_column_flags_a_near_constant_offset_sample_like_no_arm_column():
    y = 1e6 + np.array([0, 1, 2, 3, 40]) * 1e-5               # g1_or_none calls it constant; g1_within's centred test does not
    one_level = pd.DataFrame({"arm": ["a"] * 5, "y": y})
    assert flag_and_arms(one_level)[0] is None
    assert design.outcome_and_arms(one_level[["y"]], {**LONG, "arm_column": None})[0]["skew_severe"] is None


def test_one_arm_g1_within_is_g1_or_none_even_under_a_large_offset():
    y = np.random.default_rng(20261110).lognormal(0, 1, 30)
    for offset in (0.0, 1e6):
        assert design.g1_within([y + offset]) == pytest.approx(design.g1_or_none(y + offset), abs=1e-6)
    assert design.g1_within([y + 1e6]) == pytest.approx(design.g1_within([y]), abs=1e-6)       # raw kstat gives 218 here


def test_unpaired_wide_skew_severe_uses_the_within_arm_g1_not_the_pooled_skew():
    # two symmetric arms far apart: pooled skew is large, within-arm G1_w is ~0 (ADR-0013 Decision 1)
    a = np.linspace(-1, 1, 80)
    b = np.append(np.linspace(-1, 1, 10) + 10, np.full(70, np.nan))
    wide = pd.DataFrame({"A": a, "B": b})
    assert design.outcome_and_arms(wide, {"value_columns": ["A", "B"]})[0]["skew_severe"] is False
    long = pd.DataFrame({"arm": ["A"] * 80 + ["B"] * 10, "y": np.concatenate([a, b[:10]])})
    assert flag_and_arms(long)[0] is False


def test_a_string_outcome_with_arms_gives_a_null_skew_in_long_and_wide():
    frame = pd.DataFrame({"arm": ["a"] * 4 + ["b"] * 4, "y": list("pqrstuvw")})
    assert flag_and_arms(frame)[0] is None
    wide = pd.DataFrame({"A": list("pqrs"), "B": list("tuvw")})
    assert design.outcome_and_arms(wide, {"value_columns": ["A", "B"]})[0]["skew_severe"] is None


def test_arms_constant_but_different_give_a_null_skew():
    frame = pd.DataFrame({"arm": ["a"] * 3 + ["b"] * 4, "y": [1, 1, 1, 2, 2, 2, 2]})
    assert flag_and_arms(frame)[0] is None


def test_arms_of_2_2_and_4_values_give_a_null_skew_as_only_4_values_are_eligible():
    frame = pd.DataFrame({"arm": ["a"] * 2 + ["b"] * 2 + ["c"] * 4, "y": [1, 50, 2, 60, 1, 2, 3, 100]})
    assert flag_and_arms(frame)[0] is None
    assert flag_and_arms(frame)[1]["counts"] == {"a": 2, "b": 2, "c": 4}


def test_the_dominant_arm_case_at_k5_is_severe_a_documented_limit():
    dominant = 10 * np.array([0, 1, 2, 3, 4, 6, 9, 14.0])
    y = np.r_[dominant, *[np.linspace(-0.01, 0.01, 8)] * 4]
    frame = pd.DataFrame({"arm": np.repeat(list("abcde"), 8), "y": y})
    assert round(design.g1_within(np.split(y, 5)), 3) == 2.614 and flag_and_arms(frame)[0] is True


# --- design: skew, n_min, type -------------------------------------------------------------------------------------------------


def test_trap15_is_not_severely_skewed_and_has_n_min_15(tmp_path):
    p = of("trap15", tmp_path, **LONG)
    assert p["outcome"]["skew_severe"] is False and p["arms"]["n_min"] == 15 and p["arms"]["counts"] == {"a": 40, "b": 15}
    assert p["outcome"]["type"] == "continuous" and p["arms"]["column"] == "arm" and p["outcome"]["column"] == "y"


def test_paired12_wide_uses_its_differences_and_has_12_complete_pairs(tmp_path):
    p = of("paired12", tmp_path, paired=True, **WIDE)
    assert p["outcome"]["skew_severe"] is False and p["arms"]["n_min"] == 12 and p["arms"]["k"] == 2
    assert p["outcome"]["column"] == "layout_wide" == p["arms"]["column"]
    assert [c["numeric"] for c in p["columns"]] == [None, None]                     # no per-arm statistic for value columns


def test_paired12_long_gives_the_same_arms_and_outcome_except_the_column(tmp_path):
    wide = of("paired12", tmp_path, paired=True, **WIDE)
    long = of("paired12_long", tmp_path, paired=True, unit_column="unit", arm_column="arm", outcome_column="y")
    assert long["arms"]["counts"] == wide["arms"]["counts"] and long["arms"]["k"] == wide["arms"]["k"]
    assert long["arms"]["n_min"] == wide["arms"]["n_min"]
    assert {**long["outcome"], "column": ""} == {**wide["outcome"], "column": ""}


def test_a_constant_paired_difference_gives_a_null_skew(tmp_path):
    assert of("paired_const12", tmp_path, paired=True, **WIDE)["outcome"]["skew_severe"] is None


def test_revenue_int30_is_whole_numbers_so_type_none_and_the_within_arm_skew_is_severe_for_int_and_float(tmp_path):
    p = of("revenue_int30", tmp_path, **LONG)
    assert p["outcome"]["type"] is None and p["outcome"]["skew_severe"] is True
    floats = tmp_path / "f.csv"
    floats.write_text(csv("revenue_int30").assign(y=lambda d: d.y.astype(float)).to_csv(index=False))
    q = run_profile(tmp_path, floats, **LONG)
    assert q["outcome"] == p["outcome"]


@pytest.mark.parametrize(("name", "expected"), [("paired_skewdiff20", True), ("paired_skewlevel20", False), ("paired_median0_20", True)])
def test_paired_skew_is_read_on_the_differences_not_the_pooled_values(tmp_path, name, expected):
    assert of(name, tmp_path, paired=True, **WIDE)["outcome"]["skew_severe"] is expected
    unpaired = of(name, tmp_path, **WIDE)["outcome"]["skew_severe"]
    assert unpaired is (not expected) if name != "paired_median0_20" else unpaired is False        # pooled: 3.87 vs -0.04 vs 0.06


def test_a_wide_pair_with_29_and_30_values_and_28_complete_rows(tmp_path):
    frame = pd.DataFrame({"A": [float(i) for i in range(31)], "B": [float(i) + 0.5 for i in range(31)]})
    frame.loc[[0, 1], "A"] = None                                                  # A: 29 values
    frame.loc[2, "B"] = None                                                       # B: 30 values; complete rows 31 - 3 = 28
    assert (frame.A.notna().sum(), frame.B.notna().sum(), frame.dropna().shape[0]) == (29, 30, 28)
    path = write(tmp_path, frame.to_csv(index=False))
    paired = run_profile(tmp_path, path, paired=True, **WIDE)["arms"]
    plain = run_profile(tmp_path, path, **WIDE)["arms"]
    assert paired["n_min"] == 28 and plain["n_min"] == 29 and plain["counts"] == {"A": 29, "B": 30}
    long = pd.DataFrame({"unit": [f"u{i}" for i in range(31)] * 2, "arm": ["A"] * 31 + ["B"] * 31, "y": [*frame.A, *frame.B]})
    long = long.dropna(subset=["y"])                                               # a missing outcome may simply be absent
    lpath = write(tmp_path, long.to_csv(index=False), "long")
    lp = run_profile(tmp_path, lpath, paired=True, unit_column="unit", **LONG)["arms"]
    ln = run_profile(tmp_path, lpath, **LONG)["arms"]                              # unpaired, no unit_column (a unit in two arms is clustering)
    assert lp["counts"] == paired["counts"] == ln["counts"] == {"A": 29, "B": 30} and lp["n_min"] == 28 and ln["n_min"] == 29


def test_the_long_and_wide_forms_of_one_dataset_agree_with_missing_values_kept(tmp_path):
    frame = pd.DataFrame({"A": [1.0, 2.0, 4.0, 8.0, None, 16.0], "B": [2.0, None, 5.0, 9.0, 3.0, 40.0]})
    wide = run_profile(tmp_path, write(tmp_path, frame.to_csv(index=False)), **WIDE)
    rows = [(f"u{i}", a, v) for a in "AB" for i, v in enumerate(frame[a])]
    long = pd.DataFrame(rows, columns=["unit", "arm", "y"])                         # the missing cells stay as empty rows
    lng = run_profile(tmp_path, write(tmp_path, long.to_csv(index=False), "l"), **LONG)
    assert lng["arms"]["k"] == wide["arms"]["k"] and lng["arms"]["counts"] == wide["arms"]["counts"]
    assert lng["arms"]["n_min"] == wide["arms"]["n_min"] and {**lng["outcome"], "column": ""} == {**wide["outcome"], "column": ""}
    assert all(c["numeric"] is None for c in wide["columns"])


def test_the_type_rule_on_binary_float_integer_and_string_outcomes(tmp_path):
    def kind(values: list, **extra: Any) -> str | None:
        frame = pd.DataFrame({"arm": ["a", "b"] * (len(values) // 2), "y": values})
        return run_profile(tmp_path, write(tmp_path, frame.to_csv(index=False)), **LONG, **extra)["outcome"]["type"]
    assert kind([0, 1, 1, 0, 1, 0]) == "binary"
    assert kind(["no", "yes", "yes", "no"]) == "binary"                              # exactly two distinct values, numeric or not
    assert kind([0.5, 1.5, 2.5, 0.7, 3.1, 9.9]) == "continuous"
    assert kind([1, 2, 3, 4, 5, 6]) is None and kind([1.0, 2.0, 3.0, 4.0, 5.0, 6.0]) is None
    assert kind(["x", "y", "z", "x", "y", "z"]) is None
    assert kind([0.5, 0.5, 0.5, 0.5]) is None                                        # one level: not binary, not continuous


def test_min_expected_count_and_skew_on_known_values(tmp_path):
    frame = pd.DataFrame({"arm": ["a"] * 10 + ["b"] * 20, "y": [1] * 2 + [0] * 8 + [1] * 8 + [0] * 12})
    p = run_profile(tmp_path, write(tmp_path, frame.to_csv(index=False)), **LONG)
    assert p["outcome"]["type"] == "binary" and p["outcome"]["skew_severe"] is None
    assert p["outcome"]["min_expected_count"] == pytest.approx(min(10 * (10 / 30), 20 * (10 / 30)))        # p = 10/30, n_min = 10
    assert g1([1, 1, 1, 1, 1, 1, 1, 1, 1, 100]) == 3.16 and design.g1_or_none([1.0, 2.0]) is None and design.g1_or_none([5.0] * 9) is None
    assert design.g1_or_none([1.0, 2.0, float("inf")]) is None


def test_a_binary_outcome_with_one_observed_level_passes_with_min_expected_count_zero(tmp_path):
    frame = pd.DataFrame({"arm": ["a", "a", "b", "b"], "y": [0, 0, 0, 0]})
    p = run_profile(tmp_path, write(tmp_path, frame.to_csv(index=False)), declared_outcome_type="binary", **LONG)
    assert p["outcome"]["min_expected_count"] == 0 and p["outcome"]["type"] is None


def test_an_arm_with_no_non_null_outcome_stays_an_arm_with_count_zero_in_both_forms(tmp_path):
    frame = pd.DataFrame({"A": [1.0, 2.0, 3.5, 4.0, 7.0], "B": [None] * 5})
    wide = run_profile(tmp_path, write(tmp_path, frame.to_csv(index=False)), **WIDE)["arms"]
    long = pd.DataFrame([(f"u{i}", a, v) for a in "AB" for i, v in enumerate(frame[a])], columns=["unit", "arm", "y"])
    lpath = write(tmp_path, long.to_csv(index=False), "l")
    for extra in ({}, {"paired": True, "unit_column": "unit"}):
        wide_x = run_profile(tmp_path, write(tmp_path, frame.to_csv(index=False)), **WIDE, **({"paired": True} if extra else {}))["arms"]
        lng = run_profile(tmp_path, lpath, **LONG, **extra)["arms"]
        assert (lng["k"], lng["counts"], lng["n_min"]) == (wide_x["k"], wide_x["counts"], wide_x["n_min"]) == (2, {"A": 5, "B": 0}, 0)
    assert wide["n_min"] == 0


def test_a_paired_string_binary_profiles_the_same_in_the_long_and_the_wide_form(tmp_path):
    wide = run_profile(tmp_path, write(tmp_path, "A,B\nyes,no\nno,no\nyes,yes\n"), paired=True, declared_outcome_type="binary", **WIDE)
    rows = "unit,arm,y\n" + "".join(f"u{i},{a},{v}\n" for a, vs in (("A", "yes no yes"), ("B", "no no yes")) for i, v in enumerate(vs.split()))
    long = run_profile(tmp_path, write(tmp_path, rows, "l"), paired=True, declared_outcome_type="binary",
                       unit_column="unit", **LONG)
    assert long["arms"] == wide["arms"] | {"column": "arm"} and {**long["outcome"], "column": ""} == {**wide["outcome"], "column": ""}
    assert wide["outcome"]["type"] == "binary"


def test_an_integer_arm_label_does_not_change_text_when_one_arm_cell_is_empty(tmp_path):
    full = run_profile(tmp_path, write(tmp_path, "arm,y\n0,1.5\n1,2.5\n1,3.5\n0,4.4\n"), **LONG)["arms"]["counts"]
    gap = run_profile(tmp_path, write(tmp_path, "arm,y\n0,1.5\n1,2.5\n,3.5\n1,4.4\n"), **LONG)["arms"]["counts"]
    assert full == {"0": 2, "1": 2} and gap == {"0": 1, "1": 2}


def test_a_wide_string_outcome_profiles_like_its_long_form(tmp_path):
    wide = run_profile(tmp_path, write(tmp_path, "A,B\nyes,no\nno,no\nno,yes\nyes,no\n"), **WIDE)
    rows = "".join(f"{a},{v}\n" for a, vs in (("A", "yes no no yes"), ("B", "no no yes no")) for v in vs.split())
    long = run_profile(tmp_path, write(tmp_path, "arm,y\n" + rows), **LONG)
    assert wide["outcome"]["type"] == long["outcome"]["type"] == "binary" and wide["arms"]["counts"] == long["arms"]["counts"] == {"A": 4, "B": 4}
    assert wide["outcome"]["min_expected_count"] == long["outcome"]["min_expected_count"]


def test_a_wide_profile_holds_no_per_arm_distinct_count_or_distinct_driven_role(tmp_path):
    binary = run_profile(tmp_path, write(tmp_path, "A,B\n0,1\n0,0\n0,1\n0,1\n0,0\n"), declared_outcome_type="binary", **WIDE)
    ids = run_profile(tmp_path, write(tmp_path, "A,B\n1,10\n2,10\n3,10\n4,11\n"), **WIDE)
    for p in (binary, ids):
        assert [(c["n_unique"], c["role"], c["numeric"]) for c in p["columns"]] == [(None, "numeric", None)] * 2


# --- design: refusals ------------------------------------------------------------------------------------------------------------


def refusal(tmp_path, text: str | bytes, match: str, **args: Any) -> str:
    with pytest.raises(ValueError, match=match) as info:
        run_profile(tmp_path, write(tmp_path, text), **args)
    return str(info.value)


def test_a_declared_type_that_the_data_contradicts_raises_a_mismatch(tmp_path):
    three = "arm,y\na,1\na,2\nb,3\nb,1\n"
    refusal(tmp_path, three, "outcome_type_mismatch: declared binary", declared_outcome_type="binary", **LONG)
    refusal(tmp_path, "arm,y\na,0\na,1\nb,1\nb,0\n", "outcome_type_mismatch: declared continuous", declared_outcome_type="continuous", **LONG)
    refusal(tmp_path, "arm,y\na,0.5\na,1.5\nb,2\nb,1\n", "non-integral", declared_outcome_type="count", **LONG)
    refusal(tmp_path, "arm,y\na,0.5\na,1.5\nb,2\nb,1\n", "non-integral", declared_outcome_type="ordinal", **LONG)
    refusal(tmp_path, "arm,y\na,-1\na,1\nb,2\nb,1\n", "negative", declared_outcome_type="count", **LONG)
    text = refusal(tmp_path, "arm,y\na,lo\na,mid\nb,hi\nb,lo\n", "outcome_type_mismatch", declared_outcome_type="ordinal", **LONG)
    assert text == "outcome_type_mismatch: declared ordinal, data non-numeric labels (order unknown)"
    refusal(tmp_path, "arm,y\na,lo\na,mid\nb,hi\nb,lo\n", "non-numeric", declared_outcome_type="continuous", **LONG)
    refusal(tmp_path, "arm,y\na,lo\na,mid\nb,hi\nb,lo\n", "non-numeric", declared_outcome_type="count", **LONG)


def test_a_small_sample_is_not_a_contradiction(tmp_path):
    p = run_profile(tmp_path, write(tmp_path, "arm,score\na,1\na,2\na,3\nb,\nb,5\nb,4\n"), arm_column="arm", outcome_column="score",
                    declared_outcome_type="ordinal")
    assert p["outcome"]["type"] is None and [c["dtype"] for c in p["columns"]] == ["string", "float"]         # float64: one empty cell
    for declared in ("ordinal", "binary", "count"):                                                      # 0/1 passes any of them
        run_profile(tmp_path, write(tmp_path, "arm,y\na,0\na,1\na,0\na,0\na,1\nb,0\nb,0\nb,0\nb,1\nb,0\n"), declared_outcome_type=declared, **LONG)
    run_profile(tmp_path, write(tmp_path, "arm,y\na,3\na,4\nb,3\nb,4\n"), declared_outcome_type="ordinal", **LONG)


def test_a_constant_or_empty_outcome_raises_outcome_constant(tmp_path):
    refusal(tmp_path, "arm,y\na,2\na,2\nb,2\nb,2\n", "outcome_constant: 1 distinct values", declared_outcome_type="continuous", **LONG)
    refusal(tmp_path, "arm,y\na,\nb,\n", "outcome_constant: 0 distinct values", **LONG)
    refusal(tmp_path, "arm,y\na,\nb,\n", "outcome_constant: 0 distinct values", declared_outcome_type="binary", **LONG)


@pytest.mark.parametrize("args", [
    {"arm_column": "arm"}, {"value_columns": ["A"]}, {"value_columns": ["A", "B"], "arm_column": "arm"},
    {"value_columns": ["A", "B"], "outcome_column": "y"}, {"value_columns": ["A", "A"]}, {"arm_column": "arm", "outcome_column": "nope"},
    {"outcome_column": "y", "paired": True, "arm_column": "arm"}])
def test_an_inconsistent_layout_raises_profile_args(tmp_path, args):
    refusal(tmp_path, "arm,y,A,B\na,1,1,2\nb,2,2,3\n", "profile_args", **args)


def test_the_duplicate_unit_hashes_are_of_the_file_text_not_of_a_float(tmp_path):
    text = refusal(tmp_path, "unit,arm,y\n7,1,1.5\n7,1,2.5\n8,2,3.0\n", "profile_args: duplicate unit", paired=True, unit_column="unit", **LONG)
    h = lambda s: hashlib.sha256(s.encode()).hexdigest()[:8]  # noqa: E731
    assert text == f"profile_args: duplicate unit {h('7')} in arm {h('1')}"


@pytest.mark.parametrize("args", [
    {"arm_column": "y", "outcome_column": "y"}, {"arm_column": "arm", "outcome_column": "arm"},
    {"arm_column": "arm", "outcome_column": "y", "unit_column": "arm"}, {"arm_column": "arm", "outcome_column": "y", "unit_column": "y"},
    {"outcome_column": "y", "unit_column": "y"}])
def test_arm_outcome_and_unit_columns_must_be_pairwise_distinct(tmp_path, args):
    refusal(tmp_path, "arm,y\na,1\nb,2\n", "profile_args", **args)


def test_a_paired_long_profile_with_a_three_level_string_outcome_does_not_crash(tmp_path):
    rows = "unit,arm,y\n" + "".join(f"u{i},{a},{v}\n" for a, vs in (("A", "x y z"), ("B", "y z x")) for i, v in enumerate(vs.split()))
    p = run_profile(tmp_path, write(tmp_path, rows), paired=True, unit_column="unit", **LONG)
    assert p["outcome"]["type"] is None and p["outcome"]["skew_severe"] is None and p["arms"]["n_min"] == 3


def test_paired_long_without_unit_column_names_the_missing_column(tmp_path):
    assert refusal(tmp_path, "unit,arm,y\nu1,a,1\nu1,b,2\n", "profile_args", paired=True, **LONG) == \
        "profile_args: paired long form needs unit_column"


def test_a_duplicate_unit_in_an_arm_raises_with_hashes_only(tmp_path):
    text = refusal(tmp_path, "unit,arm,y\nsecretunit,secretarm,1\nsecretunit,secretarm,2\nsecretunit,other,3\n", "profile_args: duplicate unit",
                   paired=True, unit_column="unit", **LONG)
    h = lambda s: hashlib.sha256(s.encode()).hexdigest()[:8]  # noqa: E731
    assert text == f"profile_args: duplicate unit {h('secretunit')} in arm {h('secretarm')}" and "secret" not in text


def test_clustered_rows_raise_clustered_units_when_not_paired(tmp_path):
    assert refusal(tmp_path, (FIX / "clustered_null.csv").read_bytes(), "clustered_units", paired=False, unit_column="unit", **LONG) == \
        "clustered_units: 40 units for 400 rows"
    ok = run_profile(tmp_path, write(tmp_path, "unit,arm,y\nu1,a,1\nu2,b,2\nu3,a,3\nu4,b,5\n"), unit_column="unit", **LONG)
    assert ok["arms"]["counts"] == {"a": 2, "b": 2}


def test_a_file_over_the_column_limit_raises_profile_too_wide(tmp_path):
    header = ",".join(f"c{i}" for i in range(2001))
    refusal(tmp_path, f"{header}\n" + ",".join("1" for _ in range(2001)) + "\n", r"profile_too_wide: 2001 columns", dataset="events", **{"arm_column": "c0", "outcome_column": "c1"})


def test_an_unparseable_file_names_only_the_exception_type(tmp_path):
    assert refusal(tmp_path, b"", r"profile_unreadable: EmptyDataError", **LONG) == "profile_unreadable: EmptyDataError"


# --- the profile file itself -----------------------------------------------------------------------------------------------------


def test_every_dtype_is_a_family_one_value_has_a_null_std_and_the_file_validates(tmp_path):
    import datetime as dt
    import decimal
    frame = pd.DataFrame({
        "i": [1, 2, 3], "f": [0.5, 1.5, 2.5], "b": [True, False, True], "s": ["x", "y", "z"], "one": [4.0, None, None],
        "ts": pd.to_datetime(["2026-01-01", "2026-01-02", "2026-01-03"]), "td": pd.to_timedelta([1, 2, 3], unit="s"),
        "cat": pd.Categorical(["a", "b", "a"]), "dec": [decimal.Decimal("1.5")] * 3, "day": [dt.date(2026, 1, 1)] * 3,
        "clock": [dt.time(1, 2)] * 3, "raw": [b"a", b"b", b"c"], "nothing": [None, None, None], "mix": [[1], [2], [3]],
        "arm": ["a", "b", "a"], "y": [1.5, 2.5, 3.5]})
    families = {kprofile._family(frame[c]) for c in frame.columns}
    assert families <= set(pf.DtypeFamily.__args__) and families >= {"int", "float", "bool", "string", "timestamp", "duration", "dictionary",
                                                                       "decimal", "date", "time", "binary", "null", "other"}
    p = run_profile(tmp_path, write(tmp_path, pd.DataFrame({"i": [1, 2, 3], "one": [4.0, None, None], "arm": ["a", "b", "a"], "y": [1.5, 2.5, 3.5]}).to_csv(index=False)), **LONG)
    pf.DataProfile.model_validate(p)
    one = next(c for c in p["columns"] if c["name"] == "one")
    assert one["numeric"]["std"] is None and one["n_non_null"] == 1 and one["n_null"] == 2
    assert next(c for c in p["columns"] if c["name"] == "i")["role"] == "id"


def test_a_list_or_struct_valued_column_profiles_as_other_with_null_n_unique(tmp_path, monkeypatch):
    frame = pd.DataFrame({"arm": ["a", "b", "a", "b"], "y": [1.5, 2.5, 3.5, 4.5], "tags": [[1], [2, 3], [], [1]],
                          "meta": [{"k": 1}, {"k": 2}, {"k": 1}, {"k": 3}]})
    monkeypatch.setattr(kprofile.pd, "read_parquet", lambda path: frame)
    p = run_profile(tmp_path, b"PAR1 not really parquet", **LONG)
    for name in ("tags", "meta"):
        col = next(c for c in p["columns"] if c["name"] == name)
        assert col["dtype"] == "other" and col["n_unique"] is None and col["n_non_null"] == 4
    pf.DataProfile.model_validate(p)


@pytest.mark.parametrize("args", [{"outcome_column": "y", "arm_column": "arm"}, {"outcome_column": "x", "arm_column": "y"},
                                  {"value_columns": ["x", "y"]}])
def test_a_list_valued_layout_column_is_a_named_profile_args_refusal(tmp_path, monkeypatch, args):
    frame = pd.DataFrame({"arm": ["a", "b", "a", "b"], "x": [1.5, 2.5, 3.5, 4.5], "y": [[1], [2], [3], [4]]})
    monkeypatch.setattr(kprofile.pd, "read_parquet", lambda path: frame)
    with pytest.raises(ValueError, match="profile_args: column .* holds list or struct values"):
        run_profile(tmp_path, b"PAR1 not really parquet", **args)


def test_a_mixed_int_and_str_object_column_profiles_as_other_with_no_numeric_summary(tmp_path, monkeypatch):
    frame = pd.DataFrame({"arm": ["a", "b"] * 3, "y": [1.5, 2.5, 3.5, 4.5, 5.5, 6.5], "code": [1, "x", 2, "y", 3, "z"]})
    monkeypatch.setattr(kprofile.pd, "read_parquet", lambda path: frame)
    p = run_profile(tmp_path, b"PAR1 not really parquet", **LONG)
    col = next(c for c in p["columns"] if c["name"] == "code")
    assert col["dtype"] == "other" and col["numeric"] is None
    pf.DataProfile.model_validate(p)


def test_an_all_empty_csv_column_is_float_with_no_numeric_summary(tmp_path):
    csv_text = "arm,y,e\na,1.5,\nb,2.5,\n"
    p = run_profile(tmp_path, write(tmp_path, csv_text), outcome_column="y", arm_column="arm")
    col = next(c for c in p["columns"] if c["name"] == "e")
    assert col["dtype"] == "float" and col["n_non_null"] == 0 and col["numeric"] is None


def test_a_file_with_the_parquet_magic_goes_to_the_parquet_reader(tmp_path, monkeypatch):
    """The host venv has no pyarrow: the reader is injected, the `PAR1` branch and media type are what is under test."""
    monkeypatch.setattr(kprofile.pd, "read_parquet", lambda path: pd.DataFrame({"arm": ["a", "b", "a", "b"], "y": [1.5, 2.5, 3.5, 4.5]}))
    p = run_profile(tmp_path, b"PAR1 not really parquet", **LONG)
    assert p["media_type"] == "application/vnd.apache.parquet" and p["arms"]["counts"] == {"a": 2, "b": 2}


def test_the_profile_is_deterministic_and_validates_as_the_filters_copy(tmp_path):
    first = run_profile(tmp_path, FIX / "trap15.csv", **LONG)
    a = (tmp_path / "profile.json").read_bytes()
    run_profile(tmp_path, FIX / "trap15.csv", **LONG)
    assert (tmp_path / "profile.json").read_bytes() == a
    validate_profile(first)
    assert first["sha256"] == hashlib.sha256((FIX / "trap15.csv").read_bytes()).hexdigest() and first["media_type"] == "text/csv"
    assert first["profiler"] == kprofile.PROFILER == "dsa_kernel.profile 1.3.0" and first["image_digest"] == DIGEST
    assert re.search(r'^__version__ = "(\d+\.\d+\.\d+)"$', (ROOT / "images/ds-py/dsa_kernel/profile.py").read_text(), re.M)   # the CLI's regex


def test_no_per_arm_outcome_statistic_appears_anywhere_in_the_json(tmp_path):
    p = of("trap15", tmp_path, **LONG)
    text = (tmp_path / "profile.json").read_text()
    frame = csv("trap15")
    for arm, values in frame.groupby("arm").y:
        for stat in (values.mean(), values.std(), values.median()):                  # full precision: a pooled value cannot equal one
            assert repr(float(stat)) not in text, arm
    assert set(p["outcome"]) == {"column", "type", "skew_severe", "min_expected_count"} and set(p["arms"]) == {"column", "k", "counts", "n_min"}


def test_pii_lists_entity_types_never_values(tmp_path):
    text = f"id,note,arm,y\n1,{fake_pii.PLANTED_EMAIL},a,1.5\n2,hello,b,2.5\n3,{fake_pii.PLANTED_NAME},a,3.5\n"
    p = run_profile(tmp_path, write(tmp_path, text), **LONG)
    notes = next(c for c in p["columns"] if c["name"] == "note")
    assert notes["pii"] == ["EMAIL_ADDRESS", "PERSON"] and (tmp_path / "profile.json").read_text().count("example.org") == 0
    assert "Jane" not in (tmp_path / "profile.json").read_text()


def test_the_scan_reads_only_sample_rows_values(tmp_path):
    text = "id,note,arm,y\n1,hello,a,1.5\n2,hello,b,2.5\n3," + fake_pii.PLANTED_EMAIL + ",a,3.5\n"
    assert next(c for c in run_profile(tmp_path, write(tmp_path, text), sample_rows=2, **LONG)["columns"] if c["name"] == "note")["pii"] == []
    assert next(c for c in run_profile(tmp_path, write(tmp_path, text), sample_rows=3, **LONG)["columns"] if c["name"] == "note")["pii"] == ["EMAIL_ADDRESS"]


def test_free_text_headers_are_kept_as_the_file_has_them(tmp_path):
    p = run_profile(tmp_path, FIX / "headers_free.csv", arm_column="Group", outcome_column="Revenue (USD)")
    assert p["arms"]["column"] == "Group" and p["outcome"]["column"] == "Revenue (USD)" and p["arms"]["counts"] == {"control": 6, "variant": 6}
    assert [c["name"] for c in p["columns"]] == ["Group", "Revenue (USD)"]


def test_design_loads_by_path_and_imports_only_numpy_scipy_pandas_and_the_standard_library():
    path = ROOT / "images" / "ds-py" / "dsa_kernel" / "design.py"
    spec = importlib.util.spec_from_file_location("design_by_path", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)                                                 # no dsa_kernel package needed
    imported = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported.add((node.module or "").split(".")[0])
    assert imported <= {"__future__", "hashlib", "math", "collections", "typing", "numpy", "pandas", "scipy"}, imported
    assert kprofile.design is design and module.outcome_and_arms.__name__ == "outcome_and_arms"


def test_outcome_and_arms_is_a_pure_function_of_a_frame_and_profile_args():
    frame = csv("trap15")
    args = pf.ProfileArgs(dataset="events", arm_column="arm", outcome_column="y")
    before = frame.copy()
    assert design.outcome_and_arms(frame, args) == design.outcome_and_arms(frame, args.model_dump())
    pd.testing.assert_frame_equal(frame, before)


# --- the cookbook's paths --------------------------------------------------------------------------------------------------------


def test_the_profile_of_an_ab_dataset_resolves_every_profile_path_of_the_cookbook_and_the_table(tmp_path):
    rng = np.random.default_rng(1)
    frame = pd.DataFrame({"user_id": range(400), "variant": ["control", "treatment"] * 200, "converted": rng.binomial(1, 0.2, 400)})
    p = run_profile(tmp_path, write(tmp_path, frame.to_csv(index=False)), unit_column="user_id", arm_column="variant", outcome_column="converted",
                    declared_outcome_type="binary")
    cookbook = (ROOT / "cookbooks" / "stats" / "ab_test.md").read_text(encoding="utf-8")
    paths = re.findall(r"\$profile\.([a-z_.]+)", cookbook)
    assert paths and {"outcome.type", "arms.n_min", "arms.k", "outcome.skew_severe", "outcome.min_expected_count"} <= set(paths)
    for path in paths:
        node: Any = p
        for part in path.split("."):
            assert isinstance(node, dict) and part in node, path
            node = node[part]
    mapping = dict(re.findall(r"(\w+): \$profile\.([a-z_.]+)", cookbook))
    header = (ROOT / "skills" / "stats.test_selection" / "tables" / "test_selector.csv").read_text(encoding="utf-8").splitlines()[0].split(",")
    columns = {h.removeprefix("profile.") for h in header if h.startswith("profile.")}
    assert columns == {"outcome.type", "n_min", "skew_severe", "min_expected_count"}
    assert {"n_min", "skew_severe", "min_expected_count"} <= set(mapping) and p["outcome"]["type"] == "binary" and p["outcome"]["min_expected_count"] > 5


# --- the table preview (M7 section 32.8; M4b Revision 30 item 3; UX-5) ------------------------------------------------------------


def run_preview(tmp_path: Path, source: Path | str | bytes, sample_rows: int = 200, **args: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """The kernel module with `preview_out`: (the profile, the preview document), both parsed."""
    path = source if isinstance(source, Path) else write(tmp_path, source)
    out, prev = tmp_path / "profile.json", tmp_path / "table_preview.json"
    kprofile.profile(path, out=out, preview_out=prev, sample_rows=sample_rows, args={"dataset": "events", "image_digest": DIGEST, **args})
    return json.loads(out.read_text(encoding="utf-8")), json.loads(prev.read_text(encoding="utf-8"))


def numbered(n: int) -> str:
    return "i,s\n" + "".join(f"{k},v{k}\n" for k in range(1, n + 1))


@pytest.mark.parametrize(("n", "head", "tail"), [(0, [], []), (5, [1, 2, 3, 4, 5], []), (15, list(range(1, 11)), list(range(11, 16))),
                                                 (20, list(range(1, 11)), list(range(11, 21))), (21, list(range(1, 11)), list(range(12, 22))),
                                                 (12340, list(range(1, 11)), list(range(12331, 12341)))])
def test_head_and_tail_hold_ten_and_ten_rows_numbered_from_one(tmp_path, n, head, tail):
    from ds_agents.api.models import TablePreviewDoc

    profile, doc = run_preview(tmp_path, numbered(n))
    assert kprofile.PREVIEW_HEAD == kprofile.PREVIEW_TAIL == 10
    assert [r["n"] for r in doc["head"]] == head and [r["n"] for r in doc["tail"]] == tail
    assert [r["cells"] for r in doc["head"] + doc["tail"]] == [[str(k), f"v{k}"] for k in head + tail]
    assert doc["n_rows"] == profile["n_rows"] == n and doc["columns"] == ["i", "s"] and doc["masked"] == []
    assert doc["sha256"] == profile["sha256"]
    TablePreviewDoc.model_validate(doc)
    pf.TablePreviewDoc.model_validate(doc)


def test_the_cell_rule_and_the_64_character_cut(tmp_path):
    text = "b,k,f,g,s\nTrue,1,1.5,3,short\nFalse,-20,2.0,,{}\n".format("x" * 100)
    _, doc = run_preview(tmp_path, text)
    assert doc["head"] == [{"n": 1, "cells": ["true", "1", "1.5", "3.0", "short"]},
                           {"n": 2, "cells": ["false", "-20", "2.0", None, "x" * 64]}]


def test_a_late_email_and_an_int64_phone_column_are_both_masked(tmp_path, monkeypatch):
    # ADR-0018 2.4's golden: `notes` is null in the first 12,000 rows and holds an email in row 12,339, out of the profile's sample:
    # only the scan of the emitted cells finds it. `phone` is read as int64, which the string scan skips; since UX-9 the profile
    # flags it by its name and the shape of its values (PHONE_NUMBER, no numeric summary), and the emitted scan finds it too.
    class DigitPhones(fake_pii.FakePII):
        """fake_pii's patterns plus a bare run of 11 digits as PHONE_NUMBER, so an int64 phone cell can be detected."""

        def analyze(self, text):
            return super().analyze(text) + [fake_pii.Span("PHONE_NUMBER", m.start(), m.end()) for m in re.finditer(r"\b\d{11}\b", text)]

    import dsa_kernel.pii as kpii
    engine = DigitPhones()
    monkeypatch.setattr(kpii, "_engine", lambda: engine)
    rows = []
    for k in range(1, 12341):
        note = "" if k <= 12000 else (f"write to {fake_pii.PLANTED_EMAIL}" if k == 12339 else f"note {k}")
        rows.append(f"{k},{note},{15550100000 + k}\n")
    profile, doc = run_preview(tmp_path, "id,notes,phone\n" + "".join(rows))
    by_name = {c["name"]: c for c in profile["columns"]}
    assert by_name["notes"]["pii"] == [] and by_name["phone"]["pii"] == ["PHONE_NUMBER"] and by_name["phone"]["dtype"] == "int"
    assert by_name["phone"]["numeric"] is None and by_name["id"]["numeric"] is not None
    assert profile["n_rows"] == 12340 and doc["masked"] == ["notes", "phone"]
    assert [r["n"] for r in doc["tail"]][-2] == 12339
    for row in doc["head"] + doc["tail"]:
        assert row["cells"][1:] == ["***", "***"] and row["cells"][0] == str(row["n"])
    assert "example.org" not in (tmp_path / "table_preview.json").read_text(encoding="utf-8")


def test_an_email_across_the_64_character_cut_is_found_by_the_emitted_scan(tmp_path):
    # review w21: the scan reads each emitted cell before the cut, so an email that straddles character 64 masks its column
    note = "x" * 50 + " " + fake_pii.PLANTED_EMAIL
    rows = "".join(f"{k},{note if k == 995 else 'ok'}\n" for k in range(1, 1001))
    profile, doc = run_preview(tmp_path, "id,notes\n" + rows)
    assert next(c for c in profile["columns"] if c["name"] == "notes")["pii"] == []
    assert doc["masked"] == ["notes"] and all(r["cells"][1] == "***" for r in doc["head"] + doc["tail"])


def test_a_profile_flagged_column_is_masked_missing_cells_included(tmp_path):
    text = f"id,email,y\n1,{fake_pii.PLANTED_EMAIL},1.5\n2,,2.5\n3,a@b.example,3.5\n"
    profile, doc = run_preview(tmp_path, text)
    assert next(c for c in profile["columns"] if c["name"] == "email")["pii"] == ["EMAIL_ADDRESS"]
    assert doc["masked"] == ["email"] and [r["cells"] for r in doc["head"]] == [["1", "***", "1.5"], ["2", "***", "2.5"], ["3", "***", "3.5"]]


def test_two_runs_give_equal_preview_bytes_and_the_profile_is_the_one_written_without_a_preview(tmp_path):
    source = write(tmp_path, numbered(33), "src.csv")
    run_preview(tmp_path, source)
    first, prof_with = (tmp_path / "table_preview.json").read_bytes(), (tmp_path / "profile.json").read_bytes()
    run_preview(tmp_path, source)
    assert (tmp_path / "table_preview.json").read_bytes() == first
    assert first == json.dumps(json.loads(first), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    run_profile(tmp_path, source)
    assert (tmp_path / "profile.json").read_bytes() == prof_with


def test_the_preview_is_read_by_no_prompt_builder(tmp_path):
    # M7 section 32.8 names `[withheld: egress_rule_missing:input:table_preview.json:x]`; the filter's `input:` rule
    # (policy/data_policy.py `_rule_input`) answers `[metadata only: table_preview.json]` for every input kind but profile.json.
    # Either way no cell and no column name reaches a model (UX-5 reports the wording to the lead).
    from ds_agents.policy.data_policy import DataPolicyFilter

    run_preview(tmp_path, "SENTINEL_COLUMN,v\nSENTINEL_CELL,1\n")
    text = (tmp_path / "table_preview.json").read_text(encoding="utf-8")
    for policy in ("cloud_ok", "redacted"):
        shown = DataPolicyFilter().filter_text(text, data_policy=policy, source="input:table_preview.json:x")
        assert shown == "[metadata only: table_preview.json]" and "SENTINEL" not in shown


# --- the tool ----------------------------------------------------------------------------------------------------------------------

AB_CSV ="user,arm,y\n" + "".join(f"u{i},{'a' if i % 2 else 'b'},{0.5 + i}\n" for i in range(12))


def pins(*entries: tuple[str, str | None]) -> ImagePinFile:
    allowed = [{"id": i, "tag": "dsa/ds-py:aaaaaaaaaaaa", "lock_sha256": "a" * 64, "built_at": "t", "profiler_version": v} for i, v in entries]
    current = {**allowed[-1], "dockerfile_sha256": "b" * 64, "build_s": 1.0}
    return ImagePinFile.model_validate({"schema_v": 1, "images": {"ds-py": {"current": current, "allowed": allowed}}})


@pytest.fixture
def world(make, monkeypatch):  # noqa: F811
    w = World(make, monkeypatch)
    monkeypatch.setitem(tools._IMPLS, PROF, pf.PROFILE)
    state = {"rows": 200}

    async def sample_rows(conn):
        return state["rows"]
    pf.configure(sample_rows=sample_rows, pins=lambda: pins((IMAGE_DIGEST, "1.3.0")))
    w.state = state
    yield w
    pf.reset()
    st.reset()


def prepare_world(world, tmp_path, data: str = AB_CSV, *, args: dict | None = None, edit=None, outputs=True, budget=None, preview=False,
                  edit_preview=None, **kernel_args):
    """A rig whose fake sandboxd serves the profile.json the real kernel module writes for `data`; `edit(dict)` forges a field. With
    `preview` the step also declares a `table_preview.json` output and the sandboxd serves the kernel's document (`edit_preview`)."""
    kernel_args = kernel_args or {"unit_column": "user", "arm_column": "arm", "outcome_column": "y"}
    raw = data.encode()
    sha = hashlib.sha256(raw).hexdigest()
    src = tmp_path / "src.csv"
    src.write_bytes(raw)
    out = tmp_path / "profile.json"
    prev = tmp_path / "table_preview.json"
    kprofile.profile(src, out=out, sample_rows=200, args={"dataset": "events", "image_digest": IMAGE_DIGEST, **kernel_args},
                     **({"preview_out": prev} if preview else {}))
    profile = json.loads(out.read_text())
    if edit:
        edit(profile)
    body = json.dumps(profile, sort_keys=True, separators=(",", ":")).encode()
    world.sd.files["profile.json"] = body
    step = tool_step(PROF, args=args if args is not None else {"dataset": "events", **kernel_args},
                     inputs=(InputBinding(name="events", source="run.events"),),
                     outputs=((ArtifactContract(name="profile", kind="profile.json"),) if outputs else ())
                     + ((ArtifactContract(name="preview", kind="table_preview.json"),) if preview else ()),
                     **({"budget": budget} if budget is not None else {}))
    run_input = RunInput(name="events", kind="dataset.tabular", sha256=sha, alias=f"art://{PROJECT}/{RUN}/_run/events")
    rig = world.rig(step, inputs=(run_input,))
    rig.blobs.blobs[hashlib.sha256(body).hexdigest()] = body
    if preview:
        doc = json.loads(prev.read_text())
        if edit_preview:
            edit_preview(doc)
        raw_doc = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
        world.sd.files["table_preview.json"] = raw_doc
        rig.blobs.blobs[hashlib.sha256(raw_doc).hexdigest()] = raw_doc
    return rig, sha, body


def profiler_body(rig) -> dict:
    return next(b for b in bodies(rig) if isinstance(b.get("data"), dict) and "expected" in b["data"])


async def test_the_tool_returns_the_profile_as_text_writes_it_under_the_declared_output_and_records_the_cell(world, tmp_path):
    rig, sha, raw = prepare_world(world, tmp_path)
    result = await go(world, rig)
    assert result.status == "succeeded" and [o.name for o in result.outputs] == ["profile"]
    body = profiler_body(rig)
    assert body["text"] == raw.decode() and body["written"][0]["sha256"] == hashlib.sha256(raw).hexdigest()
    assert body["data"]["expected"] == {"input": "events", "sha256": sha, "image_digest": IMAGE_DIGEST, "profiler": "dsa_kernel.profile 1.3.0"}
    (request,) = world.sd.requests
    assert request["code"] == body["data"]["code"] and request["collect"] == [{"path": "profile.json", "max_bytes": st.COLLECT_ASK_BYTES}]
    assert request["inputs"] == [["events", sha]] and request["cell_id"] == body["data"]["lineage"]["profile"]["cells"][0]
    assert body["data"]["lineage"]["profile"]["inputs"] == [["events", sha]]
    pf.DataProfile.model_validate_json(body["text"])


async def test_the_cell_is_the_fixed_call_with_sample_rows_filled_in_and_args_only_inside_the_json_literal(world, tmp_path):
    hostile = 'x"); import os; os.system("id"); ("'
    data = f'user,arm,y,{hostile.replace(",", "")}\n' + "".join(f"u{i},{'a' if i % 2 else 'b'},{0.5 + i},1\n" for i in range(8))
    column = data.splitlines()[0].split(",")[3]
    world.state["rows"] = 37
    rig, _, _ = prepare_world(world, tmp_path, data, args={"dataset": "events", "arm_column": column, "outcome_column": "y", "unit_column": "user"},
                              arm_column=column, outcome_column="y", unit_column="user")
    assert (await go(world, rig)).status == "succeeded"
    code = world.sd.requests[0]["code"]
    tree = ast.parse(code)
    first, second, call = tree.body
    assert ast.unparse(first) == "from dsa_kernel.profile import profile" and ast.unparse(second) == "import json"
    assert isinstance(call, ast.Expr) and isinstance(call.value, ast.Call) and ast.unparse(call.value.func) == "profile"
    assert ast.unparse(call.value.args[0]) == "DSA_INPUTS['events']"
    keywords = {k.arg: k.value for k in call.value.keywords}
    assert set(keywords) == {"out", "sample_rows", "args"} and ast.unparse(keywords["out"]) == "DSA_OUT / 'profile.json'"
    assert ast.literal_eval(keywords["sample_rows"]) == 37
    loads = keywords["args"]
    assert isinstance(loads, ast.Call) and ast.unparse(loads.func) == "json.loads" and isinstance(loads.args[0], ast.Constant)
    parsed = json.loads(loads.args[0].value)
    assert parsed["arm_column"] == column and parsed["dataset"] == "events" and parsed["image_digest"] == IMAGE_DIGEST
    assert loads.args[0].value.encode() == jcs(parsed)                              # the JCS text, as written
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert "os" not in names and "system" not in names


def test_cell_source_refuses_anything_but_an_input_name_for_the_dataset():
    with pytest.raises(ValueError, match="dataset"):
        pf.cell_source("events']); import os; (['", {}, 1)
    assert pf.cell_source("events", {"a": 1}, 5).splitlines()[2].startswith("profile(DSA_INPUTS['events'], out=DSA_OUT / \"profile.json\", sample_rows=5")


async def test_a_dataset_given_as_the_inputs_alias_is_mapped_back_to_its_name(world, tmp_path):
    rig, _, _ = prepare_world(world, tmp_path, args={"dataset": f"art://{PROJECT}/{RUN}/_run/events", "unit_column": "user",
                                                     "arm_column": "arm", "outcome_column": "y"})
    assert (await go(world, rig)).status == "succeeded"
    assert "DSA_INPUTS['events']" in world.sd.requests[0]["code"]


async def test_a_dataset_that_is_not_an_input_ends_the_attempt_profile_args(world, tmp_path):
    rig, _, _ = prepare_world(world, tmp_path, args={"dataset": "other", "arm_column": "arm", "outcome_column": "y"})
    result = await go(world, rig)
    assert result.status == "failed" and result.error.failure == "error" and result.error.message.startswith("bad_args")
    assert world.sd.requests == []


async def test_an_alias_that_names_no_input_of_the_step_is_bad_args(world, tmp_path):
    rig, _, _ = prepare_world(world, tmp_path, args={"dataset": f"art://{PROJECT}/{RUN}/_run/nothere", "arm_column": "arm",
                                                     "outcome_column": "y"})
    result = await go(world, rig)
    assert result.status == "failed" and result.error.failure == "error" and result.error.message.startswith("bad_args")
    assert world.sd.requests == [] and world.sd.count("/v1/kernels") == 0


async def test_a_step_with_no_profile_output_ends_the_attempt_before_any_execute(world, tmp_path):
    rig, _, _ = prepare_world(world, tmp_path, outputs=False)
    result = await go(world, rig)
    assert result.status == "failed" and "profile.json output" in result.error.message and world.sd.requests == []


async def test_sample_rows_is_read_at_issue(world, tmp_path):
    rig, _, _ = prepare_world(world, tmp_path)
    world.state["rows"] = 11
    await go(world, rig)
    assert "sample_rows=11" in world.sd.requests[0]["code"]


@pytest.mark.parametrize(("field", "value"), [("sha256", "f" * 64), ("input", "other"), ("image_digest", "sha256:" + "e" * 64),
                                                ("profiler", "dsa_kernel.profile 9.9.9")])
async def test_the_tool_refuses_a_profile_whose_provenance_differs_from_what_it_sent(world, tmp_path, field, value):
    rig, _, _ = prepare_world(world, tmp_path, edit=lambda p: p.update({field: value}))
    result = await go(world, rig)
    assert result.status == "failed" and result.error.failure == "error" and result.error.message == f"profile_provenance: {field}"


async def test_an_execute_response_from_another_image_ends_profile_provenance_though_the_file_is_right(world, tmp_path):
    world.sd.executes = [{"image_digest": "sha256:" + "e" * 64}]
    rig, _, _ = prepare_world(world, tmp_path)
    result = await go(world, rig)
    assert result.status == "failed" and result.error.failure == "error" and result.error.message == "profile_provenance: image_digest"


async def test_a_profile_that_fails_the_model_is_refused(world, tmp_path):
    rig, _, _ = prepare_world(world, tmp_path, edit=lambda p: p["columns"][0].update({"dtype": "VARCHAR(9)"}))
    result = await go(world, rig)
    assert result.error.failure == "error" and result.error.message.startswith("profile_invalid: columns.0.dtype")


async def test_the_expected_profiler_comes_from_the_pin_entry_of_the_steps_pinned_id(world, tmp_path):
    newer = "sha256:" + "9" * 64
    pf.configure(pins=lambda: pins((IMAGE_DIGEST, "0.9.0"), (newer, "1.1.0")))               # the run is pinned to the older id
    rig, _, _ = prepare_world(world, tmp_path, edit=lambda p: p.update({"profiler": "dsa_kernel.profile 0.9.0"}))
    assert (await go(world, rig)).status == "succeeded"
    rig2, _, _ = prepare_world(world, tmp_path)                                            # the newer id's version is not this run's
    world.sd.stored.clear()
    result = await go(world, rig2)
    assert result.error.message == "profile_provenance: profiler"


async def test_a_pin_entry_with_no_profiler_version_ends_profiler_unavailable_before_any_kernel_call(world, tmp_path):
    pf.configure(pins=lambda: pins((IMAGE_DIGEST, None)))
    rig, _, _ = prepare_world(world, tmp_path)
    result = await go(world, rig)
    assert result.status == "failed" and result.error.failure == "error" and result.error.message == "profiler_unavailable"
    assert world.sd.requests == [] and world.sd.count("/v1/kernels") == 0
    pf.configure(pins=lambda: pins(("sha256:" + "9" * 64, "1.1.0")))                          # no entry for the pinned id at all
    world.sd.stored.clear()
    assert (await go(world, prepare_world(world, tmp_path)[0])).error.message == "profiler_unavailable"


@pytest.mark.parametrize(("evalue", "message"), [
    ("clustered_units: 40 units for 400 rows", "clustered_units: 40 units for 400 rows"),
    ("outcome_type_mismatch: declared binary, data 3 distinct values", "outcome_type_mismatch: declared binary, data 3 distinct values"),
    ("outcome_constant: 1 distinct values", "outcome_constant: 1 distinct values"),
    ("profile_args: paired long form needs unit_column", "profile_args: paired long form needs unit_column"),
    ("profile_too_wide: 2001 columns", "profile_too_wide"),
    ("KeyError: 'x' secret row text", "profile_cell_error")])
async def test_a_refusing_cell_ends_the_attempt_error_named_by_its_code(world, tmp_path, evalue, message):
    world.sd.executes = [{"status": "error", "outputs": [], "error": {"ename": "ValueError", "evalue": evalue, "traceback_tail": ""}}]
    rig, _, _ = prepare_world(world, tmp_path)
    result = await go(world, rig)
    assert result.status == "failed" and result.error.failure == "error" and result.error.message == message


async def test_a_missing_profile_file_ends_profile_missing(world, tmp_path):
    rig, _, _ = prepare_world(world, tmp_path)
    world.sd.files.clear()                                                                     # the cell wrote nothing
    result = await go(world, rig)
    assert result.error.failure == "error" and result.error.message.startswith("profile_missing")


class CappedLedger(FakeLedger):
    """A `step_remaining` that honours the caps, as `PgLedger`'s does."""

    async def step_remaining(self, conn, run_id, step_id, attempt, caps):
        return {k: min(v, caps[k]) for k, v in (await super().step_remaining(conn, run_id, step_id, attempt, caps)).items()}


async def test_a_profiler_step_with_sandbox_cpu_s_above_zero_runs_under_a_ledger_that_honours_the_caps(world, tmp_path):
    rig, _, _ = prepare_world(world, tmp_path, budget=Budget(usd=0, tokens=0, wall_s=120, tool_calls=1, sandbox_cpu_s=100))
    rig.ledger = CappedLedger(600, 600)
    assert (await go(world, rig)).status == "succeeded"
    assert world.sd.requests[0]["timeout_s"] == 50                                         # the cap 100 / 2 cpus, not the 600 left


async def test_a_profiler_step_with_sandbox_cpu_s_zero_ends_budget(world, tmp_path):
    rig, _, _ = prepare_world(world, tmp_path, budget=Budget(usd=0, tokens=0, wall_s=120, tool_calls=1, sandbox_cpu_s=0))
    rig.ledger = CappedLedger(600, 600)
    result = await go(world, rig)
    assert result.status == "failed" and result.error.failure == "budget" and world.sd.requests == []


@pytest.mark.parametrize("error", [BlobNotFound("a" * 64), BlobCorrupt("a" * 64)])
async def test_a_collected_profile_that_cannot_be_read_after_a_200_commits_the_reservation_estimated(world, tmp_path, error):
    rig, _, body = prepare_world(world, tmp_path)
    real = rig.blobs.get_bytes

    async def unreadable(sha256):
        if sha256 == hashlib.sha256(body).hexdigest():                                          # only the collected profile
            raise error
        return await real(sha256)
    rig.blobs.get_bytes = unreadable
    result = await go(world, rig)
    assert result.status == "failed" and world.sd.count("/execute") == 1
    (commit,) = [k for k in rig.ledger.kinds("commit") if "sandbox_seconds" in k["actual"]]
    assert commit["estimated"] is True and commit["actual"] == {"sandbox_seconds": Decimal(240)} and len(rig.ledger.kinds("release")) == 1   # the runtime's tool_calls
    assert len(world.store.executions) == 1 and world.store.executions[0]["status"] == "ok"


async def test_timeouts_and_oom_end_like_every_sandbox_call(world, tmp_path):
    for status, failure in (("timeout", "timeout"), ("oom", "oom"), ("lost", "transient")):
        world.sd.executes = [{"status": status, "oom_killed": status == "oom", "oom_cause": "limit" if status == "oom" else None}]
        world.sd.stored.clear()
        rig, _, _ = prepare_world(world, tmp_path)
        assert (await go(world, rig)).error.failure == failure


async def test_a_missing_input_blob_ends_error_and_a_lost_execute_ends_transient(world, tmp_path):
    world.sd.stages = [("http", 404, {"code": "not_found", "message": "blob"})]
    rig, _, _ = prepare_world(world, tmp_path)
    assert (await go(world, rig)).error.failure == "error"
    world.sd.stages = []
    world.sd.executes = [("http", 409, {"code": "disk_low", "message": "m"})]
    rig2, _, _ = prepare_world(world, tmp_path)
    assert (await go(world, rig2)).error.failure == "transient"
    assert events_of(rig2, "service.degraded") == [{"service": "sandbox", "reason": "disk_low"}]


async def test_two_runs_on_one_input_give_the_same_profile_sha256(world, tmp_path):
    shas = []
    for n in (1, 2):
        world.sd.stored.clear()
        rig, _, _ = prepare_world(world, tmp_path / f"r{n}" if (tmp_path / f"r{n}").mkdir() is None else tmp_path)
        await go(world, rig)
        shas.append(profiler_body(rig)["written"][0]["sha256"])
    assert shas[0] == shas[1]


@pytest.fixture
async def env(pg_dsn):
    from tests.engine.support import Env
    harness = Env(pg_dsn)
    try:
        yield harness
    finally:
        await harness.close()


async def test_a_fork_takes_the_profile_from_the_memo_for_the_same_input_sha_and_runs_it_again_for_another(env):
    """A profile-shaped step (bound to a run input, one sandbox call) before `at_step`: the fork's memo serves it, no new call."""
    from psycopg.types.json import Jsonb

    from tests.engine.substrate_child import FixtureProgram, fixture_plan, task
    from tests.engine.test_substrate_dag import ended
    calls: list[str] = []

    def plan_with(sha: str):
        def build(run: str):
            profile = task("p.profile", calls=(("tool", 0.0),)).model_copy(
                update={"inputs": (InputBinding(name="events", source="run.events"),)})
            base = fixture_plan(run, (profile, task("p.down", reads=("p.profile",), calls=(("tool", 0.0),))))
            return base.model_copy(update={"inputs": (RunInput(name="events", kind="dataset.tabular", sha256=sha,
                                                               alias=f"art://demo/{run}/_run/events"),)})
        return build

    async def on_call(step_id, seq, attempt):
        calls.append(step_id)

    async def run_of(n: int, sha: str, parent: str | None = None) -> str:
        build = plan_with(sha)
        run, _ = await env.plan_run(n, build, notify=parent is None)
        if parent is None:
            await env.worker("w-a", FixtureProgram(plan_with("a" * 64), on_call=on_call))
        else:
            await env.sql("UPDATE core.runs SET fork_of = %s WHERE id = %s",
                          (Jsonb({"run": parent, "revision": 1, "at_step": "p.down"}), run))
            await env.sql("SELECT pg_notify('run_events', %s)", (run + ":1",))
        await ended(env, run)
        return run

    parent = await run_of(1, "a" * 64)
    assert calls == ["p.profile", "p.down"]
    # the parent's worker serves the forks too; plan_of is by run id, so each fork's own plan is the one stored for it
    stored = await run_of(2, "a" * 64, parent)
    assert calls == ["p.profile", "p.down", "p.down"]                                   # the same sha: only p.down ran again
    out = "SELECT outputs->0->>'sha256' FROM core.step_attempts WHERE run_id = %s AND step_id = 'p.profile' AND status = 'succeeded'"
    assert await env.sql(out, (stored,)) == await env.sql(out, (parent,))                # the very profile bytes, no new one
    await run_of(3, "b" * 64, parent)
    assert calls[3:] == ["p.profile", "p.down"]                                          # another sha: the profile step ran again


def test_the_tool_is_registered_only_on_request_and_names_its_seam(monkeypatch):
    monkeypatch.setattr(tools, "_IMPLS", {})
    assert tools.implementation(PROF) is None
    pf.register()
    impl = tools.implementation(PROF)
    assert impl is pf.PROFILE and impl.args_model is pf.ProfileArgs and impl.prepare and impl.after and impl.hooks
    assert tools.declaration(PROF).level == "L1" and tools.declaration(PROF).data_derived is True
    with pytest.raises(ValueError, match="already registered"):
        pf.register()


def test_the_profiler_refuses_to_collect_through_sandbox_exec_but_its_own_collect_is_a_profile_json():
    with pytest.raises(ValidationError):
        st.Collect(name="profile", path="profile.json", kind="profile.json", media_type="application/json")
    with pytest.raises(ValidationError):
        st.Collect(name="preview", path="table_preview.json", kind="table_preview.json", media_type="application/json")


# --- the tool's table preview (M4b Revision 30 item 3) ------------------------------------------------------------------------------


async def test_a_table_preview_output_adds_one_keyword_to_the_cell_and_is_collected_under_its_name(world, tmp_path):
    rig, _, _ = prepare_world(world, tmp_path, preview=True)
    result = await go(world, rig)
    assert result.status == "succeeded" and [o.name for o in result.outputs] == ["profile", "preview"]
    (request,) = world.sd.requests
    assert request["collect"] == [{"path": "profile.json", "max_bytes": st.COLLECT_ASK_BYTES},
                                  {"path": "table_preview.json", "max_bytes": st.COLLECT_ASK_BYTES}]
    call = ast.parse(request["code"]).body[2].value
    keywords = {k.arg: ast.unparse(k.value) for k in call.keywords}
    assert list(keywords) == ["out", "preview_out", "sample_rows", "args"]
    assert keywords["out"] == "DSA_OUT / 'profile.json'" and keywords["preview_out"] == "DSA_OUT / 'table_preview.json'"
    body = profiler_body(rig)
    assert body["data"]["preview"] == world.sd.files["table_preview.json"].decode()
    pf.TablePreviewDoc.model_validate_json(body["data"]["preview"])


def test_cell_source_with_a_preview_differs_only_by_the_keyword():
    plain, with_preview = pf.cell_source("events", {"a": 1}, 5), pf.cell_source("events", {"a": 1}, 5, preview=True)
    assert with_preview == plain.replace('out=DSA_OUT / "profile.json", ',
                                         'out=DSA_OUT / "profile.json", preview_out=DSA_OUT / "table_preview.json", ')


def _shift_rows(doc: dict) -> None:
    doc["n_rows"] += 1
    for row in doc["tail"]:
        row["n"] += 1


@pytest.mark.parametrize(("edit", "edit_preview", "message"), [
    (None, lambda d: d.update({"sha256": "f" * 64}), "preview_invalid: sha256"),
    (None, _shift_rows, "preview_invalid: n_rows"),
    (None, lambda d: d.update({"columns": ["user", "arm", "other"]}), "preview_invalid: columns"),
    (lambda p: p["columns"][0].update({"pii": ["EMAIL_ADDRESS"]}), None, "preview_invalid: masked"),
    (None, lambda d: d["head"][0].update({"n": 2}), "preview_invalid: "),
    (None, lambda d: d.update({"extra": 1}), "preview_invalid: extra: extra_forbidden"),
], ids=["sha256", "n_rows", "columns", "masked", "bounds", "model"])
async def test_a_preview_that_disagrees_with_the_profile_ends_preview_invalid(world, tmp_path, edit, edit_preview, message):
    rig, _, _ = prepare_world(world, tmp_path, preview=True, edit=edit, edit_preview=edit_preview)
    result = await go(world, rig)
    assert result.status == "failed" and result.error.failure == "error" and result.error.message.startswith(message)


async def test_a_preview_that_was_not_collected_ends_preview_invalid(world, tmp_path):
    rig, _, _ = prepare_world(world, tmp_path, preview=True)
    del world.sd.files["table_preview.json"]
    result = await go(world, rig)
    assert result.error.failure == "error" and result.error.message == "preview_invalid: table_preview.json was not collected"


@pytest.mark.pg
async def test_the_setting_is_read_from_core_settings(pg_conn):
    assert await pf._pg_sample_rows(pg_conn) == 200


# --- a phone-like integer column (UX-9; M7 section 32.15's audit item): flagged by name and by value shape ---------------------


@pytest.mark.parametrize("name", ["phone", "Phone Number", "mobile_no", "msisdn", "tel", "cell", "contact_phone", "fax"])
def test_an_integer_column_named_like_a_phone_with_phone_shaped_values_is_flagged_without_a_numeric_summary(tmp_path, name):
    rows = "".join(f"{k},{37491000000 + k * 7919}\n" for k in range(1, 41))
    p = run_profile(tmp_path, write(tmp_path, f"id,{name}\n" + rows))
    column = next(c for c in p["columns"] if c["name"] == name)
    assert (column["dtype"], column["pii"], column["numeric"]) == ("int", ["PHONE_NUMBER"], None)
    assert column["n_unique"] == 40 and next(c for c in p["columns"] if c["name"] == "id")["pii"] == []


def test_a_phone_column_with_gaps_reads_as_float_and_is_flagged_too(tmp_path):
    rows = "".join(f"{k},{'' if k % 5 == 0 else 15550100000 + k}\n" for k in range(1, 31))
    column = next(c for c in run_profile(tmp_path, write(tmp_path, "id,phone\n" + rows))["columns"] if c["name"] == "phone")
    assert (column["dtype"], column["pii"], column["numeric"]) == ("float", ["PHONE_NUMBER"], None)


@pytest.mark.parametrize(("header", "values"), [
    ("phone_calls", [3, 0, 12, 7]),                                       # a phone name, counts: not phone-shaped
    ("created", [1732492800 + k for k in range(4)]),                       # epoch seconds: phone-shaped, no phone name
    ("phone", [15550100000, 15550100001, 42, 15550100003]),               # 1 of 4 short: below PHONE_SHARE
    ("phone", [1.5e10, 1.5e10 + 0.5, 1.5e10, 1.5e10]),                    # a fraction is no phone number
    ("telemetry", [15550100000 + k for k in range(4)]),                   # "tel" inside a word is not the name
])
def test_a_name_or_a_shape_alone_flags_nothing(tmp_path, header, values):
    rows = "".join(f"{k},{v}\n" for k, v in enumerate(values))
    column = next(c for c in run_profile(tmp_path, write(tmp_path, f"id,{header}\n" + rows))["columns"] if c["name"] == header)
    assert column["pii"] == [] and column["numeric"] is not None


def test_a_file_with_no_phone_column_keeps_every_summary(tmp_path):
    # the rule touches only a column it flags: every other column keeps its summary and an empty pii
    text = "id,amount,phone_calls\n" + "".join(f"{k},{k * 3},{k % 4}\n" for k in range(1, 30))
    first = run_profile(tmp_path, write(tmp_path, text))
    assert all(c["pii"] == [] and c["numeric"] is not None for c in first["columns"])


@pytest.mark.parametrize("sentinel", [0, -1, 999])
def test_a_phone_column_with_one_sentinel_value_is_still_flagged(tmp_path, sentinel):
    # exports often hold a 0, -1 or 999 for "no number": 39 phones and one sentinel (97.5% phone-shaped) is still a phone
    # column, so neither its name nor a quantile (q50 of an odd count is one exact phone number) reaches redacted
    values = [37491000000 + k * 7919 for k in range(39)] + [sentinel]
    rows = "".join(f"{k},{v}\n" for k, v in enumerate(values))
    column = next(c for c in run_profile(tmp_path, write(tmp_path, "id,phone\n" + rows))["columns"] if c["name"] == "phone")
    assert (column["dtype"], column["pii"], column["numeric"]) == ("int", ["PHONE_NUMBER"], None)


def test_the_profiler_version_names_the_phone_flag_and_the_date_rule():
    # each rule changes what a profile says: 1.2.0 (the phone flag) tells its profiles from 1.1.0's, 1.3.0 (F5's date rule)
    # from 1.2.0's, in the pin's `profiler_version`
    assert kprofile.__version__ == "1.3.0" and kprofile.PROFILER == "dsa_kernel.profile 1.3.0"


@pytest.mark.parametrize("sentinel", ["unknown", "-", "none", "no number"])
def test_a_phone_column_with_one_text_sentinel_reads_as_text_and_is_still_flagged(tmp_path, sentinel):
    # wave 25b review: one textual sentinel makes the column text, which the string scan may not read as phones (bare
    # national digits); the name and shape rule also covers a text column, its share over the whole non-null values
    values = [str(37491000000 + k * 7919) for k in range(39)] + [sentinel]
    rows = "".join(f"{k},{v}\n" for k, v in enumerate(values))
    column = next(c for c in run_profile(tmp_path, write(tmp_path, "id,phone\n" + rows))["columns"] if c["name"] == "phone")
    assert (column["dtype"], column["pii"]) == ("string", ["PHONE_NUMBER"])


def test_a_text_phone_column_in_a_written_format_is_flagged(tmp_path):
    values = [f"(091) {100000 + k * 37}" for k in range(20)] + [f"091-{200000 + k}" for k in range(20)]
    rows = "".join(f"{k},{v}\n" for k, v in enumerate(values))
    column = next(c for c in run_profile(tmp_path, write(tmp_path, "id,mobile\n" + rows))["columns"] if c["name"] == "mobile")
    assert column["pii"] == ["PHONE_NUMBER"]


@pytest.mark.parametrize(("header", "values"), [
    ("phone_model", ["iPhone 15", "Pixel 8", "Galaxy S21", "iPhone 15"]),     # a phone name, no phone-shaped text
    ("order_ref", [str(37491000000 + k) for k in range(10)] + ["unknown"]),  # phone-shaped text, no phone name
    ("phone", ["37491000000", "short", "37491000001", "x"]),                  # half phone-shaped: below PHONE_SHARE
])
def test_a_text_column_needs_the_name_and_the_shape_too(tmp_path, header, values):
    rows = "".join(f"{k},{v}\n" for k, v in enumerate(values))
    column = next(c for c in run_profile(tmp_path, write(tmp_path, f"id,{header}\n" + rows))["columns"] if c["name"] == header)
    assert column["dtype"] == "string" and column["pii"] == []


# --- F5 (the owner's session of 2026-11-26): a sales date and an amount are not personal data ---------------------------------


class SpacyDates(fake_pii.FakePII):
    """fake_pii's patterns plus spaCy's DATE reading, mapped by presidio to DATE_TIME: an ISO date and a bare 4-digit number
    (a year to spaCy: the amounts 1000 to 1200 of the session's 06-sales-pii.csv)."""

    def analyze(self, text):
        found = [fake_pii.Span("DATE_TIME", m.start(), m.end()) for m in re.finditer(r"\b\d{4}-\d{2}-\d{2}\b|^\d{4}$", text)]
        return super().analyze(text) + found


def _sales_pii(monkeypatch, tmp_path, extra: str = "", values: tuple[str, ...] = ()):
    import dsa_kernel.pii as kpii
    engine = SpacyDates()
    monkeypatch.setattr(kpii, "_engine", lambda: engine)
    header = "order_date,amount,customer_name,customer_email,customer_phone,city" + (f",{extra}" if extra else "")
    rows = "".join(f"2025-{1 + k // 2:02d}-{5 if k % 2 == 0 else 20:02d},{450 + 50 * k},{fake_pii.PLANTED_NAME},"
                   f"{fake_pii.PLANTED_EMAIL},{fake_pii.PLANTED_PHONE},{fake_pii.PLANTED_LOCATION}"
                   + (f",{values[k % len(values)]}" if extra else "") + "\n" for k in range(16))
    return run_preview(tmp_path, header + "\n" + rows)


def test_a_sales_table_flags_its_personal_columns_and_not_its_order_date_or_amount(monkeypatch, tmp_path):
    profile, doc = _sales_pii(monkeypatch, tmp_path)
    flags = {c["name"]: c["pii"] for c in profile["columns"]}
    assert flags == {"order_date": [], "amount": [], "customer_name": ["PERSON"], "customer_email": ["EMAIL_ADDRESS"],
                     "customer_phone": ["PHONE_NUMBER"], "city": ["LOCATION"]}
    assert doc["masked"] == ["customer_name", "customer_email", "customer_phone", "city"]
    first = doc["head"][0]["cells"]
    assert first[:2] == ["2025-01-05", "450"]
    assert doc["tail"][-1]["cells"][1] == "1200"                         # a year to spaCy, still shown: the column is all numbers
    assert all(row["cells"][2:] == ["***"] * 4 for row in doc["head"] + doc["tail"])
    text = (tmp_path / "table_preview.json").read_text(encoding="utf-8")
    assert not [v for v in (fake_pii.PLANTED_NAME, fake_pii.PLANTED_EMAIL, fake_pii.PLANTED_PHONE, fake_pii.PLANTED_LOCATION)
                if v in text]


def test_a_sales_table_under_redacted_names_its_order_date_and_still_aliases_its_personal_columns(monkeypatch, tmp_path):
    # the date rule holds under every policy (F5): redacted names an all-ISO-date column unaliased, the card counts four
    from ds_agents.policy.data_policy import DataPolicyFilter
    from ds_agents.render.data_card import data_card
    profile, _ = _sales_pii(monkeypatch, tmp_path)
    raw = (tmp_path / "profile.json").read_text(encoding="utf-8")
    red = DataPolicyFilter().filter_text(raw, data_policy="redacted", source="profiler.profile")
    names = [c["name"] for c in json.loads(red)["columns"]]
    assert names[:2] == ["order_date", "amount"] and all(re.fullmatch(r"col_[0-9a-f]{8}", n) for n in names[2:])
    assert not [v for v in ("customer_name", "customer_email", "customer_phone", "city", fake_pii.PLANTED_NAME,
                            fake_pii.PLANTED_EMAIL, fake_pii.PLANTED_PHONE, fake_pii.PLANTED_LOCATION) if v in red]
    assert data_card(profile).counts["personal_data"] == 4


@pytest.mark.parametrize("name", ["date_of_birth", "birthdate", "DOB", "born_on", "patient_bday", "yob", "YOB"])
def test_a_birth_date_column_of_plain_dates_is_still_flagged_by_its_name(monkeypatch, tmp_path, name):
    profile, doc = _sales_pii(monkeypatch, tmp_path, name, ("1980-05-01", "1975-11-23"))
    assert next(c for c in profile["columns"] if c["name"] == name)["pii"] == ["DATE_TIME"] and name in doc["masked"]
    assert "1980-05-01" not in (tmp_path / "table_preview.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("values", [("born 1980-05-01 in town", "n/a"), ("1980-05-01", "unknown")])
def test_a_date_in_free_text_or_beside_a_text_value_is_still_flagged(monkeypatch, tmp_path, values):
    profile, doc = _sales_pii(monkeypatch, tmp_path, "notes", values)
    assert next(c for c in profile["columns"] if c["name"] == "notes")["pii"] == ["DATE_TIME"] and "notes" in doc["masked"]


def test_a_year_of_birth_number_column_is_still_masked_in_the_preview(monkeypatch, tmp_path):
    # the profile never flags an int column; the preview's emitted scan reads 1983 as a year, and the name `yob` keeps that hit
    profile, doc = _sales_pii(monkeypatch, tmp_path, "yob", ("1983", "1991"))
    assert next(c for c in profile["columns"] if c["name"] == "yob")["dtype"] == "int" and "yob" in doc["masked"]
    assert all(row["cells"][-1] == "***" for row in doc["head"] + doc["tail"])
