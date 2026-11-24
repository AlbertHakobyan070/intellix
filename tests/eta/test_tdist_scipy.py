"""eta.tdist against scipy (the `checks` extra); skipped with a named reason without it."""
import math

import pytest

stats = pytest.importorskip("scipy.stats", reason="needs the checks extra (.[dev,checks])")

from ds_agents.eta.tdist import t_cdf, t_ppf  # noqa: E402

DFS = [1, 2, 4, 10, 30, 204, 1e4]
XS = [-1e3, -50, -5, -1, -0.1, 0, 0.5, 3]


@pytest.mark.parametrize("df", DFS)
@pytest.mark.parametrize("x", XS)
def test_t_cdf_matches_scipy(x, df):
    ref = float(stats.t.cdf(x, df))
    if x < 0:
        assert t_cdf(x, df) == pytest.approx(ref, rel=1e-9)
    else:
        assert abs(t_cdf(x, df) - ref) < 1e-12


@pytest.mark.parametrize("df", DFS)
@pytest.mark.parametrize("p", [1e-300, 1e-20, 1e-3, 0.2, 0.8, 0.999])
def test_t_ppf_matches_scipy(p, df):
    ref = float(stats.t.ppf(p, df))
    if not math.isfinite(ref):                      # scipy returns -inf for (1e-300, df 10): compare through the CDF instead
        assert t_cdf(t_ppf(p, df), df) == pytest.approx(p, rel=1e-9)
    else:
        assert t_ppf(p, df) == pytest.approx(ref, rel=1e-9)
