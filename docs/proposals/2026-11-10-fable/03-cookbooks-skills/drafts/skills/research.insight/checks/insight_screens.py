"""``insight.*`` — deterministic screens of the ``research.insight`` pack (DRAFT, not live).

Pure functions over arrays and dicts (numpy + scipy only; no I/O, no network, no LLM),
each returning the check-result dict of ``docs/COOKBOOKS.md`` §6::

    {"check_id": "insight.<name>", "status": "pass|warn|fail|error", "message": str,
     "details": {...}, "citation": str}

The screens exist so that a candidate insight harvested from results is tested
against the standard alternative explanations *by computation*, never by a
sentence the agent wrote. Each function is the reference formula a methodologist
reviews (see ``catalogue-gaps.md`` §4 items 1–3, 7).

``multiplicity_over_candidates(p_values, claimed_ids, *, method, alpha)``
    Adjusts every candidate's p-value over the whole set examined (Holm 1979 for
    family-wise control, Benjamini & Hochberg 1995 for FDR control) and fails when
    a candidate *claimed* to survive chance has an adjusted p above ``alpha``.
``simpson_screen(aggregate_effect, stratum_effects, stratum_weights, *, attenuation_warn)``
    Compares the aggregate effect with the weight-averaged within-stratum effect:
    ``warn`` on a sign reversal or an attenuation beyond ``attenuation_warn``
    (Simpson 1951).
``rtm_screen(pre, post, selected, *, direction)``
    Regression-to-the-mean screen for a before–after claim on units selected for
    being extreme. Under equal pre/post variances, E[post | selected] − μ =
    ρ·(mean_pre_selected − μ), so the expected change with no intervention is
    (ρ − 1)·(mean_pre_selected − μ) (Barnett, van der Pols & Dobson 2005). ``warn``
    when the observed change does not exceed the expected regression by more than
    ``z_margin`` standard errors of the selected group's mean change.
``practical_threshold(ci_low, ci_high, threshold, *, claim)``
    For an effect claim: ``pass`` when the interval lies beyond the threshold on the
    claimed side; for a null claim: ``pass`` when the interval lies inside
    [−threshold, threshold] (equivalence, Lakens 2017).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

CITATION_MULT = "Holm 1979 Scand J Stat 6:65; Benjamini & Hochberg 1995 JRSS-B 57:289; Gelman & Loken 2014 Am Sci 102:460"
CITATION_SIMPSON = "Simpson 1951 JRSS-B 13:238; Hernan & Robins 2020 Causal Inference: What If ch. 7"
CITATION_RTM = (
    "Barnett, van der Pols & Dobson 2005 Int J Epidemiol 34:215; Galton 1886 J Anthropol Inst 15:246; "
    "Bland & Altman 1994 BMJ 308:1499"
)
CITATION_PRACTICAL = "Lakens 2017 Soc Psychol Personal Sci 8:355; Altman & Bland 1995 BMJ 311:485"

SIMPSON_ATTENUATION_WARN = 0.5  # a named constant the methodologist confirms (catalogue-gaps.md §4 item 3)


def _result(check_id: str, status: str, message: str, details: dict[str, Any], citation: str) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message, "details": details, "citation": citation}


# --- multiplicity ---------------------------------------------------------------------------


def holm_adjust(p: np.ndarray) -> np.ndarray:
    """Holm step-down adjusted p-values (monotone, capped at 1)."""
    m = p.size
    order = np.argsort(p)
    adj = np.empty(m)
    running = 0.0
    for rank, idx in enumerate(order):
        val = min(1.0, (m - rank) * p[idx])
        running = max(running, val)
        adj[idx] = running
    return adj


def bh_adjust(p: np.ndarray) -> np.ndarray:
    """Benjamini–Hochberg adjusted p-values (q-values; monotone, capped at 1)."""
    m = p.size
    order = np.argsort(p)
    ranked = p[order] * m / np.arange(1, m + 1)
    # enforce monotonicity from the largest rank down
    ranked = np.minimum.accumulate(ranked[::-1])[::-1]
    adj = np.empty(m)
    adj[order] = np.minimum(1.0, ranked)
    return adj


def multiplicity_over_candidates(
    p_values: Mapping[str, float], claimed_ids: Sequence[str], *, method: str = "benjamini_hochberg", alpha: float = 0.05
) -> dict[str, Any]:
    """``fail`` when a candidate in ``claimed_ids`` (claimed to survive chance) has an
    adjusted p-value above ``alpha`` after adjusting over *every* candidate examined."""
    check_id = "insight.multiplicity_disclosed"
    if not p_values:
        return _result(check_id, "error", "no candidate p-values", {}, CITATION_MULT)
    ids = list(p_values.keys())
    p = np.asarray([p_values[k] for k in ids], dtype=float)
    if not np.all(np.isfinite(p)) or np.any(p < 0) or np.any(p > 1):
        return _result(check_id, "error", "p-values must be finite and in [0, 1]", {"p_values": p.tolist()}, CITATION_MULT)
    if not 0.0 < alpha < 1.0:
        return _result(check_id, "error", f"alpha must be in (0, 1), got {alpha}", {"alpha": alpha}, CITATION_MULT)
    if method == "holm":
        adj = holm_adjust(p)
    elif method == "benjamini_hochberg":
        adj = bh_adjust(p)
    else:
        return _result(check_id, "error", f"unknown method {method!r}", {"method": method}, CITATION_MULT)
    adjusted = dict(zip(ids, adj.tolist(), strict=True))
    unknown = [c for c in claimed_ids if c not in adjusted]
    if unknown:
        return _result(check_id, "error", f"claimed ids not among the candidates: {unknown}", {"unknown": unknown}, CITATION_MULT)
    failing = [c for c in claimed_ids if adjusted[c] > alpha]
    details = {
        "method": method,
        "alpha": alpha,
        "n_examined": len(ids),
        "n_claimed": len(claimed_ids),
        "adjusted_p": adjusted,
        "claimed_failing": failing,
        "survivors": [k for k in ids if adjusted[k] <= alpha],
    }
    if failing:
        return _result(
            check_id,
            "fail",
            f"{len(failing)} of {len(claimed_ids)} claimed candidates do not survive {method} "
            f"over {len(ids)} examined (alpha {alpha:g}): {failing}",
            details,
            CITATION_MULT,
        )
    return _result(
        check_id, "pass", f"every claimed candidate survives {method} over {len(ids)} examined", details, CITATION_MULT
    )


# --- Simpson ----------------------------------------------------------------------------------


def simpson_screen(
    aggregate_effect: float,
    stratum_effects: Sequence[float],
    stratum_weights: Sequence[float],
    *,
    attenuation_warn: float = SIMPSON_ATTENUATION_WARN,
) -> dict[str, Any]:
    """``warn`` when the weight-averaged within-stratum effect has the opposite sign to the
    aggregate, or is attenuated by more than ``attenuation_warn`` of the aggregate."""
    check_id = "insight.simpson_screen"
    eff = np.asarray(list(stratum_effects), dtype=float)
    w = np.asarray(list(stratum_weights), dtype=float)
    if eff.size < 2 or eff.size != w.size:
        return _result(check_id, "error", "need at least two strata with one weight each", {"k": int(eff.size)}, CITATION_SIMPSON)
    if not np.all(np.isfinite(eff)) or not np.all(np.isfinite(w)) or np.any(w < 0) or w.sum() <= 0:
        return _result(
            check_id,
            "error",
            "effects must be finite and weights non-negative with a positive sum",
            {"effects": eff.tolist(), "weights": w.tolist()},
            CITATION_SIMPSON,
        )
    if not np.isfinite(aggregate_effect):
        return _result(check_id, "error", "aggregate effect must be finite", {}, CITATION_SIMPSON)
    w = w / w.sum()
    within = float((w * eff).sum())
    agg = float(aggregate_effect)
    reversal = agg != 0 and within != 0 and np.sign(agg) != np.sign(within)
    attenuation = None if agg == 0 else 1.0 - within / agg
    details = {
        "aggregate_effect": agg,
        "within_stratum_effect": within,
        "stratum_effects": eff.tolist(),
        "stratum_weights": w.tolist(),
        "reversal": bool(reversal),
        "attenuation": attenuation,
        "attenuation_warn": attenuation_warn,
        "n_strata_opposite_sign": int((np.sign(eff) == -np.sign(agg)).sum()) if agg else 0,
    }
    if reversal:
        return _result(
            check_id,
            "warn",
            f"Simpson reversal: aggregate {agg:+.4g}, within-stratum {within:+.4g}; the stratified estimate must be reported",
            details,
            CITATION_SIMPSON,
        )
    if attenuation is not None and attenuation > attenuation_warn:
        return _result(
            check_id,
            "warn",
            f"the within-stratum effect ({within:+.4g}) is {attenuation:.0%} smaller than the "
            f"aggregate ({agg:+.4g}); composition explains most of it",
            details,
            CITATION_SIMPSON,
        )
    return _result(
        check_id,
        "pass",
        f"aggregate {agg:+.4g} and within-stratum {within:+.4g} agree in sign and size",
        details,
        CITATION_SIMPSON,
    )


# --- regression to the mean -------------------------------------------------------------------


def rtm_screen(
    pre: Sequence[float], post: Sequence[float], selected: Sequence[bool], *, direction: str = "auto", z_margin: float = 2.0
) -> dict[str, Any]:
    """Regression-to-the-mean screen for a before–after change on a selected subgroup.

    ``pre`` and ``post`` are the measurements of *all* units (the population the selection
    was made from); ``selected`` marks the units whose change is claimed. The expected
    change under no intervention is ``(rho - 1) * (mean_pre_selected - mean_pre_all)`` with
    ``rho`` the pre/post correlation over all units (equal-variance simplification, Barnett
    et al. 2005). ``warn`` when the observed change on the selected units does not exceed
    the expected regression in the claimed direction by more than ``z_margin`` standard
    errors of the selected group's mean change."""
    check_id = "insight.rtm_screen"
    x = np.asarray(list(pre), dtype=float)
    y = np.asarray(list(post), dtype=float)
    s = np.asarray(list(selected), dtype=bool)
    if x.size != y.size or x.size != s.size or x.size < 10:
        return _result(
            check_id, "error", "pre, post and selected must align and hold at least 10 units", {"n": int(x.size)}, CITATION_RTM
        )
    if not (np.all(np.isfinite(x)) and np.all(np.isfinite(y))):
        return _result(check_id, "error", "pre and post must be finite", {}, CITATION_RTM)
    n_sel = int(s.sum())
    if n_sel < 2 or n_sel == x.size:
        return _result(
            check_id,
            "error",
            "the selected group must be a proper subset with at least 2 units",
            {"n_selected": n_sel},
            CITATION_RTM,
        )
    if np.std(x) == 0 or np.std(y) == 0:
        return _result(check_id, "error", "pre or post has no variance", {}, CITATION_RTM)
    rho = float(np.corrcoef(x, y)[0, 1])
    mu = float(x.mean())
    pre_sel = float(x[s].mean())
    post_sel = float(y[s].mean())
    observed = post_sel - pre_sel
    expected = (rho - 1.0) * (pre_sel - mu)
    if direction == "auto":
        direction = "decrease" if pre_sel > mu else "increase"
    sign = -1.0 if direction == "decrease" else 1.0
    beyond = sign * (observed - expected)
    # the excess over the expected regression must clear the noise of the selected group's mean change:
    # under no intervention ``beyond`` is centred on zero, so a bare ``beyond > 0`` would be a coin flip
    se_change = float(np.std(y[s] - x[s], ddof=1) / np.sqrt(n_sel))
    details = {
        "rho_pre_post": rho,
        "mean_pre_all": mu,
        "mean_pre_selected": pre_sel,
        "mean_post_selected": post_sel,
        "observed_change": observed,
        "expected_change_under_rtm": expected,
        "change_beyond_rtm": float(beyond),
        "se_change_selected": se_change,
        "z_beyond_rtm": float(beyond / se_change) if se_change > 0 else None,
        "direction": direction,
        "n_selected": n_sel,
        "n_all": int(x.size),
        "assumption": "equal pre/post variances; selection on the pre measurement only",
    }
    if beyond <= z_margin * se_change:
        return _result(
            check_id,
            "warn",
            f"the selected group's change ({observed:+.4g}) does not exceed the regression to the mean "
            f"expected with no intervention ({expected:+.4g}, rho {rho:.2f}) by more than "
            f"{z_margin:g} standard errors ({se_change:.3g})",
            details,
            CITATION_RTM,
        )
    return _result(
        check_id,
        "pass",
        f"the change ({observed:+.4g}) exceeds the expected regression to the mean ({expected:+.4g}) "
        f"by {beyond:.4g} ({beyond / se_change:.1f} standard errors); a control-group comparison is "
        f"still required for a causal reading",
        details,
        CITATION_RTM,
    )


# --- practical threshold --------------------------------------------------------------------


def practical_threshold(ci_low: float, ci_high: float, threshold: float, *, claim: str = "effect") -> dict[str, Any]:
    """Effect claim: ``pass`` when the whole interval lies beyond ``threshold`` on one side
    (|lower bound| ≥ threshold with the interval excluding zero); null claim: ``pass`` when the
    interval lies inside [−threshold, threshold]. Otherwise ``fail`` with the gap stated."""
    check_id = "insight.practical_threshold_stated"
    if not (np.isfinite(ci_low) and np.isfinite(ci_high) and np.isfinite(threshold)) or threshold <= 0 or ci_low > ci_high:
        return _result(
            check_id,
            "error",
            "interval and threshold must be finite, threshold positive, low <= high",
            {"ci": [ci_low, ci_high], "threshold": threshold},
            CITATION_PRACTICAL,
        )
    details = {"ci": [float(ci_low), float(ci_high)], "threshold": float(threshold), "claim": claim}
    if claim == "null":
        inside = -threshold <= ci_low and ci_high <= threshold
        details["inside_equivalence_bounds"] = bool(inside)
        if inside:
            return _result(
                check_id,
                "pass",
                f"the interval [{ci_low:.4g}, {ci_high:.4g}] lies inside the equivalence bounds "
                f"±{threshold:.4g}: evidence of no practically relevant effect",
                details,
                CITATION_PRACTICAL,
            )
        return _result(
            check_id,
            "fail",
            f"the interval [{ci_low:.4g}, {ci_high:.4g}] is not inside ±{threshold:.4g}; "
            f"'no practically relevant effect' is not established",
            details,
            CITATION_PRACTICAL,
        )
    if claim != "effect":
        return _result(check_id, "error", f"claim must be 'effect' or 'null', got {claim!r}", details, CITATION_PRACTICAL)
    excludes_zero = ci_low > 0 or ci_high < 0
    beyond = (ci_low >= threshold) or (ci_high <= -threshold)
    details.update({"ci_excludes_zero": bool(excludes_zero), "ci_beyond_threshold": bool(beyond)})
    if beyond:
        return _result(
            check_id, "pass", f"the interval lies beyond the practical threshold {threshold:.4g}", details, CITATION_PRACTICAL
        )
    if excludes_zero:
        return _result(
            check_id,
            "fail",
            f"the effect is detectable (interval excludes zero) but the interval reaches below the "
            f"practical threshold {threshold:.4g}; practical relevance is not established",
            details,
            CITATION_PRACTICAL,
        )
    return _result(
        check_id, "fail", "the interval includes zero: no evidence of an effect at this sample", details, CITATION_PRACTICAL
    )


__all__ = [
    "SIMPSON_ATTENUATION_WARN",
    "bh_adjust",
    "holm_adjust",
    "multiplicity_over_candidates",
    "practical_threshold",
    "rtm_screen",
    "simpson_screen",
]
