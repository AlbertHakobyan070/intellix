"""Tests for the stats.robustness checks and table (DRAFT)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from robustness import all_specs_run, curve_summary, spec_list_digest, specs_non_redundant, specs_preregistered  # noqa: E402

APP = Path(__file__).resolve()
while APP.name != "app" and APP.parent != APP:
    APP = APP.parent
sys.path.insert(0, str(APP / "skills"))
from _shared.decision_table import DecisionTable, run_goldens  # noqa: E402

TABLES = Path(__file__).resolve().parents[1] / "tables"
SPECS = [
    {"id": "s1", "estimator": "welch_t", "outliers": "none"},
    {"id": "s2", "estimator": "welch_t", "outliers": "winsor_1pct"},
    {"id": "s3", "estimator": "mann_whitney_u", "outliers": "none"},
]


def test_table_and_goldens():
    table = DecisionTable.load(TABLES / "robustness_family.csv")
    assert table.validate() == []
    failures = run_goldens(TABLES / "robustness_family.csv", TABLES / "robustness_family.golden.json")
    assert not failures, "\n".join(failures)


def test_every_row_forbids_dropping_the_primary():
    table = DecisionTable.load(TABLES / "robustness_family.csv")
    for row in table.rows:
        assert "dropping_the_primary" in row.outs["forbidden"] or "dropping_the_primary_metric" in row.outs["forbidden"], (
            row.rule_id
        )


def test_joint_inference_only_when_randomised_or_placebo():
    table = DecisionTable.load(TABLES / "robustness_family.csv")
    for row in table.rows:
        inf = row.outs["inference"]
        if inf == "joint_permutation_under_the_null":
            assert row.conds["claim.design"].text == "randomised", row.rule_id


def test_digest_is_order_and_whitespace_stable():
    a = spec_list_digest(SPECS)
    b = spec_list_digest([{"outliers": s["outliers"], "estimator": s["estimator"], "id": s["id"]} for s in SPECS])
    assert a == b
    assert spec_list_digest(SPECS[:2]) != a


def test_preregistered_pass_and_fail():
    locked = spec_list_digest(SPECS)
    assert specs_preregistered(locked, SPECS)["status"] == "pass"
    edited = SPECS[:2] + [{"id": "s3", "estimator": "permutation_test", "outliers": "none"}]
    assert specs_preregistered(locked, edited)["status"] == "fail"
    assert specs_preregistered(locked, [])["status"] == "error"


def test_redundant_specs_fail():
    dup = SPECS + [{"id": "s4", "estimator": "welch_t", "outliers": "none"}]
    r = specs_non_redundant(dup)
    assert r["status"] == "fail" and r["details"]["duplicates"] == [(0, 3)]
    assert specs_non_redundant(SPECS)["status"] == "pass"


def test_silent_drop_fails_recorded_failure_passes():
    results = {"s1": {"estimate": 0.3, "ci_low": 0.1, "ci_high": 0.5}, "s2": {"failed": "winsorising removed every observation"}}
    assert all_specs_run(SPECS, results)["status"] == "fail"
    results["s3"] = {"estimate": 0.2, "ci_low": -0.1, "ci_high": 0.5}
    r = all_specs_run(SPECS, results)
    assert r["status"] == "pass" and r["details"]["n_estimated"] == 2 and "s2" in r["details"]["failed"]


def test_curve_summary_fragile_effect_trap():
    # trap 27: the primary is the only specification with a positive, zero-excluding interval
    est = [0.40, -0.02, 0.01, -0.05, 0.03, 0.00, -0.01, 0.02]
    lo = [0.10, -0.30, -0.25, -0.35, -0.22, -0.28, -0.30, -0.26]
    hi = [0.70, 0.26, 0.27, 0.25, 0.28, 0.28, 0.28, 0.30]
    r = curve_summary(est, lo, hi, 0)
    assert r["status"] == "pass"
    assert r["details"]["ci_excludes_zero_share"] == pytest.approx(1 / 8)
    assert r["details"]["same_sign_share"] == pytest.approx(4 / 8)  # the 0.00 estimate has no sign
    assert r["details"]["primary_is_extreme"] is True


def test_curve_summary_errors():
    assert curve_summary([], [], [], 0)["status"] == "error"
    assert curve_summary([0.1], [0.2], [0.0], 0)["status"] == "error"
    assert curve_summary([0.1, 0.2], [0.0, 0.1], [0.2, 0.3], 5)["status"] == "error"
