"""Tests for eda.profiling's data-quality checks dq.rows_min, dq.unique_key and dq.arms_present (stats.ab_test's profile step)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dq_checks import arms_present, rows_min, unique_key  # noqa: E402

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
