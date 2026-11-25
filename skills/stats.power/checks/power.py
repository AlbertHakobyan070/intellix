"""``stat.power_reported`` and the minimum detectable effect (MDE) at the achieved n.

Power in a finished analysis is stated as the MDE: the smallest true effect the sample would have detected with the target
power (the plan's registered ``target_power``, which ``power_reported`` binds) at the achieved n and the planned alpha (in an
experiment family of m metrics under Holm, the primary's threshold alpha / m). Observed or post-hoc power, computed from the
estimate, is a monotone function of the p-value and adds nothing (Hoenig & Heisey 2001, Am Stat 55:19), so ``power_reported``
fails a result that carries it. Pure functions over numbers: numpy and scipy only, no I/O.

Each ``mde_*`` returns ``{"value", "scale", "alpha", "power", "n", ["approximation"]}``; ``value`` is on the named scale.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable, Mapping
from typing import Any

from scipy import optimize, stats

RANK_ARE = 3 / math.pi  # Pitman efficiency of the Wilcoxon / Mann-Whitney family against t under normality (Lehmann 1975)


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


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


def power_reported(result: Mapping[str, Any], alpha: float, power: float) -> dict[str, Any]:
    """Pass when ``result["mde"]`` has a scale, alpha, power and n, its ``power`` is the registered target power ``power``
    (within 1e-9), its ``alpha`` is the primary's Holm threshold ``alpha / m`` (m = the length of ``result["family"]``, 1
    without a family: Holm's first step tests the smallest p at alpha / m, Holm 1979), and its ``value`` is finite (or null
    with an ``approximation`` starting ``not computed for <method_used>``: the default row computes no MDE), and the result
    carries no observed power; a run that ran no test passes."""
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
    family = result.get("family")
    want = alpha / (len(family) if isinstance(family, list) and family else 1)
    if not missing and not (isinstance(mde["alpha"], (int, float)) and abs(mde["alpha"] - want) < 1e-9):
        missing = [f"alpha (the primary's Holm threshold is {want:g})"]
    if not missing and not (_number(mde["power"]) and abs(mde["power"] - power) < 1e-9):
        missing = [f"power (the registered target power is {power:g})"]
    return out(
        "fail" if missing else "pass",
        f"mde missing or incomplete: {', '.join(missing)}" if missing else "the MDE at the achieved n is stated",
        {"missing": missing},
    )


_SIDED = ("two", "one_greater", "one_less")


def column_alias(name: str) -> str:
    """``data_policy.column_alias`` restated (the kernel cannot import ``ds_agents``): ``col_`` and the first 8 hex digits of
    the UTF-8 name's SHA-256. A test that imports both pins them equal (M5b Revision 16 addendum A, B1)."""
    return "col_" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]


def _n_control(
    kind: str, p1: float | None, sd: float | None, mde: float, alpha: float, power: float, sided: str, ratio: float, m: int
) -> int:
    """The control arm's n of ``power_recomputed`` step 3 over validated inputs (``p1`` for ``binary``, ``sd`` for
    ``continuous``). v2 calls it at ratio 1 only (addendum A3); the ``/ratio`` terms wait for M5b §13 item 9."""
    if kind == "binary":
        p2 = p1 - mde if sided == "one_less" else p1 + mde
        v = p1 * (1 - p1) + p2 * (1 - p2) / ratio
    else:
        v = sd * sd * (1 + 1 / ratio)
    s = 2 if sided == "two" else 1
    return math.ceil((stats.norm.ppf(1 - alpha / (s * m)) + stats.norm.ppf(power)) ** 2 * v / (mde * mde))


def power_recomputed(
    spec: Any, *, guardrails: Any, metric_type: Any, alpha: Any, power: Any, sided: Any, mde: Any, baseline_rate: Any, sd: Any,
    planned_ratios: Any, daily_units: Any, tolerance: float = 0.02,
) -> dict[str, Any]:
    """``stat.power_recomputed`` (M5b Revision 13 C4 and its addendum A3, Revision 16 and its addendum A): the registered design
    is the compiled params (the keyword args); the spec is the executor's copy. In order:
    1. ``guardrails`` not a list (or tuple) of distinct names is ``error`` (``family_invalid``); ``planned_ratios`` that is not
       null and not a list (or tuple) of two positive finite numbers is ``error`` (``spec_invalid``, reason ``planned_ratios``:
       v2 has two arms), and one whose two entries differ is ``error`` (``ratios_need_arm_names``, as ``stat.srm``: a list
       cannot name arms, so a v2 design is an equal allocation); ``daily_units`` that is not a positive finite number is
       ``error`` (``spec_invalid``, reason ``daily_units``); ``metric_type`` other than ``binary`` or ``continuous``, a binary
       design with ``sd`` set, or a continuous one with ``baseline_rate`` set (or without ``sd``) is ``error``
       (``spec_invalid``, reason ``metric_type``: the registered metric type, never ``sd``, picks the formula); a spec that is
       not an object, or a spec ``guardrails`` that is not a list of names, is ``error`` (``spec_invalid``). A spec guardrail
       equal to ``column_alias(g)`` of a registered guardrail ``g`` is read as ``g``, under every policy (a ``redacted``
       design step is shown, and writes, the alias); any other name is compared as written.
    2. ``fail`` (``spec_disagrees_with_params``, the fields in ``details.fields`` and their registered values in the message and
       in ``details.registered``) when the spec's ``alpha``, ``power``, ``sided``, ``mde`` or ``daily_units`` differs from its
       arg (numbers by more than 1e-12; a spec without ``daily_units`` differs), the spec's ``ratio`` differs from 1 by more
       than 1e-12, ``set(spec.guardrails or [])`` (aliases mapped back) is not ``set(guardrails)``, the spec's
       ``metric_type`` is not ``metric_type``, or (continuous) ``spec.sd`` differs from ``sd`` / (binary)
       ``spec.baseline_rate`` differs from ``baseline_rate``. The design step is shown these bound args in its contract's
       ``# Design params`` section; the registered values in this message reach only a ``local_only`` executor (a pack
       check's message is fixed text under ``cloud_ok`` and ``redacted``).
    3. Recompute the control arm's n and pass when the spec's ``n_per_arm`` is within ``tolerance`` (relative) of it.
       n = (z_{1-alpha/(s m)} + z_power)^2 * V / mde^2 with s = 2 for ``two`` and 1 otherwise, and m = 1 + len(guardrails):
       alpha / m is the primary's Holm threshold when it carries the effect and the guardrails are null (Holm 1979);
       V = p1(1-p1) + p2(1-p2)/ratio with p2 = baseline_rate - mde for ``one_less`` and + mde otherwise (binary), or
       sd^2 (1 + 1/ratio) (continuous); ``ratio`` is treatment n over control n. A missing or invalid field is ``error``
       (``spec_invalid``), and ``n_total`` must be n_per_arm x (1 + ratio); ``sd`` 0 compiles (ParamSpec has no exclusive
       minimum) and is refused here (``spec_invalid``, reason ``sd``).
    4. ``fail`` when the spec's ``duration_days`` is not 7 ceil(n_total / (7 daily_units)): the required n_total (n_per_arm x
       (1 + ratio), not the reported one, which step 3 accepts within the tolerance) at ``daily_units`` new units a day (all
       arms together), rounded up to whole weeks (``details.duration_days_expected``)."""
    cid = "stat.power_recomputed"
    cite = "Kohavi, Tang & Xu 2020 ch. 17; Chow, Shao & Wang 2008 Sample Size Calculations in Clinical Research sec. 4.2"

    def out(status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
        return {"check_id": cid, "status": status, "message": message[:300], "details": details, "citation": cite}

    def num(key: str) -> float | None:
        v = spec.get(key) if isinstance(spec, Mapping) else None
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None

    def differs(key: str, want: Any) -> bool:
        got = spec.get(key)
        if _number(got) and _number(want):
            return abs(float(got) - float(want)) > 1e-12
        return got != want

    bad = lambda why: out("error", "spec_invalid", {"error": "spec_invalid", "reason": why})  # noqa: E731
    named = isinstance(guardrails, (list, tuple)) and all(isinstance(g, str) for g in guardrails)
    if not named or len(set(guardrails)) != len(guardrails):
        return out("error", "family_invalid", {"error": "family_invalid"})
    if planned_ratios is not None:
        two = isinstance(planned_ratios, (list, tuple)) and len(planned_ratios) == 2
        if not two or not all(_number(r) and math.isfinite(r) and r > 0 for r in planned_ratios):
            return bad("planned_ratios")
        if planned_ratios[0] != planned_ratios[1]:
            return out("error", "ratios_need_arm_names", {"error": "ratios_need_arm_names"})
    if not (_number(daily_units) and math.isfinite(daily_units) and daily_units > 0):
        return bad("daily_units")
    continuous = metric_type == "continuous"
    if metric_type not in ("binary", "continuous") or (sd is not None) != continuous or (
            continuous and baseline_rate is not None):
        return bad("metric_type")
    if not isinstance(spec, Mapping):
        return bad("spec")
    guards = spec.get("guardrails") or []
    if not isinstance(guards, list) or not all(isinstance(g, str) for g in guards):
        return bad("guardrails")
    aliases = {column_alias(g): g for g in guardrails}
    guards = [aliases.get(g, g) for g in guards]                       # a redacted design writes a guardrail as its alias
    reg = {"alpha": alpha, "power": power, "sided": sided, "mde": mde, "daily_units": daily_units, "ratio": 1,
           "guardrails": sorted(guardrails), "metric_type": metric_type, "sd": sd,
           "baseline_rate": baseline_rate}
    fields = [k for k in ("alpha", "power", "sided", "mde", "daily_units") if differs(k, reg[k])]
    if _number(spec.get("ratio")) and differs("ratio", 1):                # a missing ratio stays spec_invalid (step 3)
        fields.append("ratio")
    if set(guards) != set(guardrails):
        fields.append("guardrails")
    if spec.get("metric_type") != metric_type:
        fields.append("metric_type")
    elif continuous and differs("sd", sd):
        fields.append("sd")
    elif not continuous and differs("baseline_rate", baseline_rate):
        fields.append("baseline_rate")
    if fields:
        shown = ", ".join(f"{k} (registered {reg[k]!r})" for k in fields)
        details = {"fields": fields, "registered": {k: reg[k] for k in fields}}
        return out("fail", f"spec_disagrees_with_params: {shown}", details)
    kind = metric_type
    mde, alpha, power, ratio, n_spec = (num(k) for k in ("mde", "alpha", "power", "ratio", "n_per_arm"))
    if kind not in ("binary", "continuous") or spec.get("sided") not in _SIDED:
        return bad("metric_type or sided")
    m = 1 + len(guardrails)
    if None in (mde, alpha, power, ratio, n_spec) or mde <= 0 or ratio <= 0 or n_spec <= 0 or not 0 < alpha < power < 1:
        return bad("mde, alpha, power, ratio or n_per_arm")
    p1 = num("baseline_rate")
    if kind == "binary":
        if p1 is None:
            return bad("baseline_rate")
        p2 = p1 - mde if spec["sided"] == "one_less" else p1 + mde
        if not 0 < p1 < 1 or not 0 < p2 < 1:
            return bad("baseline_rate")
    else:
        sd = num("sd")
        if sd is None or sd <= 0:
            return bad("sd")
    n = _n_control(kind, p1, sd, mde, alpha, power, spec["sided"], ratio, m)
    rel = abs(n_spec - n) / n
    details = {"n_control": n, "n_per_arm": n_spec, "relative_difference": rel, "tolerance": tolerance, "family_size": m}
    n_total = num("n_total")
    n_total_expected = n_spec * (1 + ratio)
    details["n_total_expected"] = n_total_expected
    if n_total is None or abs(n_total - n_total_expected) > 1 + tolerance * n_total_expected:
        return out("fail", f"n_total {n_total if n_total is None else format(n_total, 'g')} is not n_per_arm x (1 + ratio) = "
                           f"{n_total_expected:g}", details)
    if rel > tolerance:
        return out("fail", f"n per arm {n_spec:g} differs from the recomputed {n} by {rel:.1%} (tolerance {tolerance:.0%})",
                   details)
    days = 7 * math.ceil(n_total_expected / (7 * daily_units))
    details["duration_days_expected"] = days
    if num("duration_days") != days:
        return out("fail", f"duration_days {spec.get('duration_days')!r} is not n_total {n_total_expected:g} at "
                           f"{daily_units:g} units a day rounded up to whole weeks = {days}", details)
    return out("pass", f"n per arm {n_spec:g} is within {tolerance:.0%} of the recomputed {n}; {days} days", details)
