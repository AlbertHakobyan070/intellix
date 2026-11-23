"""``stat.srm`` — sample-ratio mismatch (SRM) for an experiment's assignment counts.

A pure function over the per-arm counts: a chi-square goodness-of-fit test of the
observed allocation against the planned ratios. An SRM means the randomisation,
the exposure logging or a filter is broken, so any outcome comparison on the
same data is untrustworthy (Fabijan et al. 2019; Kohavi, Tang & Xu 2020, ch. 21).
The conventional threshold is alpha = 0.001: a p-value below it fails the check
and the cookbook routes to the owner (``on_fail: gate``); the analysis never
continues silently. Only numpy and scipy are used; nothing is read from disk.

Result dict (``docs/COOKBOOKS.md`` §6)::

    {"check_id": "stat.srm", "status": "pass|warn|fail|error", "message": str,
     "details": {...}, "citation": str}
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
from scipy import stats

CHECK_ID = "stat.srm"
DEFAULT_ALPHA = 0.001
CITATION = ("Fabijan, Gupchup, Gupta, Omhover, Qin, Vermeer & Dmitriev 2019, 'Diagnosing sample ratio mismatch "
            "in online controlled experiments', KDD; Kohavi, Tang & Xu 2020, Trustworthy Online Controlled "
            "Experiments, ch. 21")


def _result(status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": CHECK_ID, "status": status, "message": message, "details": details, "citation": CITATION}


def _as_arrays(counts: Mapping[str, int] | Sequence[int]) -> tuple[list[str], np.ndarray]:
    if hasattr(counts, "items"):                      # dict, pandas Series, Counter
        items = list(counts.items())
        labels = [str(k) for k, _ in items]
        values = np.asarray([v for _, v in items], dtype=float)
    else:
        values = np.asarray(list(counts), dtype=float)
        labels = [f"arm_{i}" for i in range(values.size)]
    return labels, values


def srm_check(counts: Mapping[str, int] | Sequence[int], expected_ratios: Sequence[float] | None = None, *,
              alpha: float = DEFAULT_ALPHA) -> dict[str, Any]:
    """Chi-square goodness of fit of ``counts`` (per arm) against ``expected_ratios``
    (default: equal allocation). ``fail`` when p < ``alpha``; ``warn`` when an expected
    count is below 5 (the chi-square approximation is unreliable there); ``error`` on
    unusable inputs, and (``ratios_need_arm_names``) when ``counts`` is a mapping and the ratios are a list
    whose entries differ."""
    labels, observed = _as_arrays(counts)
    k = int(observed.size)
    if hasattr(counts, "items") and expected_ratios is not None:
        ratios_list = list(expected_ratios)
        if any(r != ratios_list[0] for r in ratios_list):     # a mapping arrives in sorted key order: a list cannot name arms
            return _result("error", "ratios_need_arm_names", {"error": "ratios_need_arm_names", "k": k})
    if k < 2:
        return _result("error", "SRM needs at least two arms", {"k": k})
    if not np.all(np.isfinite(observed)) or np.any(observed < 0):
        return _result("error", "counts must be finite and non-negative", {"observed": observed.tolist()})
    if not 0.0 < alpha < 1.0:
        return _result("error", f"alpha must be in (0, 1), got {alpha}", {"alpha": alpha})
    total = float(observed.sum())
    if total <= 0:
        return _result("error", "no assignments recorded", {"observed": observed.tolist()})
    if expected_ratios is None:
        ratios = np.full(k, 1.0 / k)
    else:
        ratios = np.asarray(list(expected_ratios), dtype=float)
        if ratios.size != k or not np.all(np.isfinite(ratios)) or np.any(ratios <= 0):
            return _result("error", "expected_ratios must be positive, finite and one per arm",
                           {"k": k, "expected_ratios": ratios.tolist()})
        ratios = ratios / ratios.sum()
    expected = ratios * total
    chi2 = float(((observed - expected) ** 2 / expected).sum())
    dof = k - 1
    p_value = float(stats.chi2.sf(chi2, dof))
    deviation = (observed - expected) / expected
    worst = int(np.argmax(np.abs(deviation)))
    details = {
        "arms": labels,
        "observed": observed.tolist(),
        "expected": expected.tolist(),
        "planned_ratios": ratios.tolist(),
        "observed_ratios": (observed / total).tolist(),
        "chi2": chi2,
        "dof": dof,
        "p_value": p_value,
        "alpha": alpha,
        "worst_arm": labels[worst],
        "worst_relative_deviation": float(deviation[worst]),
        "min_expected_count": float(expected.min()),
    }
    if p_value < alpha:
        return _result("fail", f"sample ratio mismatch: chi2({dof}) = {chi2:.2f}, p = {p_value:.2e} < {alpha:g}; "
                               f"arm {labels[worst]} deviates {deviation[worst]:+.2%} from its planned share",
                       details)
    if expected.min() < 5:
        return _result("warn", f"no SRM detected (p = {p_value:.3f}) but an expected count is below 5, so the "
                               f"chi-square approximation is unreliable at these sizes", details)
    return _result("pass", f"no sample ratio mismatch: chi2({dof}) = {chi2:.2f}, p = {p_value:.3f}", details)


__all__ = ["CHECK_ID", "DEFAULT_ALPHA", "srm_check"]
