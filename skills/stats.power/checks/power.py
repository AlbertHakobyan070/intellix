"""``stat.power_reported`` and the minimum detectable effect (MDE) at the achieved n.

Power in a finished analysis is stated as the MDE: the smallest true effect the sample would have detected with the target
power (default 0.8) at the achieved n and the planned alpha. Observed or post-hoc power, computed from the estimate, is a
monotone function of the p-value and adds nothing (Hoenig & Heisey 2001, Am Stat 55:19), so ``power_reported`` fails a result
that carries it. Pure functions over numbers: numpy and scipy only, no I/O.

Each ``mde_*`` returns ``{"value", "scale", "alpha", "power", "n", ["approximation"]}``; ``value`` is on the named scale.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any

from scipy import optimize, stats

RANK_ARE = 3 / math.pi  # Pitman efficiency of the Wilcoxon / Mann-Whitney family against t under normality (Lehmann 1975)


def _check(alpha: float, power: float) -> None:
    if not 0 < alpha < 1:
        raise ValueError(f"alpha {alpha} is not in (0, 1)")
    if not alpha < power < 1:
        raise ValueError(f"power {power} must lie in (alpha, 1)")


def _solve(power_of: Callable[[float], float], target: float, hi: float) -> float:
    """The smallest effect whose power reaches ``target``; ``power_of`` is increasing in the effect."""
    return float(optimize.brentq(lambda e: power_of(e) - target, 1e-9, hi, xtol=1e-12))


def _t_power(ncp: float, df: float, alpha: float) -> float:
    crit = stats.t.ppf(1 - alpha / 2, df)
    left = stats.nct.cdf(-crit, df, ncp)
    # scipy's nct.cdf returns nan deep in the wrong tail (checked at ncp 20 to 28, df 78); the mass there is below 1e-100
    return float(stats.nct.sf(crit, df, ncp) + (0.0 if math.isnan(left) else left))


def _out(
    value: float, scale: str, alpha: float, power: float, n: dict[str, int], approximation: str | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {"value": value, "scale": scale, "alpha": alpha, "power": power, "n": n}
    if approximation:
        out["approximation"] = approximation
    return out


def mde_two_sample_t(n1: int, n2: int, *, alpha: float = 0.05, power: float = 0.8, rank_based: bool = False) -> dict[str, Any]:
    """Two-sided two-sample t test: the MDE in pooled-SD units (Cohen's d), by the noncentral t. ``rank_based`` marks a rank
    test (Brunner-Munzel, Mann-Whitney): its MDE is the t one divided by sqrt(3/pi), the Pitman efficiency under normality,
    an approximation (the efficiency is at least 0.864 under any shape, Hodges & Lehmann 1956)."""
    _check(alpha, power)
    if min(n1, n2) < 2:
        raise ValueError("each arm needs at least 2 observations")
    df, scale = n1 + n2 - 2, math.sqrt(n1 * n2 / (n1 + n2))
    d = _solve(lambda e: _t_power(e * scale, df, alpha), power, 50.0)
    if rank_based:
        return _out(
            d / math.sqrt(RANK_ARE),
            "sd_units",
            alpha,
            power,
            {"n1": n1, "n2": n2},
            "rank test: the t-test MDE over sqrt(3/pi), the Pitman efficiency under normality (Lehmann 1975)",
        )
    return _out(d, "sd_units", alpha, power, {"n1": n1, "n2": n2})


def mde_paired_t(n_pairs: int, *, alpha: float = 0.05, power: float = 0.8, rank_based: bool = False) -> dict[str, Any]:
    """Paired design: the MDE in SD units of the within-pair differences (d_z), by the noncentral t on ``n_pairs - 1`` df.
    ``rank_based`` as in ``mde_two_sample_t`` (signed-rank; the sign test is less efficient still, 2/pi, so its MDE is larger)."""
    _check(alpha, power)
    if n_pairs < 2:
        raise ValueError("at least 2 pairs")
    d = _solve(lambda e: _t_power(e * math.sqrt(n_pairs), n_pairs - 1, alpha), power, 50.0)
    if rank_based:
        return _out(
            d / math.sqrt(RANK_ARE),
            "sd_units_of_differences",
            alpha,
            power,
            {"pairs": n_pairs},
            "rank test: the t-test MDE over sqrt(3/pi) (signed-rank); the sign test needs more, over sqrt(2/pi) (Lehmann 1975)",
        )
    return _out(d, "sd_units_of_differences", alpha, power, {"pairs": n_pairs})


def mde_two_proportions(n1: int, n2: int, *, p0: float, alpha: float = 0.05, power: float = 0.8) -> dict[str, Any]:
    """Two-sided two-proportion z test with unpooled variance: the smallest risk difference above the baseline rate ``p0``
    (the control arm's rate; take it from the pre-registration, or the pooled rate before the lock). Normal approximation."""
    _check(alpha, power)
    if not 0 < p0 < 1 or min(n1, n2) < 1:
        raise ValueError("p0 must be in (0, 1) and each arm needs observations")
    za, zb = stats.norm.ppf(1 - alpha / 2), stats.norm.ppf(power)
    hi = 1 - p0 - 1e-9
    d = _solve(lambda e: e / math.sqrt(p0 * (1 - p0) / n1 + (p0 + e) * (1 - p0 - e) / n2), za + zb, hi)
    return _out(d, "risk_difference", alpha, power, {"n1": n1, "n2": n2}, f"normal approximation at baseline {p0}")


def mde_rate_ratio(total1: int, total2: int, *, alpha: float = 0.05, power: float = 0.8) -> dict[str, Any]:
    """Two-sided Wald test of a Poisson rate ratio with equal exposure per row: log(RR) has variance 1/total1 + 1/total2, so
    the MDE is exp((z_a + z_b) * sqrt(1/total1 + 1/total2)); totals are each arm's summed counts. Overdispersion inflates it."""
    _check(alpha, power)
    if min(total1, total2) < 1:
        raise ValueError("each arm needs a positive total count")
    z = stats.norm.ppf(1 - alpha / 2) + stats.norm.ppf(power)
    return _out(
        math.exp(z * math.sqrt(1 / total1 + 1 / total2)),
        "rate_ratio",
        alpha,
        power,
        {"total1": total1, "total2": total2},
        "Poisson normal approximation; overdispersion widens it",
    )


def power_reported(result: Mapping[str, Any], alpha: float) -> dict[str, Any]:
    """Pass when ``result["mde"]`` has a scale, alpha, power and n, its ``alpha`` is the plan's ``alpha``, and its ``value`` is
    finite (or null with an ``approximation`` starting ``not computed for <method_used>``: the default row computes no MDE),
    and the result carries no observed power; a run that ran no test passes."""
    cid, cite = "stat.power_reported", "Hoenig & Heisey 2001 Am Stat 55:19; Goodman & Berlin 1994 Ann Intern Med 121:200"

    def out(status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
        return {"check_id": cid, "status": status, "message": message, "details": details, "citation": cite}

    if not isinstance(result, Mapping):
        return out("error", "result.json is not an object", {})
    fallacy = [k for k in result if k in ("observed_power", "post_hoc_power", "posthoc_power", "achieved_power")]
    if fallacy:
        return out("fail", f"{', '.join(fallacy)} is the post-hoc power fallacy: state the MDE", {"keys": fallacy})
    if result.get("method_used") == "none":
        return out("pass", "no test ran, so no power is owed", {})
    mde = result.get("mde")
    need = ("value", "scale", "alpha", "power", "n")
    if not isinstance(mde, Mapping):
        return out("fail", f"mde missing or incomplete: {', '.join(need)}", {"missing": list(need)})
    missing = [k for k in need if k not in mde]
    value = mde.get("value")
    declared = value is None and str(mde.get("approximation", "")).startswith(f"not computed for {result.get('method_used')}")
    finite = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if not missing and not declared and not finite:
        missing = ["value"]
    if not missing and not (isinstance(mde["alpha"], (int, float)) and abs(mde["alpha"] - alpha) < 1e-9):
        missing = [f"alpha (the plan's is {alpha})"]
    return out(
        "fail" if missing else "pass",
        f"mde missing or incomplete: {', '.join(missing)}" if missing else "the MDE at the achieved n is stated",
        {"missing": missing},
    )
