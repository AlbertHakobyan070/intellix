"""Oracle tests for the ab_conversion generator (EVALUATION section 3; M5b section 7): coverage over 200 seeds, never one."""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy import stats

ROOT = Path(__file__).resolve().parents[3]


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gen = _load(ROOT / "bench" / "generators" / "ab_conversion.py", "ab_conversion_t").generate
srm = _load(ROOT / "skills" / "stats.test_selection" / "checks" / "srm.py", "srm_t").srm_check
SEEDS = range(200)


def _counts(frame: pd.DataFrame) -> dict[str, int]:
    return {str(k): int(v) for k, v in frame.groupby("arm")["user_id"].count().items()}


def test_the_wald_interval_for_the_risk_difference_covers_the_truth_in_the_binomial_band() -> None:
    lo, hi = stats.binom.interval(0.99, 200, 0.95)
    covered, estimates, se = 0, [], None
    for seed in SEEDS:
        data, truth, _ = gen(seed=seed, n_per_arm=5000, p_control=0.10, p_treatment=0.12)
        f = data["events"]
        a, b = f[f.arm == "A"].converted, f[f.arm == "B"].converted
        rd = b.mean() - a.mean()
        half = 1.959964 * math.sqrt(a.mean() * (1 - a.mean()) / len(a) + b.mean() * (1 - b.mean()) / len(b))
        covered += rd - half <= truth["risk_difference"] <= rd + half
        estimates.append(rd)
        se = truth["se"]
    assert lo <= covered <= hi, covered
    assert abs(float(np.std(estimates, ddof=1)) / se - 1) < 0.15
    assert truth["risk_difference"] == pytest.approx(0.02) and truth["relative_risk"] == pytest.approx(1.2)


def test_srm_drop_makes_the_srm_check_fail_on_every_seed_and_zero_passes() -> None:
    for seed in range(40):
        data, truth, _ = gen(seed=seed, n_per_arm=24000, srm_drop=0.08, from_day=3)
        assert srm(_counts(data["events"]))["status"] == "fail" and truth["srm"] is True
        data, truth, _ = gen(seed=seed, n_per_arm=24000, srm_drop=0.0)
        assert srm(_counts(data["events"]))["status"] == "pass" and truth["srm"] is False
    assert set(_counts(gen(seed=1, srm_drop=0.0)[0]["events"]).values()) == {24000}


def test_stop_day_filters_rows_and_the_truth_reports_the_days() -> None:
    data, truth, _ = gen(seed=3, n_per_arm=2000, stop_day=4)
    assert data["events"]["day"].max() == 4 and truth["observed_days"] == 4 and truth["planned_days"] == 14
    full, truth_full, _ = gen(seed=3, n_per_arm=2000)
    assert full["events"]["day"].max() == 14 and truth_full["observed_days"] == 14


def test_sessions_per_user_repeats_the_user_and_leaves_earlier_streams_alone() -> None:
    one = gen(seed=5, n_per_arm=500)[0]["events"]
    three = gen(seed=5, n_per_arm=500, sessions_per_user=3)[0]["events"]
    assert len(three) == 3 * len(one) and three["user_id"].value_counts().eq(3).all()
    assert set(one["user_id"]) == set(three["user_id"])
    first = three.groupby("user_id").first().loc[one["user_id"]]
    assert (first["arm"].to_numpy() == one["arm"].to_numpy()).all() and (first["day"].to_numpy() == one["day"].to_numpy()).all()


def test_secondary_metrics_carry_no_effect() -> None:
    data, _, _ = gen(seed=11, n_per_arm=24000, n_secondary=12, p_secondary=0.2)
    f = data["events"]
    assert [c for c in f.columns if c.startswith("m")] == [f"m{i:02d}" for i in range(1, 13)]
    se = math.sqrt(2 * 0.2 * 0.8 / 24000)
    for c in (c for c in f.columns if c.startswith("m")):
        gap = f[f.arm == "B"][c].mean() - f[f.arm == "A"][c].mean()
        assert abs(gap) < 4 * se, c


def test_pure_seeded_and_column_order() -> None:
    a = gen(seed=9, n_per_arm=300, n_secondary=2)
    b = gen(seed=9, n_per_arm=300, n_secondary=2)
    pd.testing.assert_frame_equal(a[0]["events"], b[0]["events"])
    assert a[1] == b[1] and a[2] == b[2] and a[2]["generator"] == "ab_conversion"
    assert list(a[0]["events"].columns) == ["user_id", "arm", "day", "converted", "m01", "m02"]
    assert not gen(seed=10, n_per_arm=300)[0]["events"].equals(gen(seed=9, n_per_arm=300)[0]["events"])
    assert a[1]["unit"] == "user" and a[1]["se"] > 0


@pytest.mark.parametrize("bad", [
    {"n_per_arm": 1}, {"n_per_arm": True}, {"p_control": 0.0}, {"p_treatment": 1.0}, {"days": 0}, {"srm_drop": 1.0},
    {"from_day": 0}, {"from_day": 15}, {"stop_day": 0}, {"sessions_per_user": 0}, {"n_secondary": -1}, {"p_secondary": 1.5},
    {"arms": ("A", "A")}, {"arms": ("A",)},
])
def test_bad_parameters_are_named(bad: dict) -> None:
    with pytest.raises(ValueError, match=next(iter(bad))):
        gen(seed=1, **bad)
