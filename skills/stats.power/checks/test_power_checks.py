"""Tests for stats.power: the minimum detectable effect at the achieved n, and the power_reported check."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parent))

from power import mde_paired_t, mde_rate_ratio, mde_two_proportions, mde_two_sample_t, power_reported  # noqa: E402


def _power_two_sample(d: float, n1: int, n2: int, alpha: float) -> float:
    df = n1 + n2 - 2
    ncp = d * math.sqrt(n1 * n2 / (n1 + n2))
    crit = stats.t.ppf(1 - alpha / 2, df)
    return float(stats.nct.sf(crit, df, ncp) + stats.nct.cdf(-crit, df, ncp))


def test_two_sample_mde_has_the_target_power():
    r = mde_two_sample_t(40, 15, alpha=0.05, power=0.8)
    assert _power_two_sample(r["value"], 40, 15, 0.05) == pytest.approx(0.8, abs=1e-6)
    assert r["scale"] == "sd_units" and r["n"] == {"n1": 40, "n2": 15}


def test_two_sample_mde_against_the_textbook_value():
    # n = 64 per arm, alpha 0.05, power 0.8 detects d = 0.5 (Cohen 1988); the z approximation gives 0.4957, the t exact a bit more
    assert mde_two_sample_t(64, 64)["value"] == pytest.approx(0.5, abs=0.01)


def test_paired_mde():
    r = mde_paired_t(12)  # one-sample t on 12 differences, 11 df
    crit = stats.t.ppf(0.975, 11)
    ncp = r["value"] * math.sqrt(12)
    p = stats.nct.sf(crit, 11, ncp) + stats.nct.cdf(-crit, 11, ncp)
    assert p == pytest.approx(0.8, abs=1e-6)


def test_two_proportions_mde():
    r = mde_two_proportions(2000, 2000, p0=0.04)
    assert r["scale"] == "risk_difference" and 0.015 < r["value"] < 0.02  # about 1.7 pp for 2,000 per arm at 4 %


def test_rate_ratio_mde():
    r = mde_rate_ratio(400, 400)  # total counts per arm
    assert r["scale"] == "rate_ratio" and 1.2 < r["value"] < 1.35


def test_rank_tests_are_flagged_as_approximate():
    assert "approximation" in mde_two_sample_t(30, 30, rank_based=True)
    assert "approximation" not in mde_two_sample_t(30, 30)


def test_bad_inputs_raise():
    for bad in ({"n1": 1, "n2": 5}, {"n1": 5, "n2": 5, "alpha": 1.2}, {"n1": 5, "n2": 5, "power": 0.04}):
        with pytest.raises(ValueError):
            mde_two_sample_t(**bad)


def test_power_reported():
    ok = {"mde": {"value": 0.5, "scale": "sd_units", "alpha": 0.05, "power": 0.8, "n": {"n1": 5, "n2": 5}}}
    assert power_reported(ok, 0.05)["status"] == "pass"
    assert power_reported({}, 0.05)["status"] == "fail"
    assert power_reported({**ok, "observed_power": 0.6}, 0.05)["status"] == "fail"  # the Hoenig & Heisey fallacy
    assert power_reported({"method_used": "none"}, 0.05)["status"] == "pass"
