"""Tests for stat.effect_orientation (M5b Revision 13 C7): the estimate is treatment minus control_arm, from the rows."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from orientation import effect_orientation  # noqa: E402

RNG = np.random.default_rng(3)
N = 50
# the control "old" sorts after the treatment "new": a "second arm minus first" estimate would be control minus treatment
BIN = pd.DataFrame({"arm": ["old"] * N + ["new"] * N,
                    "converted": np.r_[RNG.random(N) < 0.2, RNG.random(N) < 0.4].astype(int)})
CONT = pd.DataFrame({"arm": ["old"] * N + ["new"] * N, "y": np.r_[RNG.normal(0, 1, N), RNG.normal(0.5, 1, N)]})


def orient(rows, result, metric="converted", control_arm="old"):
    return effect_orientation(rows, result, arm_column="arm", metric=metric, control_arm=control_arm)


def diff(rows, metric):
    return float(rows[metric][rows.arm == "new"].mean() - rows[metric][rows.arm == "old"].mean())


def test_treatment_minus_control_passes_and_the_mirror_fails_binary_and_continuous():
    for rows, metric, size in ((BIN, "converted", "risk_difference"), (CONT, "y", "mean_difference")):
        d = diff(rows, metric)
        res = orient(rows, {"method_used": "x", "effect_size": size, "estimate": d}, metric)
        assert res["status"] == "pass" and res["check_id"] == "stat.effect_orientation", res
        bad = orient(rows, {"method_used": "x", "effect_size": size, "estimate": -d}, metric)
        assert bad["status"] == "fail" and bad["details"] == {"recomputed": d, "estimate": -d, "effect_size": size}
        assert "old" not in bad["message"] and "new" not in bad["message"]
    flipped = orient(CONT, {"method_used": "x", "effect_size": "mean_difference", "estimate": diff(CONT, "y")}, "y", "new")
    assert flipped["status"] == "fail"                                          # the same estimate under the other control


def test_a_bool_metric_counts_as_0_1():
    rows = BIN.assign(converted=BIN.converted.astype(bool))
    assert orient(rows, {"method_used": "x", "effect_size": "risk_difference", "estimate": diff(BIN, "converted")})[
        "status"] == "pass"


def test_cliffs_delta_is_p_t_greater_minus_p_t_less_with_ties():
    rows = pd.DataFrame({"arm": ["old"] * 3 + ["new"] * 2, "y": [1, 2, 3, 2, 4]})
    # pairs (t, c): (2,1) > , (2,2) tie, (2,3) < , (4,*) > x3: P(>) = 4/6, P(<) = 1/6
    want = 4 / 6 - 1 / 6
    assert orient(rows, {"method_used": "x", "effect_size": "cliffs_delta", "estimate": want}, "y")["status"] == "pass"
    assert orient(rows, {"method_used": "x", "effect_size": "cliffs_delta", "estimate": -want}, "y")["status"] == "fail"


def test_rate_ratio_is_the_ratio_of_means_and_a_zero_control_warns():
    rows = pd.DataFrame({"arm": ["old"] * 3 + ["new"] * 3, "k": [1, 2, 3, 4, 4, 4]})
    assert orient(rows, {"method_used": "x", "effect_size": "rate_ratio", "estimate": 2.0}, "k")["status"] == "pass"
    assert orient(rows, {"method_used": "x", "effect_size": "rate_ratio", "estimate": 0.5}, "k")["status"] == "fail"
    zero = rows.assign(k=[0, 0, 0, 1, 2, 3])
    res = orient(zero, {"method_used": "x", "effect_size": "rate_ratio", "estimate": 2.0}, "k")
    assert res["status"] == "warn" and res["details"]["reason"] == "orientation_unverified"


def test_an_unverifiable_effect_size_warns_and_no_test_passes():
    for size in ("hazard_ratio", None):
        res = orient(CONT, {"method_used": "x", "effect_size": size, "estimate": 1.3}, "y")
        assert res["status"] == "warn" and res["details"]["reason"] == "orientation_unverified", size
    assert orient(CONT, {"method_used": "none", "not_run_reason": "constant_sample"}, "y")["status"] == "pass"


def test_the_errors_in_order():
    res = orient(CONT, {"method_used": "x", "effect_size": "mean_difference", "estimate": 0.0}, "nope")
    assert res["status"] == "error" and res["details"] == {"error": "column_missing"} and res["message"] == "column_missing"
    three = CONT.assign(arm=["old"] * N + ["new"] * 25 + ["third"] * 25)
    assert orient(three, {"method_used": "x"}, "y")["details"] == {"error": "arms_missing"}
    assert orient(CONT, {"method_used": "x"}, "y", "absent")["details"] == {"error": "arms_missing"}
    one_left = CONT.assign(y=[1.0] * N + [None] * N)                         # the treatment has no metric value
    assert orient(one_left, {"method_used": "x"}, "y")["details"] == {"error": "arms_missing"}
    text = CONT.assign(y=["a"] * (2 * N))
    assert orient(text, {"method_used": "x"}, "y")["details"] == {"error": "metric_not_numeric"}
    # nulls in the metric are dropped before the arms are counted and the means taken
    gaps = CONT.assign(y=[None] * 5 + list(CONT.y[5:]))
    d = float(gaps.y[gaps.arm == "new"].mean() - gaps.y[gaps.arm == "old"].dropna().mean())
    assert orient(gaps, {"method_used": "x", "effect_size": "mean_difference", "estimate": d}, "y")["status"] == "pass"


def test_integer_arms_read_as_float_by_one_empty_cell_keep_their_text():
    # review round 2 (O.3): pandas reads [0, 1, NaN] as float64; the profile labels the arms '0' / '1' (design.py _text)
    rows = pd.DataFrame({"arm": [0] * 40 + [1] * 40 + [None], "converted": np.r_[RNG.random(40) < 0.2, RNG.random(40) < 0.4, 1]})
    assert rows.arm.dtype == float
    kept = rows.dropna()
    d = float(kept.converted[kept.arm == 1].mean() - kept.converted[kept.arm == 0].mean())
    res = orient(rows, {"method_used": "x", "effect_size": "risk_difference", "estimate": d}, control_arm="0")
    assert res["status"] == "pass", res
