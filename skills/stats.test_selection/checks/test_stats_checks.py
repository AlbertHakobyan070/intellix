"""Tests for the stats.test_selection checks: srm, welch_t, two_proportions, mann_whitney_cliffs."""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parent))

from srm import srm_check  # noqa: E402
from two_sample import cliffs_delta, hedges_correction, mann_whitney_cliffs, two_proportions, welch_t  # noqa: E402


def _sample(n: int, mean: float, sd: float) -> np.ndarray:
    """A sample with exactly the requested mean and sample SD (ddof=1)."""
    base = np.arange(n, dtype=float)
    base = (base - base.mean()) / base.std(ddof=1)
    return mean + sd * base


# --- SRM --------------------------------------------------------------------------------------

def test_srm_balanced_passes():
    r = srm_check({"A": 5000, "B": 5000})
    assert r["status"] == "pass" and r["check_id"] == "stat.srm"
    assert r["details"]["p_value"] == pytest.approx(1.0)


def test_srm_detects_mismatch():
    r = srm_check({"control": 5000, "treatment": 5500})
    assert r["status"] == "fail"
    assert r["details"]["chi2"] == pytest.approx(2 * 250 ** 2 / 5250, rel=1e-9)
    assert r["details"]["p_value"] < 1e-5
    assert r["details"]["worst_arm"] in ("control", "treatment")
    assert "sample ratio mismatch" in r["message"]


def test_srm_with_planned_ratios():
    assert srm_check([900, 100], [0.9, 0.1])["status"] == "pass"
    r = srm_check([900, 150], [9, 1])                      # ratios are normalised
    assert r["status"] == "fail"
    assert r["details"]["planned_ratios"] == pytest.approx([0.9, 0.1])


def test_srm_matches_scipy():
    obs = np.array([480, 520, 505])
    r = srm_check(obs)
    expected = np.full(3, obs.sum() / 3)
    ref = stats.chisquare(obs, expected)
    assert r["details"]["chi2"] == pytest.approx(ref.statistic)
    assert r["details"]["p_value"] == pytest.approx(ref.pvalue)


def test_srm_small_expected_warns():
    r = srm_check({"A": 3, "B": 4})
    assert r["status"] == "warn" and r["details"]["min_expected_count"] < 5


@pytest.mark.parametrize("counts,ratios", [([10], None), ([-1, 5], None), ([5, 5], [1.0]), ([0, 0], None),
                                           ([5, 5], [0.5, -0.5])])
def test_srm_errors(counts, ratios):
    assert srm_check(counts, ratios)["status"] == "error"


# --- Welch's t ------------------------------------------------------------------------------------

def test_welch_matches_scipy():
    rng = np.random.default_rng(42)
    x = rng.normal(0.3, 1.0, 37)
    y = rng.normal(0.0, 2.5, 61)
    r = welch_t(x, y)
    ref = stats.ttest_ind(x, y, equal_var=False)
    assert r["status"] == "pass"
    assert r["details"]["t"] == pytest.approx(ref.statistic, rel=1e-12)
    assert r["details"]["p_value"] == pytest.approx(ref.pvalue, rel=1e-12)
    assert r["details"]["df"] == pytest.approx(ref.df, rel=1e-12)
    ci = ref.confidence_interval(0.95)
    assert r["details"]["ci_difference"] == pytest.approx([ci.low, ci.high], rel=1e-12)


@pytest.mark.parametrize("alternative", ["greater", "less"])
def test_welch_one_sided(alternative):
    rng = np.random.default_rng(7)
    x = rng.normal(1.0, 1.0, 20)
    y = rng.normal(0.0, 1.0, 25)
    r = welch_t(x, y, alternative=alternative)
    ref = stats.ttest_ind(x, y, equal_var=False, alternative=alternative)
    assert r["details"]["p_value"] == pytest.approx(ref.pvalue, rel=1e-12)
    lo, hi = r["details"]["ci_difference"]
    assert (hi == math.inf) if alternative == "greater" else (lo == -math.inf)


def test_hedges_g_borenstein_example():
    # Borenstein, Hedges, Higgins & Rothstein (2009) ch. 4: n = 50/50, means 103/100, SDs 5.5/4.5
    # → d = 0.5970, V_d = 0.0418, J = 0.9923, g = 0.5924, V_g = 0.0411.
    x = _sample(50, 103.0, 5.5)
    y = _sample(50, 100.0, 4.5)
    d = welch_t(x, y)["details"]
    assert d["cohens_d"] == pytest.approx(0.5970, abs=5e-4)
    assert d["hedges_J"] == pytest.approx(0.9923, abs=5e-4)
    assert d["hedges_g"] == pytest.approx(0.5924, abs=5e-4)
    assert d["hedges_g_var"] == pytest.approx(0.0411, abs=5e-4)
    assert d["glass_delta_control_y"] == pytest.approx(3.0 / 4.5)
    assert d["effect_size_name"] == "hedges_g"


def test_g_star_s_agrees_with_welch_where_pooled_g_contradicts_it():
    # Revision 16: x ~ N(0, 1) x 40 against y ~ N(0.9, 6) x 8. Welch p 0.160 (interval includes 0), but the pooled-SD g
    # interval [-1.907, -0.347] excludes 0. The unpooled g*s (Delacre et al. 2021) with Bonett's 2008 interval agrees with Welch.
    rng = np.random.default_rng(1)
    x = rng.normal(0, 1, 40)
    y = rng.normal(0.9, 6, 8)
    d = welch_t(y, x)["details"]
    assert d["p_value"] == pytest.approx(0.160, abs=5e-4)
    assert d["ci_difference"][0] < 0 < d["ci_difference"][1]
    assert d["ci_hedges_g"][1] < 0                      # the pooled interval's self-contradiction, kept for student_t overrides
    lo, hi = d["ci_hedges_g_star_s"]
    assert lo < 0 < hi
    # g*s = J(df) * diff / sqrt((v1 + v2) / 2)
    s_star = math.sqrt((d["var_x"] + d["var_y"]) / 2)
    j = hedges_correction(d["df"])
    assert d["hedges_g_star_s"] == pytest.approx(j * d["mean_difference"] / s_star, rel=1e-12)
    assert lo < d["hedges_g_star_s"] < hi


def test_g_star_s_equals_g_for_equal_variances_and_sizes():
    x, y = _sample(50, 103.0, 5.0), _sample(50, 100.0, 5.0)
    d = welch_t(x, y)["details"]
    assert d["hedges_g_star_s"] == pytest.approx(d["hedges_g"], rel=1e-2)


def test_g_star_s_interval_covers_the_true_standardized_difference():
    # Bonett 2008: the interval is for delta* = (mu1 - mu2) / sqrt((s1^2 + s2^2) / 2). 1,500 draws, unequal spreads and sizes:
    # coverage near 0.95 (a loose band: the interval is asymptotic and J shrinks the limits slightly).
    rng = np.random.default_rng(11)
    s1, s2, shift = 1.0, 3.0, 1.5
    truth = shift / math.sqrt((s1**2 + s2**2) / 2)
    hits = 0
    reps = 1500
    for _ in range(reps):
        a = rng.normal(shift, s1, 30)
        b = rng.normal(0.0, s2, 12)
        lo, hi = welch_t(a, b)["details"]["ci_hedges_g_star_s"]
        hits += lo <= truth <= hi
    assert 0.92 <= hits / reps <= 0.975, hits / reps


def test_hedges_correction_properties():
    assert hedges_correction(4) == pytest.approx(0.7979, abs=5e-4)        # Γ(2) / (√2 · Γ(1.5))
    for m in (10, 30, 100, 1000):
        j = hedges_correction(m)
        assert 0 < j < 1
        assert j == pytest.approx(1 - 3 / (4 * m - 1), abs=1e-3)          # the usual approximation
    assert hedges_correction(1000) > hedges_correction(10)
    assert math.isnan(hedges_correction(1))


def test_welch_degenerate_and_errors():
    assert welch_t([1.0], [1.0, 2.0])["status"] == "error"
    assert welch_t([2.0, 2.0], [2.0, 2.0])["status"] == "warn"
    assert welch_t([2.0, 2.0], [3.0, 3.0])["status"] == "error"
    assert welch_t([1, 2, 3], [1, 2, 4], alpha=1.5)["status"] == "error"
    assert welch_t([1, 2, 3], [1, 2, 4], alternative="bigger")["status"] == "error"
    small = welch_t([1, 2, 3, 4, 5], [2, 3, 4, 5, 9])
    assert small["status"] == "warn" and small["details"]["warnings"]


# --- two proportions ---------------------------------------------------------------------------

def test_two_proportions_newcombe_example():
    # Newcombe (1998), Table II, example (a): 56/70 vs 48/80 → method 10 interval 0.0524 to 0.3339.
    r = two_proportions(56, 70, 48, 80)
    assert r["status"] == "pass"
    assert r["details"]["risk_difference"] == pytest.approx(0.2)
    lo, hi = r["details"]["ci_risk_difference"]
    assert lo == pytest.approx(0.0524, abs=1e-3)
    assert hi == pytest.approx(0.3339, abs=1e-3)
    assert r["details"]["z"] == pytest.approx(2.650, abs=5e-3)
    assert r["details"]["fisher_exact_p"] is None


def test_two_proportions_symmetry():
    a = two_proportions(56, 70, 48, 80)["details"]
    b = two_proportions(48, 80, 56, 70)["details"]
    assert a["risk_difference"] == pytest.approx(-b["risk_difference"])
    assert a["ci_risk_difference"][0] == pytest.approx(-b["ci_risk_difference"][1])
    assert a["ci_risk_difference"][1] == pytest.approx(-b["ci_risk_difference"][0])
    assert a["p_value"] == pytest.approx(b["p_value"])


def test_two_proportions_sparse_uses_fisher():
    r = two_proportions(1, 10, 0, 12)
    assert r["status"] == "warn"
    assert r["details"]["min_expected_count"] < 5
    ref = stats.fisher_exact([[1, 9], [0, 12]])[1]
    assert r["details"]["fisher_exact_p"] == pytest.approx(ref)


def test_two_proportions_bounds_and_errors():
    r = two_proportions(0, 50, 0, 50)
    assert r["details"]["p_value"] == 1.0 and r["details"]["ci_risk_difference"][0] <= 0 <= r["details"]["ci_risk_difference"][1]
    assert two_proportions(11, 10, 1, 5)["status"] == "error"
    assert two_proportions(1, 0, 1, 5)["status"] == "error"
    assert two_proportions(1, 5, 1, 5, alternative="x")["status"] == "error"


# --- Mann–Whitney / Cliff's delta -------------------------------------------------------------

def test_cliffs_delta_matches_scipy_u():
    rng = np.random.default_rng(3)
    x = rng.integers(0, 6, 40).astype(float)          # many ties
    y = rng.integers(1, 7, 55).astype(float)
    u1 = stats.mannwhitneyu(x, y).statistic
    assert cliffs_delta(x, y) == pytest.approx(2 * u1 / (40 * 55) - 1, abs=1e-12)


def test_cliffs_delta_bounds():
    assert cliffs_delta(np.array([5.0, 6.0, 7.0]), np.array([1.0, 2.0])) == 1.0
    assert cliffs_delta(np.array([1.0, 2.0]), np.array([5.0, 6.0, 7.0])) == -1.0
    assert cliffs_delta(np.array([1.0, 2.0, 3.0]), np.array([1.0, 2.0, 3.0])) == 0.0


def test_mann_whitney_cliffs_shift():
    rng = np.random.default_rng(11)
    y = rng.standard_t(3, 200)
    x = y + 2.0 + rng.normal(0, 0.01, 200)
    r = mann_whitney_cliffs(x, y, n_boot=500)
    assert r["status"] == "pass"
    assert r["details"]["hodges_lehmann_shift"] == pytest.approx(2.0, abs=0.3)
    assert r["details"]["cliffs_delta"] > 0.6
    lo, hi = r["details"]["ci_cliffs_delta"]
    assert lo <= r["details"]["cliffs_delta"] <= hi
    assert r["details"]["probability_of_superiority"] == pytest.approx((r["details"]["cliffs_delta"] + 1) / 2)
    again = mann_whitney_cliffs(x, y, n_boot=500)
    assert again["details"]["ci_cliffs_delta"] == r["details"]["ci_cliffs_delta"]     # seeded, reproducible


def test_mann_whitney_small_and_errors():
    assert mann_whitney_cliffs([1, 2, 3], [2, 3, 4], n_boot=50)["status"] == "warn"
    assert mann_whitney_cliffs([], [1, 2])["status"] == "error"


# --- M5-7: SRM allocation by arm name, the two-proportions citation, Cliff's delta separation ---

def test_srm_mapping_with_unequal_list_ratios_is_an_error_never_a_fail():
    r = srm_check({"treatment": 3000, "control": 7000}, [0.3, 0.7])
    assert r["status"] == "error" and r["message"] == "ratios_need_arm_names"
    assert srm_check({"a": 5000, "b": 5000}, None)["status"] == "pass"
    assert srm_check({"a": 5000, "b": 5000}, [0.5, 0.5])["status"] == "pass"
    assert srm_check([5000, 5000], [0.3, 0.7])["status"] == "fail"          # a positional list keeps its meaning


def test_two_proportions_cites_the_registry_entry():
    import yaml

    reg = yaml.safe_load((Path(__file__).resolve().parent / "checks.yaml").read_text(encoding="utf-8"))
    r = two_proportions(30, 100, 45, 100)
    assert r["citation"] == reg["stat.two_sample_two_proportions"]["citation"] and "Agresti" not in r["citation"]


def test_cliffs_delta_of_plus_or_minus_one_has_no_interval():
    x, y = np.arange(11.0, 21.0), np.arange(1.0, 11.0)
    for a, b, d in ((x, y, 1.0), (y, x, -1.0)):
        r = mann_whitney_cliffs(a, b, n_boot=50)
        assert r["status"] == "pass" and r["details"]["cliffs_delta"] == d
        assert r["details"]["ci_cliffs_delta"] is None
        assert any("separation" in w for w in r["details"]["warnings"])
    small = mann_whitney_cliffs(np.arange(6.0, 11.0), np.arange(1.0, 6.0), n_boot=50)
    assert small["status"] == "warn" and small["details"]["ci_cliffs_delta"] is None
    text = " ".join(small["details"]["warnings"])
    assert "fewer than 8" in text and "separation" in text
