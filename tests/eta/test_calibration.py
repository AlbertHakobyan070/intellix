"""eta.calibration (docs/contracts/M8.md section 2.9): PIT, coverage, the monthly c rule, the run-level evidence. Hermetic."""
import math

import pytest

from ds_agents.eta.calibration import AdrEvidence, RunSettled, Settled, _wilson, adr_evidence, coverage, next_c, pit
from ds_agents.eta.models import Prediction

LN100 = math.log(100.0)


def prediction(mu=LN100, scale=0.5, df=4.0) -> Prediction:
    return Prediction(key="a.b|-|p/T2|?", family="a", basis="prior", n=0, mu=mu, scale=scale, df=df, c=1.0,
                      p50_s=math.exp(mu), p80_s=math.exp(mu + 0.9 * scale), prior_source="default")


def test_wilson_reference_values():
    assert round(_wilson(16, 17)[0], 4) == 0.7302
    lo, hi = _wilson(15, 20)
    assert (lo, hi) == pytest.approx((0.531299, 0.888138), abs=1e-6)
    assert _wilson(11, 20)[1] == pytest.approx(0.741802, abs=1e-6)


@pytest.mark.parametrize(("c", "hits", "n", "expected"), [(1.0, 15, 20, 1.0), (1.0, 11, 20, 1.1), (1.0, 20, 20, 0.95),
                                                          (1.0, 5, 19, 1.0), (2.9, 0, 100, 3.0), (0.51, 100, 100, 0.5)])
def test_next_c_frozen_cases(c, hits, n, expected):
    assert next_c(c, hits, n) == pytest.approx(expected)


@pytest.mark.parametrize(("hits", "n"), [(21, 20), (-1, 20)])
def test_next_c_refuses_impossible_counts(hits, n):
    with pytest.raises(ValueError):
        next_c(1.0, hits, n)


def test_pit_is_one_half_at_the_median_and_clamps_a_sub_second_actual():
    p = prediction(mu=math.log(100.0))
    assert pit(100.0, p) == pytest.approx(0.5, abs=1e-12)
    assert pit(0.3, p) == pit(1.0, p)
    assert 0.0 <= pit(1e12, p) <= 1.0


ROWS = [Settled(actual_s=50, p50_s=100, p80_s=150, pit=0.05, basis="prior"),
        Settled(actual_s=100, p50_s=100, p80_s=150, pit=0.5, basis="history"),
        Settled(actual_s=120, p50_s=100, p80_s=150, pit=0.7, basis="history"),
        Settled(actual_s=300, p50_s=100, p80_s=150, pit=1.0, basis="prior"),
        Settled(actual_s=0.5, p50_s=0.2, p80_s=2.0, pit=0.1, basis="prior")]


def test_coverage_on_hand_computed_rows():
    c = coverage(ROWS)
    assert c.n == 5
    assert c.coverage_50 == pytest.approx(2 / 5) and c.coverage_80 == pytest.approx(4 / 5)
    expected_error = (math.log(2) + 0 + math.log(1.2) + math.log(3) + 0) / 5      # the last: ln 1 vs ln 1 (clamped)
    assert c.log_error == pytest.approx(expected_error)
    expected_sharp = (4 * math.log(1.5) + math.log(2.0)) / 5
    assert c.sharpness == pytest.approx(expected_sharp) and c.prior_share == pytest.approx(3 / 5)
    assert c.pit_hist == (1, 1, 0, 0, 0, 1, 0, 1, 0, 1)


def test_an_empty_coverage_has_n_zero_and_no_rates():
    c = coverage([])
    assert c.n == 0 and c.pit_hist == (0,) * 10
    assert (c.coverage_50, c.coverage_80, c.log_error, c.sharpness, c.prior_share) == (None,) * 5


def test_adr_evidence_on_three_runs():
    runs = [RunSettled(actual_s=100, mc_p50_s=80, mc_p80_s=120, cp_p50_s=50, cp_p80_s=90),
            RunSettled(actual_s=200, mc_p50_s=100, mc_p80_s=210, cp_p50_s=100, cp_p80_s=150),
            RunSettled(actual_s=50, mc_p50_s=0.4, mc_p80_s=60, cp_p50_s=40, cp_p80_s=44)]
    e = adr_evidence(runs)
    assert e.n == 3 and e.mc_coverage_80 == pytest.approx(1.0) and e.cp_coverage_80 == pytest.approx(0.0)
    assert e.mc_sharpness == pytest.approx((math.log(1.5) + math.log(2.1) + math.log(60)) / 3)
    assert e.cp_sharpness == pytest.approx((math.log(1.8) + math.log(1.5) + math.log(1.1)) / 3)
    assert adr_evidence([]) == AdrEvidence(0, None, None, None, None)
