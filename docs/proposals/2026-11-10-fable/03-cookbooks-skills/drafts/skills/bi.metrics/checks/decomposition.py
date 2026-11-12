"""``diag.*`` — metric-change decomposition checks of the ``bi.metrics`` pack (DRAFT, not live).

Pure functions (numpy only) returning the check-result dict of ``docs/COOKBOOKS.md`` §6.

``additive_contributions(base, current)``
    For an additive metric (a sum or a count) the change is the sum of slice changes;
    returns each slice's contribution and share of the total change.
``mix_rate_decomposition(base_num, base_den, cur_num, cur_den, *, convention)``
    For a ratio metric r = Σ wᵢ rᵢ (wᵢ = denᵢ / Σ den, rᵢ = numᵢ / denᵢ) the change splits
    exactly into a rate term and a mix term. ``convention="current_weights"``:
    rate = Σ wᵢᴮ (rᵢᴮ − rᵢᴬ), mix = Σ (wᵢᴮ − wᵢᴬ) rᵢᴬ. ``"symmetric"``: the average of
    the two orderings (Kitagawa 1955), so each term is order-free.
``decomposition_sums_to_total(total_change, contributions, *, rel_tol)``
    ``diag.decomposition_sums_to_total``: ``fail`` unless Σ contributions equals the total
    within ``rel_tol`` (relative) or 1e-12 (absolute when the total is 0).
``change_vs_noise(history, change, *, min_periods)``
    ``diag.change_vs_noise``: the change in robust-z units of the historical
    period-over-period changes (median and MAD × 1.4826; Rousseeuw & Croux 1993).
    ``warn`` when fewer than ``min_periods`` past periods exist (no noise reference).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

CITATION_DECOMP = "Kitagawa 1955 JASA 50:1168; Das Gupta 1993 US Census Bureau P23-186; Bhagwan et al. 2014 NSDI (Adtributor)"
CITATION_NOISE = (
    "Montgomery 2019 Introduction to Statistical Quality Control 8th ed. ch. 5-6; Rousseeuw & Croux 1993 JASA 88:1273"
)
MAD_SCALE = 1.4826  # MAD → sigma for a normal distribution
NOISE_MIN_PERIODS = 8  # named constant; catalogue-gaps.md §4 item 5


def _result(check_id: str, status: str, message: str, details: dict[str, Any], citation: str) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message, "details": details, "citation": citation}


def _aligned(*maps: Mapping[str, float]) -> tuple[list[str], list[np.ndarray]]:
    keys = sorted(set().union(*[set(m.keys()) for m in maps]))
    return keys, [np.asarray([float(m.get(k, 0.0)) for k in keys]) for m in maps]


def additive_contributions(base: Mapping[str, float], current: Mapping[str, float]) -> dict[str, Any]:
    """Slice contributions to the change of an additive metric; missing slices count as 0."""
    keys, (b, c) = _aligned(base, current)
    delta = c - b
    total = float(delta.sum())
    share = delta / total if total != 0 else np.full(delta.size, np.nan)
    base_share = b / b.sum() if b.sum() != 0 else np.full(b.size, np.nan)
    return {
        "slices": keys,
        "base": b.tolist(),
        "current": c.tolist(),
        "contribution": delta.tolist(),
        "share_of_change": share.tolist(),
        "base_share": base_share.tolist(),
        "surprise": (share - base_share).tolist(),
        "total_change": total,
    }


def mix_rate_decomposition(
    base_num: Mapping[str, float],
    base_den: Mapping[str, float],
    cur_num: Mapping[str, float],
    cur_den: Mapping[str, float],
    *,
    convention: str = "current_weights",
) -> dict[str, Any]:
    """Exact two-term decomposition of a ratio metric's change into rate and mix effects."""
    keys, (bn, bd, cn, cd) = _aligned(base_num, base_den, cur_num, cur_den)
    if bd.sum() <= 0 or cd.sum() <= 0:
        raise ValueError("denominators must have a positive total in both periods")
    with np.errstate(divide="ignore", invalid="ignore"):
        rb = np.where(bd > 0, bn / bd, 0.0)
        rc = np.where(cd > 0, cn / cd, 0.0)
    wb, wc = bd / bd.sum(), cd / cd.sum()
    total = float(cn.sum() / cd.sum() - bn.sum() / bd.sum())
    rate_cur, mix_base = wc * (rc - rb), (wc - wb) * rb  # ordering 1
    rate_base, mix_cur = wb * (rc - rb), (wc - wb) * rc  # ordering 2
    if convention == "current_weights":
        rate, mix = rate_cur, mix_base
    elif convention == "symmetric":
        rate, mix = (rate_cur + rate_base) / 2, (mix_base + mix_cur) / 2
    else:
        raise ValueError(f"unknown convention {convention!r}")
    return {
        "slices": keys,
        "convention": convention,
        "rate_base": rb.tolist(),
        "rate_current": rc.tolist(),
        "weight_base": wb.tolist(),
        "weight_current": wc.tolist(),
        "rate_effect": rate.tolist(),
        "mix_effect": mix.tolist(),
        "rate_effect_total": float(rate.sum()),
        "mix_effect_total": float(mix.sum()),
        "total_change": total,
    }


def decomposition_sums_to_total(total_change: float, contributions: Sequence[float], *, rel_tol: float = 1e-9) -> dict[str, Any]:
    check_id = "diag.decomposition_sums_to_total"
    c = np.asarray(list(contributions), dtype=float)
    if c.size == 0 or not np.all(np.isfinite(c)) or not np.isfinite(total_change):
        return _result(check_id, "error", "contributions and the total must be finite and non-empty", {}, CITATION_DECOMP)
    s = float(c.sum())
    gap = abs(s - total_change)
    tol = max(rel_tol * abs(total_change), 1e-12)
    details = {
        "total_change": float(total_change),
        "sum_of_contributions": s,
        "gap": gap,
        "tolerance": tol,
        "n_slices": int(c.size),
    }
    if gap > tol:
        return _result(
            check_id,
            "fail",
            f"contributions sum to {s:.6g}, the total change is {total_change:.6g} (gap {gap:.3g}); "
            f"the decomposition is not exact: slices missing or double counted",
            details,
            CITATION_DECOMP,
        )
    return _result(
        check_id, "pass", f"{c.size} slice contributions sum to the total change {total_change:.6g}", details, CITATION_DECOMP
    )


def change_vs_noise(history: Sequence[float], change: float, *, min_periods: int = NOISE_MIN_PERIODS) -> dict[str, Any]:
    """The observed change in robust-z units of the historical period-over-period changes."""
    check_id = "diag.change_vs_noise"
    h = np.asarray(list(history), dtype=float)
    if not np.isfinite(change) or not np.all(np.isfinite(h)):
        return _result(check_id, "error", "history and change must be finite", {}, CITATION_NOISE)
    diffs = np.diff(h)
    if diffs.size < min_periods:
        return _result(
            check_id,
            "warn",
            f"only {diffs.size} past period-over-period changes (need {min_periods}); "
            f"no noise reference, the memo carries the banner",
            {"n_history_changes": int(diffs.size), "min_periods": min_periods, "robust_z": None},
            CITATION_NOISE,
        )
    med = float(np.median(diffs))
    mad = float(np.median(np.abs(diffs - med))) * MAD_SCALE
    if mad == 0:
        return _result(
            check_id,
            "warn",
            "historical changes have zero spread; the robust z is undefined",
            {"n_history_changes": int(diffs.size), "median_change": med, "mad_scaled": 0.0, "robust_z": None},
            CITATION_NOISE,
        )
    z = (float(change) - med) / mad
    details = {
        "n_history_changes": int(diffs.size),
        "median_change": med,
        "mad_scaled": mad,
        "robust_z": z,
        "beyond_3": bool(abs(z) > 3),
    }
    return _result(
        check_id,
        "pass",
        f"the change is {z:+.2f} robust-z units from the usual period-over-period change "
        f"({'beyond' if abs(z) > 3 else 'within'} 3)",
        details,
        CITATION_NOISE,
    )


__all__ = [
    "MAD_SCALE",
    "NOISE_MIN_PERIODS",
    "additive_contributions",
    "change_vs_noise",
    "decomposition_sums_to_total",
    "mix_rate_decomposition",
]
