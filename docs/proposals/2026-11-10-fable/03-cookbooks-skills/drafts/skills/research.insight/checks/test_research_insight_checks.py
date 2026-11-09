"""Tests for the research.insight screens (DRAFT): multiplicity, Simpson, regression to the mean, practical threshold."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from insight_screens import (  # noqa: E402
    bh_adjust,
    holm_adjust,
    multiplicity_over_candidates,
    practical_threshold,
    rtm_screen,
    simpson_screen,
)

# --- multiplicity -----------------------------------------------------------------------------


def test_holm_matches_textbook_example():
    # Holm 1979 style: p = (0.01, 0.02, 0.03, 0.04) with m = 4 → adjusted (0.04, 0.06, 0.06, 0.06)
    adj = holm_adjust(np.array([0.01, 0.02, 0.03, 0.04]))
    assert adj == pytest.approx([0.04, 0.06, 0.06, 0.06])


def test_bh_matches_known_values():
    # p = (0.001, 0.01, 0.04, 0.2), m = 4 → q = (0.004, 0.02, 0.0533, 0.2)
    adj = bh_adjust(np.array([0.001, 0.01, 0.04, 0.2]))
    assert adj == pytest.approx([0.004, 0.02, 0.04 * 4 / 3, 0.2])


def test_bh_is_monotone_and_capped():
    rng = np.random.default_rng(1)
    p = rng.uniform(size=50)
    adj = bh_adjust(p)
    order = np.argsort(p)
    assert np.all(np.diff(adj[order]) >= -1e-12)
    assert adj.max() <= 1.0


def test_segment_fishing_trap_fails_unadjusted_claim():
    # 40 segments under the null, two nominally below 0.05 by chance; neither survives BH
    rng = np.random.default_rng(24)
    p = rng.uniform(size=40)
    p[3], p[17] = 0.012, 0.031
    pv = {f"seg_{i}": float(v) for i, v in enumerate(p)}
    r = multiplicity_over_candidates(pv, ["seg_3", "seg_17"])
    assert r["status"] == "fail"
    assert set(r["details"]["claimed_failing"]) == {"seg_3", "seg_17"}
    assert r["details"]["n_examined"] == 40


def test_real_effect_survives():
    pv = {"a": 1e-6, "b": 0.3, "c": 0.8}
    r = multiplicity_over_candidates(pv, ["a"], method="holm")
    assert r["status"] == "pass" and r["details"]["survivors"] == ["a"]


@pytest.mark.parametrize(
    "pv,claimed,kw",
    [
        ({}, [], {}),
        ({"a": 1.5}, [], {}),
        ({"a": 0.1}, ["zz"], {}),
        ({"a": 0.1}, [], {"method": "bonferroni_plus"}),
        ({"a": 0.1}, [], {"alpha": 1.0}),
    ],
)
def test_multiplicity_errors(pv, claimed, kw):
    assert multiplicity_over_candidates(pv, claimed, **kw)["status"] == "error"


# --- Simpson ----------------------------------------------------------------------------------


def test_simpson_reversal_warns():
    # aggregate favours A (+0.08) while every stratum favours B
    r = simpson_screen(0.08, [-0.05, -0.04], [0.5, 0.5])
    assert r["status"] == "warn" and r["details"]["reversal"] is True


def test_simpson_attenuation_warns_above_named_constant():
    r = simpson_screen(0.10, [0.03, 0.03], [0.5, 0.5])
    assert r["status"] == "warn" and r["details"]["attenuation"] == pytest.approx(0.7)


def test_simpson_agreement_passes():
    r = simpson_screen(0.10, [0.09, 0.11], [0.4, 0.6])
    assert r["status"] == "pass"


def test_simpson_errors():
    assert simpson_screen(0.1, [0.1], [1.0])["status"] == "error"
    assert simpson_screen(0.1, [0.1, 0.2], [0.0, 0.0])["status"] == "error"


# --- regression to the mean -------------------------------------------------------------------


def _rtm_population(n: int, rho: float, effect: float, seed: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    true = rng.normal(0, np.sqrt(rho), n)
    pre = true + rng.normal(0, np.sqrt(1 - rho), n)
    post = true + rng.normal(0, np.sqrt(1 - rho), n)
    selected = pre <= np.quantile(pre, 0.1)  # the "worst decile"
    post = post + effect * selected
    return pre, post, selected


def test_rtm_trap_no_intervention_warns():
    pre, post, sel = _rtm_population(5000, 0.5, 0.0, 23)
    r = rtm_screen(pre, post, sel)
    assert r["status"] == "warn"
    assert r["details"]["observed_change"] > 0  # the worst decile "improved"
    assert r["details"]["expected_change_under_rtm"] == pytest.approx(r["details"]["observed_change"], abs=0.1)
    assert abs(r["details"]["z_beyond_rtm"]) < 2.0


def test_rtm_real_effect_passes():
    pre, post, sel = _rtm_population(5000, 0.5, 0.8, 23)
    r = rtm_screen(pre, post, sel)
    assert r["status"] == "pass" and r["details"]["change_beyond_rtm"] > 0.5 and r["details"]["z_beyond_rtm"] > 2.0


def test_rtm_errors():
    assert rtm_screen([1.0] * 5, [1.0] * 5, [True] * 5)["status"] == "error"
    x = np.arange(20.0)
    assert rtm_screen(x, x, [True] * 20)["status"] == "error"
    assert rtm_screen(np.ones(20), x, [True] * 5 + [False] * 15)["status"] == "error"


# --- practical threshold --------------------------------------------------------------------


def test_effect_beyond_threshold_passes():
    assert practical_threshold(0.6, 1.2, 0.5)["status"] == "pass"
    assert practical_threshold(-1.2, -0.6, 0.5)["status"] == "pass"


def test_detectable_but_not_practical_fails_with_reason():
    r = practical_threshold(0.1, 0.4, 0.5)
    assert r["status"] == "fail" and r["details"]["ci_excludes_zero"] is True and r["details"]["ci_beyond_threshold"] is False


def test_null_inside_bounds_passes_and_outside_fails():
    assert practical_threshold(-0.2, 0.3, 0.5, claim="null")["status"] == "pass"
    assert practical_threshold(-0.2, 0.7, 0.5, claim="null")["status"] == "fail"


def test_practical_errors():
    assert practical_threshold(0.3, 0.1, 0.5)["status"] == "error"
    assert practical_threshold(0.1, 0.3, 0.0)["status"] == "error"
    assert practical_threshold(0.1, 0.3, 0.5, claim="maybe")["status"] == "error"
