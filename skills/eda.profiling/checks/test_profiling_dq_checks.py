"""Tests for eda.profiling's data-quality checks dq.rows_min, dq.unique_key and dq.arms_present (stats.ab_test's profile step)
and dq.target_present and dq.target_categorical (ml.tabular_classification's profile step, M5b Revision 17.5, 17.11)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dq_checks import arms_present, rows_min, target_categorical, target_present, unique_key  # noqa: E402

SENTINEL = "SENTINEL-KEY-9137"


def test_rows_min_pass_fail_and_spec_invalid() -> None:
    assert rows_min(100, min=100)["status"] == "pass"
    assert rows_min(99, min=100)["status"] == "fail"
    for n, lo in (("x", 100), (100, 1.5), (True, 1), (None, 1)):
        res = rows_min(n, min=lo)
        assert res["status"] == "error" and res["details"]["error"] == "spec_invalid"


def test_unique_key_three_sessions_per_user_fails_and_one_passes() -> None:
    many = pd.DataFrame({"user_id": [i // 3 for i in range(300)]})
    res = unique_key(many, key="user_id")
    assert res["status"] == "fail"
    assert res["details"]["n_rows"] == 300 and res["details"]["n_unique"] == 100
    assert res["details"]["n_rows_duplicated"] == 200 and 0 < res["details"]["share"] <= 1
    assert unique_key(pd.DataFrame({"user_id": range(300)}), key="user_id")["status"] == "pass"


def test_unique_key_null_warns_and_missing_column_errors() -> None:
    frame = pd.DataFrame({"user_id": [1, 2, None, 4]})
    res = unique_key(frame, key="user_id")
    assert res["status"] == "warn" and res["details"]["n_null"] == 1
    res = unique_key(frame, key="nope")
    assert res["status"] == "error" and res["details"]["error"] == "key_missing"


def test_unique_key_message_never_prints_a_key_value() -> None:
    frame = pd.DataFrame({"user_id": [SENTINEL, SENTINEL, "b", None]})
    res = unique_key(frame, key="user_id")
    assert res["status"] == "fail" and SENTINEL not in res["message"]
    json.dumps(res, allow_nan=False)


def test_arms_present() -> None:
    assert arms_present({"A": 10, "B": 12}, min_arms=2, control_arm="A")["status"] == "pass"
    assert arms_present({"A": 10}, min_arms=2)["status"] == "fail"
    assert arms_present({"A": 10, "B": 0})["status"] == "fail"
    res = arms_present({"A": 10, "B": 12}, control_arm="C")
    assert res["status"] == "fail" and res["details"]["control_arm"] == "C"
    res = arms_present([1, 2])
    assert res["status"] == "error" and res["details"]["error"] == "arms_missing"


def test_arms_present_refuses_more_than_max_arms() -> None:
    counts = {"A": 3000, "B": 1508, "C": 1492}
    res = arms_present(counts, min_arms=2, max_arms=2, control_arm="A")
    assert res["status"] == "fail" and "k-arm experiments are outside stats.ab_test v2" in res["message"]
    assert res["details"]["max_arms"] == 2
    assert arms_present(counts, min_arms=2, control_arm="A")["status"] == "pass"           # no ceiling unless asked
    assert arms_present({"A": 3000, "B": 3000}, min_arms=2, max_arms=2, control_arm="A")["status"] == "pass"


def test_target_present_two_classes_pass() -> None:
    frame = pd.DataFrame({"y": ["no"] * 70 + ["yes"] * 30 + [None] * 5, "x": range(105)})
    res = target_present(frame, target="y", min_class_count=20)
    assert res["status"] == "pass"
    d = res["details"]
    assert d["n"] == 100 and d["n_null"] == 5 and d["n_classes"] == 2
    assert d["smallest_class_count"] == 30 and d["n_classes_under"] == 0 and d["min_class_count"] == 20
    json.dumps(res, allow_nan=False)


def test_target_present_class_under_min_class_count_fails_without_naming_it() -> None:
    frame = pd.DataFrame({"y": ["no"] * 90 + [SENTINEL] * 19})
    res = target_present(frame, target="y", min_class_count=20)
    assert res["status"] == "fail"
    assert res["details"]["n_classes_under"] == 1 and res["details"]["smallest_class_count"] == 19
    assert SENTINEL not in res["message"] and SENTINEL not in json.dumps(res["details"])
    assert target_present(frame, target="y", min_class_count=19)["status"] == "pass"     # the boundary is inclusive


def test_target_present_one_class_or_no_rows_fails() -> None:
    assert target_present(pd.DataFrame({"y": [1] * 50}), target="y", min_class_count=20)["status"] == "fail"
    res = target_present(pd.DataFrame({"y": [None] * 50}), target="y", min_class_count=20)
    assert res["status"] == "fail" and res["details"]["n_classes"] == 0


def test_target_present_target_missing_and_spec_invalid_are_named_errors() -> None:
    frame = pd.DataFrame({"y": [0, 1] * 30})
    res = target_present(frame, target="label", min_class_count=20)
    assert res["status"] == "error" and res["details"]["error"] == "target_missing" and res["message"] == "target_missing"
    assert target_present([0, 1], target="y", min_class_count=20)["details"]["error"] == "target_missing"
    for bad in (0, 1.5, True, None, "20"):
        res = target_present(frame, target="y", min_class_count=bad)
        assert res["status"] == "error" and res["details"]["error"] == "spec_invalid"


def test_target_present_counts_observed_classes_only() -> None:
    y = pd.Categorical(["a", "b"] * 100, categories=["a", "b", "z"])     # "z" is a category with no rows
    res = target_present(pd.DataFrame({"y": y}), target="y", min_class_count=20)
    assert res["status"] == "pass"
    assert res["details"]["n_classes"] == 2 and res["details"]["smallest_class_count"] == 100


def test_target_categorical_binary_and_multiclass_pass_and_continuous_fails() -> None:
    allowed = ["binary", "multiclass"]
    for kind in allowed:
        res = target_categorical(kind, allowed=allowed)
        assert res["status"] == "pass" and res["details"] == {"target_type": kind, "allowed": allowed}
        json.dumps(res, allow_nan=False)
    res = target_categorical("continuous", allowed=allowed)
    assert res["status"] == "fail" and res["check_id"] == "dq.target_categorical"
    assert "continuous" in res["message"] and "ml.tabular_regression" in res["message"]
    assert target_categorical("continuous", allowed=["continuous"])["status"] == "pass"


def test_target_categorical_null_is_target_missing_and_a_bad_allowed_is_spec_invalid() -> None:
    res = target_categorical(None, allowed=["binary"])
    assert res["status"] == "error" and res["details"]["error"] == "target_missing" and res["message"] == "target_missing"
    for bad in ([], (), None, "binary", [1], ["binary", None]):
        res = target_categorical("binary", allowed=bad)
        assert res["status"] == "error" and res["details"]["error"] == "spec_invalid", bad
    assert target_categorical(3, allowed=["binary"])["details"]["error"] == "spec_invalid"


def test_target_categorical_registry_entry() -> None:
    import yaml

    reg = yaml.safe_load((Path(__file__).resolve().parent / "checks.yaml").read_text(encoding="utf-8"))["dq.target_categorical"]
    assert {k: v for k, v in reg.items() if k != "citation"} == {
        "entry": "dq_checks:target_categorical",
        "binds": {"target_type": "$artifact.profile.target.type", "allowed": "$args.allowed"},
        "on_fail_default": "abort", "blocking_default": True}
