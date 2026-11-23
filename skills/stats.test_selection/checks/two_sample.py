"""``stat.two_sample`` — the two-sample estimators the test-selector table points at.

Every function is pure (numpy + scipy only), takes plain arrays or counts and
returns the check-result dict of ``docs/COOKBOOKS.md`` §6 (``check_id``, ``status``,
``message``, ``details``, ``citation``). They are estimators, not yes/no gates: the
statistic, its p-value, the effect size and its confidence interval travel
together, because a p-value alone is not a result (Wasserstein & Lazar 2016).
``status`` is ``pass`` when the estimate is valid, ``warn`` when a small-sample or
sparse-count caveat applies, ``error`` when the inputs cannot be analysed.

``welch_t(x, y, *, alpha=0.05, alternative="two-sided")``
    Welch's unequal-variances t-test with Welch–Satterthwaite degrees of freedom
    (Welch 1947), the confidence interval for the mean difference, and Hedges' g
    with the exact small-sample correction J(m) = Γ(m/2) / (√(m/2) · Γ((m−1)/2))
    (Hedges 1981) and its large-sample variance V_g = J² · [(n1+n2)/(n1·n2) +
    d²/(2(n1+n2))] (Hedges & Olkin 1985; Borenstein et al. 2009, eqs 4.18–4.24).
    Welch is the default two-sample test, not a fallback (Delacre, Lakens & Leys
    2017). g standardises by the pooled SD, which the larger arm dominates when the
    variances and sizes differ: its interval can then exclude 0 while Welch's p is far
    above alpha. The companion effect of the table's ``cont2`` row is therefore
    ``hedges_g_star_s`` = J(df) * diff / sqrt((v1 + v2) / 2), the unpooled standardiser
    (Delacre et al. 2021, 'Why Hedges' g*s based on the non-pooled standard deviation
    should be reported with Welch's t-test'), with Bonett's (2008) interval: var(d*) =
    d*^2 (v1^2/(n1-1) + v2^2/(n2-1)) / (8 s*^4) + (v1/(n1-1) + v2/(n2-1)) / s*^2,
    s*^2 = (v1 + v2) / 2, a normal-theory delta-method result checked here by simulation
    (J at the Welch df is this module's reading of Delacre et al., not re-read). The
    pooled ``hedges_g`` stays for a ``student_t`` override chosen at the gate. Also
    read ``glass_delta`` (control-SD scaled, Glass 1976) when the variances differ.
``two_proportions(x1, n1, x2, n2, *, alpha=0.05, alternative="two-sided")``
    Risk difference with Newcombe's hybrid Wilson-score interval (method 10 of
    Newcombe 1998), the pooled two-proportion z test, the relative risk, and
    Fisher's exact p-value whenever an expected cell count is below 5 (Cochran 1954).
``mann_whitney_cliffs(x, y, *, alpha=0.05, alternative="two-sided", n_boot=2000, seed=0)``
    Mann–Whitney U (Mann & Whitney 1947) with Cliff's delta (Cliff 1993), a seeded
    percentile-bootstrap interval for delta, the probability of superiority and the
    Hodges–Lehmann shift estimate (Hodges & Lehmann 1963).
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from scipy import stats
from scipy.optimize import brentq
from scipy.special import gammaln

CHECK_ID = "stat.two_sample"
ALTERNATIVES = ("two-sided", "greater", "less")

CITE_WELCH = ("Welch 1947 Biometrika 34:28; Delacre, Lakens & Leys 2017 Int Rev Soc Psychol 30:92; "
              "Hedges 1981 J Educ Stat 6:107; Hedges & Olkin 1985 Statistical Methods for Meta-Analysis; "
              "Borenstein, Hedges, Higgins & Rothstein 2009 Introduction to Meta-Analysis ch. 4")
CITE_PROP = (
    "Newcombe, R. G. (1998). Interval estimation for the difference between independent proportions: comparison of "
    "eleven methods. Statistics in Medicine, 17(8), 873-890 (hybrid score interval, method 10: ci_risk_difference);"
    " Mee, R. W. (1984). Confidence bounds for the difference between two probabilities. Biometrics, 40(4), "
    "1175-1176 (score interval that inverts the pooled z test: ci_risk_difference_score); Farrington, C. P., & "
    "Manning, G. (1990). Test statistics and sample size formulae for comparative binomial trials with null "
    "hypothesis of non-zero risk difference or non-unity relative risk. Statistics in Medicine, 9(12), 1447-1454 "
    "(closed-form restricted MLE under a fixed difference); Cochran, W. G. (1954). Some methods for strengthening "
    "the common chi-square tests. Biometrics, 10(4), 417-451 (Fisher's exact p when an expected count is below 5)"
)
SEPARATION = "separation: Cliff's delta is plus or minus 1, so the interval is not estimable"
CITE_MW = ("Mann & Whitney 1947 Ann Math Stat 18:50; Cliff 1993 Psychol Bull 114:494; "
           "Hodges & Lehmann 1963 Ann Math Stat 34:598; Efron & Tibshirani 1993 An Introduction to the Bootstrap")


def _result(check_id: str, status: str, message: str, details: dict[str, Any], citation: str) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message, "details": details, "citation": citation}


def _clean(a: Any) -> np.ndarray:
    arr = np.asarray(a, dtype=float).ravel()
    return arr[np.isfinite(arr)]


def _check_common(alpha: float, alternative: str) -> str | None:
    if alternative not in ALTERNATIVES:
        return f"alternative must be one of {ALTERNATIVES}, got {alternative!r}"
    if not 0.0 < alpha < 1.0:
        return f"alpha must be in (0, 1), got {alpha}"
    return None


# --- Hedges' correction ----------------------------------------------------------------------

def hedges_correction(m: float) -> float:
    """Exact J(m) = Γ(m/2) / (√(m/2) Γ((m−1)/2)) for m = n1 + n2 − 2 (Hedges 1981).
    J(m) < 1 and J(m) → 1 as m grows; 1 − 3/(4m − 1) is its usual approximation."""
    if m <= 1:
        return float("nan")
    return float(math.exp(gammaln(m / 2.0) - 0.5 * math.log(m / 2.0) - gammaln((m - 1.0) / 2.0)))


# --- Welch's t ---------------------------------------------------------------------------------

def welch_t(x: Any, y: Any, *, alpha: float = 0.05, alternative: str = "two-sided") -> dict[str, Any]:
    """Welch t-test of mean(x) − mean(y) with CI, Hedges' g (and its CI) and Glass's Δ."""
    cid = f"{CHECK_ID}.welch_t"
    bad = _check_common(alpha, alternative)
    if bad:
        return _result(cid, "error", bad, {}, CITE_WELCH)
    x, y = _clean(x), _clean(y)
    n1, n2 = int(x.size), int(y.size)
    if n1 < 2 or n2 < 2:
        return _result(cid, "error", f"each sample needs at least 2 finite values (got {n1} and {n2})",
                       {"n1": n1, "n2": n2}, CITE_WELCH)
    m1, m2 = float(x.mean()), float(y.mean())
    v1, v2 = float(x.var(ddof=1)), float(y.var(ddof=1))
    diff = m1 - m2
    se2 = v1 / n1 + v2 / n2
    warnings: list[str] = []
    if se2 == 0.0:
        details = {"n1": n1, "n2": n2, "mean_x": m1, "mean_y": m2, "mean_difference": diff, "var_x": v1, "var_y": v2}
        if diff == 0.0:
            return _result(cid, "warn", "both samples are constant and equal: no difference, no sampling variance",
                           {**details, "t": 0.0, "p_value": 1.0}, CITE_WELCH)
        return _result(cid, "error", "both samples are constant but differ: the t statistic is undefined",
                       details, CITE_WELCH)
    se = math.sqrt(se2)
    df = se2 ** 2 / ((v1 / n1) ** 2 / (n1 - 1) + (v2 / n2) ** 2 / (n2 - 1))
    t = diff / se
    if alternative == "two-sided":
        p = float(2.0 * stats.t.sf(abs(t), df))
        q = float(stats.t.ppf(1.0 - alpha / 2.0, df))
        ci = (diff - q * se, diff + q * se)
    elif alternative == "greater":
        p = float(stats.t.sf(t, df))
        q = float(stats.t.ppf(1.0 - alpha, df))
        ci = (diff - q * se, math.inf)
    else:
        p = float(stats.t.cdf(t, df))
        q = float(stats.t.ppf(1.0 - alpha, df))
        ci = (-math.inf, diff + q * se)
    m = n1 + n2 - 2
    sp2 = ((n1 - 1) * v1 + (n2 - 1) * v2) / m
    j = hedges_correction(m)
    if sp2 > 0.0:
        d = diff / math.sqrt(sp2)
        g = j * d
        var_d = (n1 + n2) / (n1 * n2) + d * d / (2.0 * (n1 + n2))
        var_g = j * j * var_d
        z = float(stats.norm.ppf(1.0 - alpha / 2.0))
        g_ci = (g - z * math.sqrt(var_g), g + z * math.sqrt(var_g))
    else:
        d = g = var_g = float("nan")
        g_ci = (float("nan"), float("nan"))
    # unpooled standardiser, Bonett 2008 interval; J at the Welch df (see the module docstring)
    s_star2 = (v1 + v2) / 2.0
    if s_star2 > 0.0:
        d_star = diff / math.sqrt(s_star2)
        var_d_star = d_star**2 * (v1**2 / (n1 - 1) + v2**2 / (n2 - 1)) / (8.0 * s_star2**2) + (
            v1 / (n1 - 1) + v2 / (n2 - 1)
        ) / s_star2
        j_star = hedges_correction(df)
        zs = float(stats.norm.ppf(1.0 - alpha / 2.0))
        g_star = j_star * d_star
        g_star_ci = (j_star * (d_star - zs * math.sqrt(var_d_star)), j_star * (d_star + zs * math.sqrt(var_d_star)))
    else:
        g_star = var_d_star = float("nan")
        g_star_ci = (float("nan"), float("nan"))
    glass = diff / math.sqrt(v2) if v2 > 0.0 else float("nan")
    if min(n1, n2) < 10:
        warnings.append("a group has fewer than 10 observations: the t reference distribution and J are rough")
    if min(v1, v2) > 0.0:
        variance_ratio = max(v1, v2) / min(v1, v2)
    else:
        variance_ratio = math.inf
        warnings.append("one sample is constant")
    details = {
        "n1": n1, "n2": n2, "mean_x": m1, "mean_y": m2, "var_x": v1, "var_y": v2,
        "mean_difference": diff, "se_difference": se, "df": df, "t": t, "p_value": p,
        "alpha": alpha, "alternative": alternative, "ci_difference": [ci[0], ci[1]],
        "effect_size_name": "hedges_g", "cohens_d": d, "hedges_J": j, "hedges_g": g, "hedges_g_var": var_g,
        "ci_hedges_g": [g_ci[0], g_ci[1]],
        "hedges_g_star_s": g_star, "hedges_g_star_s_var": (j_star**2 * var_d_star if s_star2 > 0.0 else var_d_star),
        "ci_hedges_g_star_s": [g_star_ci[0], g_star_ci[1]],
        "glass_delta_control_y": glass, "variance_ratio": variance_ratio,
        "warnings": warnings,
    }
    msg = (f"Welch t({df:.1f}) = {t:.3f}, p = {p:.3g}; difference {diff:.4g} "
           f"[{ci[0]:.4g}, {ci[1]:.4g}]; Hedges g*s = {g_star:.3f} [{g_star_ci[0]:.3f}, {g_star_ci[1]:.3f}]")
    return _result(cid, "warn" if warnings else "pass", msg, details, CITE_WELCH)


# --- two proportions ---------------------------------------------------------------------------

def wilson_interval(x: int, n: int, z: float) -> tuple[float, float, float]:
    """(p̂, lower, upper): the Wilson score interval (Wilson 1927)."""
    p = x / n
    z2 = z * z
    denom = 1.0 + z2 / n
    centre = (p + z2 / (2.0 * n)) / denom
    half = z * math.sqrt(p * (1.0 - p) / n + z2 / (4.0 * n * n)) / denom
    return p, max(0.0, centre - half), min(1.0, centre + half)


def _fm_rmle(x1: int, n1: int, x2: int, n2: int, d: float) -> tuple[float, float]:
    """Restricted MLE of (p1, p2) under p1 - p2 = d, closed form (Farrington & Manning 1990 Stat Med 9:1447)."""
    th = n2 / n1
    a = 1 + th
    b = -(1 + th + x1 / n1 + th * x2 / n2 + d * (th + 2))
    c = d * d + d * (2 * x1 / n1 + th + 1) + x1 / n1 + th * x2 / n2
    e = -x1 / n1 * d * (1 + d)
    v = b**3 / (27 * a**3) - b * c / (6 * a * a) + e / (2 * a)
    u = math.copysign(1, v) * math.sqrt(max(b * b / (9 * a * a) - c / (3 * a), 0.0))
    w = (math.pi + (math.acos(max(-1.0, min(1.0, v / u**3))) if u else 0.0)) / 3
    p1 = 2 * u * math.cos(w) - b / (3 * a)

    def clip(q: float) -> float:
        return min(max(q, 1e-12), 1 - 1e-12)

    return clip(p1), clip(p1 - d)


def score_interval_mee(x1: int, n1: int, x2: int, n2: int, alpha: float = 0.05) -> tuple[float, float]:
    """Mee's (1984 Biometrics 40:1175) score interval for p1 - p2: Miettinen & Nurminen's (1985 Stat Med 4:213) without the
    N/(N-1) factor. At a difference of 0 the restricted MLE is the pooled proportion, so it excludes 0 exactly when the pooled
    z test gives p < alpha (the interval of the cookbook's bin2 row; Newcombe's hybrid interval does not invert that test)."""
    dh, z = x1 / n1 - x2 / n2, float(stats.norm.ppf(1 - alpha / 2))

    def f(d: float) -> float:
        q1, q2 = _fm_rmle(x1, n1, x2, n2, d)
        return (dh - d) / math.sqrt(q1 * (1 - q1) / n1 + q2 * (1 - q2) / n2)

    lo = -1.0 if f(-1 + 1e-9) < z else brentq(lambda d: f(d) - z, -1 + 1e-9, dh)
    hi = 1.0 if f(1 - 1e-9) > -z else brentq(lambda d: f(d) + z, dh, 1 - 1e-9)
    return lo, hi


def two_proportions(x1: int, n1: int, x2: int, n2: int, *, alpha: float = 0.05,
                    alternative: str = "two-sided") -> dict[str, Any]:
    """Risk difference p1 − p2 with Newcombe's hybrid-score CI (two-sided at 1 − alpha),
    Mee's score interval (inverts the pooled z test), the pooled z test, relative risk,
    and Fisher's exact p when an expected count < 5."""
    cid = f"{CHECK_ID}.two_proportions"
    bad = _check_common(alpha, alternative)
    if bad:
        return _result(cid, "error", bad, {}, CITE_PROP)
    try:
        x1, n1, x2, n2 = int(x1), int(n1), int(x2), int(n2)
    except (TypeError, ValueError):
        return _result(cid, "error", "counts must be integers", {}, CITE_PROP)
    if n1 <= 0 or n2 <= 0 or not 0 <= x1 <= n1 or not 0 <= x2 <= n2:
        return _result(cid, "error", "need 0 <= successes <= trials and trials > 0 in both groups",
                       {"x1": x1, "n1": n1, "x2": x2, "n2": n2}, CITE_PROP)
    z = float(stats.norm.ppf(1.0 - alpha / 2.0))
    p1, l1, u1 = wilson_interval(x1, n1, z)
    p2, l2, u2 = wilson_interval(x2, n2, z)
    diff = p1 - p2
    lower = diff - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2)
    upper = diff + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2)
    score_lo, score_hi = score_interval_mee(x1, n1, x2, n2, alpha)
    pool = (x1 + x2) / (n1 + n2)
    se0 = math.sqrt(pool * (1.0 - pool) * (1.0 / n1 + 1.0 / n2))
    if se0 == 0.0:
        zstat, p = 0.0, 1.0
    else:
        zstat = diff / se0
        if alternative == "two-sided":
            p = float(2.0 * stats.norm.sf(abs(zstat)))
        elif alternative == "greater":
            p = float(stats.norm.sf(zstat))
        else:
            p = float(stats.norm.cdf(zstat))
    expected = [n1 * pool, n1 * (1.0 - pool), n2 * pool, n2 * (1.0 - pool)]
    min_expected = min(expected)
    warnings: list[str] = []
    fisher_p: float | None = None
    if min_expected < 5.0:
        fisher_p = float(stats.fisher_exact([[x1, n1 - x1], [x2, n2 - x2]], alternative=alternative)[1])
        warnings.append("an expected cell count is below 5: report Fisher's exact p-value (Cochran 1954)")
    details = {
        "x1": x1, "n1": n1, "x2": x2, "n2": n2, "p1": p1, "p2": p2,
        "risk_difference": diff, "ci_risk_difference": [lower, upper], "ci_method": "newcombe_hybrid_score",
        "ci_risk_difference_score": [score_lo, score_hi], "ci_method_score": "score_interval_uncorrected",
        "relative_risk": (p1 / p2) if p2 > 0 else float("nan"),
        "wilson_p1": [l1, u1], "wilson_p2": [l2, u2],
        "z": zstat, "p_value": p, "alpha": alpha, "alternative": alternative,
        "pooled_p": pool, "min_expected_count": min_expected, "fisher_exact_p": fisher_p,
        "effect_size_name": "risk_difference", "warnings": warnings,
    }
    msg = (f"risk difference {diff:+.4f} [{lower:+.4f}, {upper:+.4f}] (Newcombe); z = {zstat:.3f}, "
           f"p = {p:.3g}" + (f"; Fisher exact p = {fisher_p:.3g}" if fisher_p is not None else ""))
    return _result(cid, "warn" if warnings else "pass", msg, details, CITE_PROP)


# --- Mann–Whitney with Cliff's delta -----------------------------------------------------------

def cliffs_delta(x: np.ndarray, y: np.ndarray) -> float:
    """δ = [#(x > y) − #(x < y)] / (n1·n2), exact, ties count for neither."""
    ys = np.sort(np.asarray(y, dtype=float))
    xs = np.asarray(x, dtype=float)
    greater = int(np.searchsorted(ys, xs, side="left").sum())          # y strictly below each x
    less_or_equal = int(np.searchsorted(ys, xs, side="right").sum())   # y at or below each x
    less = xs.size * ys.size - less_or_equal                            # y strictly above each x
    return (greater - less) / (xs.size * ys.size)


def mann_whitney_cliffs(x: Any, y: Any, *, alpha: float = 0.05, alternative: str = "two-sided",
                        n_boot: int = 2000, seed: int = 0) -> dict[str, Any]:
    """Mann–Whitney U with Cliff's δ, a seeded percentile-bootstrap CI for δ, the
    probability of superiority P(X > Y) + ½ P(X = Y), and the Hodges–Lehmann shift."""
    cid = f"{CHECK_ID}.mann_whitney_cliffs"
    bad = _check_common(alpha, alternative)
    if bad:
        return _result(cid, "error", bad, {}, CITE_MW)
    x, y = _clean(x), _clean(y)
    n1, n2 = int(x.size), int(y.size)
    if n1 < 1 or n2 < 1:
        return _result(cid, "error", "each sample needs at least one finite value", {"n1": n1, "n2": n2}, CITE_MW)
    res = stats.mannwhitneyu(x, y, alternative=alternative)
    u1, p = float(res.statistic), float(res.pvalue)
    delta = cliffs_delta(x, y)
    rng = np.random.default_rng(seed)
    boots = np.empty(int(n_boot))
    for b in range(int(n_boot)):
        boots[b] = cliffs_delta(rng.choice(x, n1, replace=True), rng.choice(y, n2, replace=True))
    separated = abs(delta) == 1.0                     # every x beyond every y: the bootstrap interval collapses to a point
    ci = None if separated else [float(v) for v in np.percentile(boots, [100.0 * alpha / 2.0, 100.0 * (1.0 - alpha / 2.0)])]
    approx_hl = n1 * n2 > 4_000_000
    if approx_hl:
        i = rng.integers(0, n1, 2_000_000)
        k = rng.integers(0, n2, 2_000_000)
        diffs = x[i] - y[k]
    else:
        diffs = np.subtract.outer(x, y).ravel()
    hl = float(np.median(diffs))
    warnings: list[str] = []
    if min(n1, n2) < 8:
        warnings.append("a group has fewer than 8 observations: the bootstrap interval for delta is unreliable")
    if approx_hl:
        warnings.append("Hodges-Lehmann estimate computed on 2,000,000 sampled pairs")
    details = {
        "n1": n1, "n2": n2, "U": u1, "p_value": p, "alpha": alpha, "alternative": alternative,
        "effect_size_name": "cliffs_delta", "cliffs_delta": delta, "ci_cliffs_delta": ci,
        "ci_method": "percentile_bootstrap", "n_boot": int(n_boot), "seed": int(seed),
        "probability_of_superiority": (delta + 1.0) / 2.0, "hodges_lehmann_shift": hl,
        "median_x": float(np.median(x)), "median_y": float(np.median(y)),
        "warnings": [*warnings, *([SEPARATION] * separated)],
    }
    shown = "not estimable (separation)" if ci is None else f"[{ci[0]:+.3f}, {ci[1]:+.3f}]"
    msg = (f"Mann-Whitney U = {u1:.1f}, p = {p:.3g}; Cliff's delta = {delta:+.3f} {shown}; "
           f"Hodges-Lehmann shift {hl:+.4g}")
    return _result(cid, "warn" if warnings else "pass", msg, details, CITE_MW)


__all__ = ["CHECK_ID", "ALTERNATIVES", "hedges_correction", "welch_t", "wilson_interval", "two_proportions",
           "cliffs_delta", "mann_whitney_cliffs"]
