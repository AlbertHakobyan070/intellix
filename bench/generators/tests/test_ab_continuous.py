"""Oracle tests for the ab_continuous generator (EVALUATION section 3; M5b section 7): coverage over 200 seeds, never one."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pandas as pd
import pytest
from scipy import stats

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("ab_continuous_t", ROOT / "bench" / "generators" / "ab_continuous.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
gen = _mod.generate
SEEDS = range(200)


def _arms(frame: pd.DataFrame):
    return frame[frame.arm == "A"].y.to_numpy(), frame[frame.arm == "B"].y.to_numpy()


def test_the_welch_interval_covers_the_truth_in_the_binomial_band() -> None:
    lo, hi = stats.binom.interval(0.99, 200, 0.95)
    covered = 0
    for seed in SEEDS:
        data, truth, _ = gen(seed=seed, n_per_arm=100, shift=0.4, sd_control=1.0, sd_treatment=2.0)
        a, b = _arms(data["events"])
        ci = stats.ttest_ind(b, a, equal_var=False).confidence_interval()
        covered += ci.low <= truth["mean_difference"] <= ci.high
    assert lo <= covered <= hi, covered
    assert truth["se"] == pytest.approx(((1 + 4) / 100) ** 0.5) and truth["mean_difference"] == 0.4


def test_the_paired_t_interval_covers_the_truth_when_paired() -> None:
    lo, hi = stats.binom.interval(0.99, 200, 0.95)
    covered = 0
    for seed in SEEDS:
        data, truth, _ = gen(seed=seed, n_per_arm=60, shift=0.3, paired=True, rho=0.6)
        f = data["events"]
        assert f.groupby("unit_id").arm.nunique().eq(2).all()
        wide = f.pivot(index="unit_id", columns="arm", values="y")
        ci = stats.ttest_rel(wide["B"], wide["A"]).confidence_interval()
        covered += ci.low <= truth["mean_difference"] <= ci.high
    assert lo <= covered <= hi, covered
    assert truth["se"] == pytest.approx((2 * (1 - 0.6) / 60) ** 0.5)


def test_hedges_g_truth_pure_seeded_and_layout() -> None:
    a = gen(seed=4, n_per_arm=50, shift=0.5, sd_control=1.0, sd_treatment=3.0)
    b = gen(seed=4, n_per_arm=50, shift=0.5, sd_control=1.0, sd_treatment=3.0)
    pd.testing.assert_frame_equal(a[0]["events"], b[0]["events"])
    assert list(a[0]["events"].columns) == ["unit_id", "arm", "y"] and len(a[0]["events"]) == 100
    assert a[1]["hedges_g"] == pytest.approx(0.5 / (5.0 ** 0.5)) and a[2]["generator"] == "ab_continuous"
    assert a[0]["events"].unit_id.is_unique
    assert not gen(seed=5, n_per_arm=50)[0]["events"].equals(gen(seed=4, n_per_arm=50)[0]["events"])


@pytest.mark.parametrize("bad", [
    {"n_per_arm": 1}, {"n_per_arm": 2.5}, {"sd_control": 0}, {"sd_treatment": -1}, {"rho": 1.0}, {"paired": "yes"},
    {"shift": float("nan")},
])
def test_bad_parameters_are_named(bad: dict) -> None:
    with pytest.raises(ValueError, match=next(iter(bad))):
        gen(seed=1, **bad)
