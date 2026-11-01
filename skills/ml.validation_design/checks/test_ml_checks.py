"""Tests for the ml.validation_design leakage checks."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from no_temporal_leakage import check_features_not_after_label, check_no_temporal_leakage, check_split_disjoint  # noqa: E402


def test_clean_time_split_passes():
    train = pd.date_range("2025-01-01", "2025-06-30", freq="D")
    test = pd.date_range("2025-07-08", "2025-09-30", freq="D")
    r = check_no_temporal_leakage(train, test, embargo="7D")
    assert r["status"] == "pass" and r["check_id"] == "leak.temporal_split"
    assert r["details"]["gap"] == "8 days 00:00:00"


def test_overlap_fails():
    train = pd.date_range("2025-01-01", "2025-07-31", freq="D")
    test = pd.date_range("2025-07-01", "2025-09-30", freq="D")
    r = check_no_temporal_leakage(train, test)
    assert r["status"] == "fail"
    assert r["details"]["n_train_at_or_after_test_start"] == 31
    assert "temporal leakage" in r["message"]


def test_shared_boundary_warns_and_embargo_fails():
    train = np.arange(0, 100, dtype=float)
    assert check_no_temporal_leakage(train, np.arange(99, 150, dtype=float))["status"] == "warn"
    assert check_no_temporal_leakage(train, np.arange(103, 150, dtype=float), embargo=7)["status"] == "fail"
    assert check_no_temporal_leakage(train, np.arange(107, 150, dtype=float), embargo=7)["status"] == "pass"


def test_datetime_inputs_of_several_kinds():
    train = np.array(["2025-01-01", "2025-01-02"], dtype="datetime64[D]")
    test = ["2025-01-05T00:00:00", "2025-01-06T00:00:00"]
    r = check_no_temporal_leakage(train, test, embargo=pd.Timedelta(days=2))
    assert r["status"] == "pass"
    assert r["details"]["max_train"].startswith("2025-01-02")


def test_temporal_errors():
    assert check_no_temporal_leakage([], [1.0])["status"] == "error"
    assert check_no_temporal_leakage([1.0, np.nan], [3.0])["status"] == "error"
    assert check_no_temporal_leakage([1.0], pd.date_range("2025-01-01", periods=2))["status"] == "error"


def test_split_disjoint():
    assert check_split_disjoint([1, 2, 3], [4, 5])["status"] == "pass"
    r = check_split_disjoint(["u1", "u2", "u3"], ["u3", "u4", "u3"], key_name="customer_id")
    assert r["status"] == "fail" and r["details"]["n_overlap"] == 1
    assert r["details"]["share_of_test_overlapping"] == pytest.approx(2 / 3)
    rows_a = np.array([[1, 0.5], [2, 0.7]])
    rows_b = np.array([[2, 0.7], [3, 0.1]])
    assert check_split_disjoint(rows_a, rows_b, key_name="row")["status"] == "fail"
    assert check_split_disjoint([], [1])["status"] == "error"


def test_features_not_after_label():
    labels = pd.date_range("2025-03-01", periods=5, freq="D")
    assert check_features_not_after_label(labels - pd.Timedelta(days=1), labels)["status"] == "pass"
    feats = labels.to_series().copy()
    feats.iloc[2] = feats.iloc[2] + pd.Timedelta(hours=30)
    r = check_features_not_after_label(feats.values, labels)
    assert r["status"] == "fail" and r["details"]["n_violations"] == 1
    assert check_features_not_after_label(feats.values, labels, tolerance="2D")["status"] == "pass"
    assert check_features_not_after_label([1.0, 2.0], [1.0])["status"] == "error"
