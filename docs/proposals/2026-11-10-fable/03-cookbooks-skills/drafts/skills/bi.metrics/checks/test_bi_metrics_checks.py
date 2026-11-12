"""Tests for the bi.metrics decomposition checks (DRAFT)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from decomposition import additive_contributions, change_vs_noise, decomposition_sums_to_total, mix_rate_decomposition  # noqa: E402

APP = Path(__file__).resolve()
while APP.name != "app" and APP.parent != APP:
    APP = APP.parent
sys.path.insert(0, str(APP / "skills"))
from _shared.decision_table import DecisionTable, run_goldens  # noqa: E402

TABLES = Path(__file__).resolve().parents[1] / "tables"


def test_table_and_goldens():
    table = DecisionTable.load(TABLES / "change_decomposition.csv")
    assert table.validate() == []
    failures = run_goldens(TABLES / "change_decomposition.csv", TABLES / "change_decomposition.golden.json")
    assert not failures, "\n".join(failures)


def test_additive_contributions_sum_exactly():
    base = {"web": 1000.0, "app": 500.0, "store": 250.0}
    cur = {"web": 900.0, "app": 650.0, "store": 250.0}
    d = additive_contributions(base, cur)
    assert d["total_change"] == pytest.approx(50.0)
    assert decomposition_sums_to_total(d["total_change"], d["contribution"])["status"] == "pass"
    assert d["contribution"] == pytest.approx([150.0, 0.0, -100.0])  # sorted keys: app, store, web


def test_mix_rate_is_exact_under_both_conventions():
    rng = np.random.default_rng(3)
    keys = [f"s{i}" for i in range(6)]
    bd = {k: float(v) for k, v in zip(keys, rng.integers(100, 1000, 6), strict=True)}
    cd = {k: float(v) for k, v in zip(keys, rng.integers(100, 1000, 6), strict=True)}
    bn = {k: bd[k] * rng.uniform(0.01, 0.2) for k in keys}
    cn = {k: cd[k] * rng.uniform(0.01, 0.2) for k in keys}
    for conv in ("current_weights", "symmetric"):
        d = mix_rate_decomposition(bn, bd, cn, cd, convention=conv)
        parts = d["rate_effect"] + d["mix_effect"]
        assert decomposition_sums_to_total(d["total_change"], parts)["status"] == "pass", conv
        assert d["rate_effect_total"] + d["mix_effect_total"] == pytest.approx(d["total_change"])


def test_pure_mix_shift_trap_has_zero_rate_effect():
    # trap 26: every slice's rate unchanged; the ratio fell because the mix moved towards the low-rate slice
    bn, bd = {"premium": 200.0, "free": 50.0}, {"premium": 1000.0, "free": 1000.0}
    cn, cd = {"premium": 100.0, "free": 150.0}, {"premium": 500.0, "free": 3000.0}
    d = mix_rate_decomposition(bn, bd, cn, cd)
    assert d["rate_effect_total"] == pytest.approx(0.0, abs=1e-12)
    assert d["mix_effect_total"] == pytest.approx(d["total_change"])
    assert d["total_change"] < 0


def test_sum_check_fails_on_a_missing_slice():
    r = decomposition_sums_to_total(50.0, [150.0, -100.0, 10.0])
    assert r["status"] == "fail" and r["details"]["gap"] == pytest.approx(10.0)


def test_sum_check_errors():
    assert decomposition_sums_to_total(1.0, [])["status"] == "error"
    assert decomposition_sums_to_total(float("nan"), [1.0])["status"] == "error"


def test_change_vs_noise_needs_history():
    r = change_vs_noise([10.0, 11.0, 10.5], 5.0)
    assert r["status"] == "warn" and r["details"]["robust_z"] is None


def test_change_vs_noise_flags_a_large_change():
    rng = np.random.default_rng(5)
    history = 100 + np.cumsum(rng.normal(0, 1.0, 30))
    r = change_vs_noise(history, 12.0)
    assert r["status"] == "pass" and r["details"]["beyond_3"] is True
    r2 = change_vs_noise(history, 0.5)
    assert abs(r2["details"]["robust_z"]) < 3


def test_change_vs_noise_zero_spread_warns():
    assert change_vs_noise([1.0] * 12, 0.3)["status"] == "warn"
