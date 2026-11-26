"""`bench.stats` recomputed with numpy and scipy (the `checks` extra; docs/contracts/M8.md sections 7.8 and 12.1); skipped with
a named reason without it.

Covered where scipy (or numpy) has the function: `quantile7` (numpy's default `linear` method is Hyndman-Fan type 7),
`mcnemar_exact` (the exact two-sided binomial test at p = 0.5 on the discordant pairs) and `wilson`
(`BinomTestResult.proportion_ci(method="wilson")`). scipy has no Holm adjustment, no weighted Cohen's kappa, no Gwet AC1 and no
Fleiss kappa (they are in statsmodels and scikit-learn, which the extra does not hold), so those stay frozen literals in
`test_stats.py` only."""
import pytest

np = pytest.importorskip("numpy", reason="needs the checks extra (.[dev,checks])")
stats = pytest.importorskip("scipy.stats", reason="needs the checks extra (.[dev,checks])")

from ds_agents.bench import stats as s  # noqa: E402


@pytest.mark.parametrize("q", [0.0, 0.025, 0.1, 0.5, 0.9, 0.975, 1.0])
@pytest.mark.parametrize("xs", [list(range(1, 11)), [0.0, 0.5, 0.5, 1.0], [3.2, -1.0, 7.5, 2.25, 9.0, 0.1, 4.4]])
def test_quantile7_matches_numpy_linear(xs, q):
    assert s.quantile7([float(x) for x in xs], q) == pytest.approx(float(np.quantile(xs, q, method="linear")), abs=1e-12)


@pytest.mark.parametrize(("b", "c"), [(2, 8), (8, 2), (0, 5), (5, 5), (1, 0), (13, 4), (30, 41)])
def test_mcnemar_exact_matches_the_binomial_test(b, c):
    ref = float(stats.binomtest(min(b, c), b + c, 0.5, alternative="two-sided").pvalue)
    assert s.mcnemar_exact(b, c) == pytest.approx(ref, rel=1e-12)


@pytest.mark.parametrize(("k", "n"), [(16, 17), (0, 10), (10, 10), (9, 10), (45, 60), (1, 3)])
def test_wilson_matches_scipy(k, n):
    ci = stats.binomtest(k, n).proportion_ci(confidence_level=0.95, method="wilson")
    lo, hi = s.wilson(k, n)
    assert lo == pytest.approx(float(ci.low), abs=1e-12) and hi == pytest.approx(float(ci.high), abs=1e-12)
