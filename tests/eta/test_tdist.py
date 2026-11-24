"""eta.tdist against frozen reference values (docs/contracts/M8.md section 2.2, M8-1 acceptance); hermetic, no scipy."""
import math

import pytest

from ds_agents.eta.model import Z80
from ds_agents.eta.tdist import t_cdf, t_ppf


@pytest.mark.parametrize(("df", "expected"), [(4, 0.9409645772351816), (5, 0.9195437802408271), (10, 0.8790578285505889),
                                              (30, 0.853767261471298)])
def test_t_ppf_80_reference_values(df, expected):
    assert abs(t_ppf(0.8, df) - expected) < 1e-9


def test_t_ppf_80_df4_to_six_places_and_the_normal_limit():
    assert round(t_ppf(0.8, 4), 6) == 0.940965
    assert abs(t_ppf(0.8, 1e6) - Z80) < 1e-6


@pytest.mark.parametrize("df", [1, 4, 10, 30, 204])
@pytest.mark.parametrize("p", [0.001, 0.2, 0.5, 0.8, 0.999])
def test_round_trip(p, df):
    assert abs(t_cdf(t_ppf(p, df), df) - p) < 1e-9


@pytest.mark.parametrize("df", [4, 10, 30])
@pytest.mark.parametrize("p", [1e-10, 1e-50, 1e-150, 1e-300])
def test_lower_tails_keep_relative_precision(p, df):
    assert t_cdf(t_ppf(p, df), df) == pytest.approx(p, rel=1e-9)


def test_frozen_tail_literals():
    assert t_cdf(-40, 4) == pytest.approx(1.1670081613006339e-06, rel=1e-9)
    assert t_ppf(1e-300, 4) == pytest.approx(-1.3160740129524924e+75, rel=1e-9)


def test_t_ppf_of_a_subnormal_is_finite_and_negative():
    x = t_ppf(5e-324, 4)
    assert math.isfinite(x) and x < 0


@pytest.mark.parametrize("df", [1, 4, 30])
def test_centre_and_symmetry(df):
    assert t_cdf(0, df) == 0.5
    for x in (0.3, 2.0, 11.0):
        assert abs(t_cdf(x, df) + t_cdf(-x, df) - 1.0) < 1e-15


def test_infinities_and_huge_arguments_do_not_overflow():
    assert t_cdf(-math.inf, 4) == 0.0 and t_cdf(math.inf, 4) == 1.0
    assert t_cdf(-1e200, 4) == 0.0 and t_cdf(1e200, 4) == 1.0


@pytest.mark.parametrize("df", [0, -1, math.nan, math.inf])
def test_a_bad_df_raises(df):
    with pytest.raises(ValueError):
        t_cdf(0.0, df)
    with pytest.raises(ValueError):
        t_ppf(0.5, df)


@pytest.mark.parametrize("p", [0, 1, -0.1, 1.1, math.nan])
def test_a_bad_p_raises(p):
    with pytest.raises(ValueError):
        t_ppf(p, 4)


def test_a_nan_x_raises():
    with pytest.raises(ValueError):
        t_cdf(math.nan, 4)


@pytest.mark.parametrize("df", [4.0, 10.0, 204.0, 1004.0])
@pytest.mark.parametrize("s", [0.3, 1e-9, 1e-200])
def test_the_descending_sweep_agrees_with_t_ppf(df, s):
    from ds_agents.eta.tdist import t_ppf_descending
    ps = [max(s * (1.0 - (i + 0.5) / 64), 5e-324) for i in range(64)]
    for p, x in zip(ps, t_ppf_descending(ps, df), strict=True):
        assert abs(x - t_ppf(p, df)) <= 3e-10 * max(1.0, abs(x))


def test_the_descending_sweep_refuses_an_increasing_sequence_and_a_bad_p():
    from ds_agents.eta.tdist import t_ppf_descending
    with pytest.raises(ValueError):
        t_ppf_descending([0.1, 0.2], 5.0)
    with pytest.raises(ValueError):
        t_ppf_descending([0.1, 0.0], 5.0)
