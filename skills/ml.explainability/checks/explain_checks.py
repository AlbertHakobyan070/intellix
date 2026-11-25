"""Explanation checks of the ``ml.explainability`` pack (docs/contracts/M5b.md Revision 17 section 17.5, with 17.11 finding 3).

Pure functions (numpy and pandas only; no I/O, no ``ds_agents`` import, loadable standalone) that return COOKBOOKS section 6's
``{check_id, status, message, details, citation}``. They read the explain step's ``explanations`` (``result.json``):
``{computed_on: str, method: str, features: [{name: str, ...}, ...], caveats: [{features: [str, ...], ...}, ...]}``.

``explanation_on_validation_data(explanations)`` (``model.explanation_on_validation_data``)
    ``pass`` exactly when ``computed_on == "validation_folds"``; any other string (``holdout`` included: holdout labels are read
    in the score step only, 17.11 finding 3) is ``fail``. Not an object, or ``computed_on`` not a string: ``error``
    ``explanations_invalid``.
``correlated_features_caveat(explanations, rows)`` (``model.correlated_features_caveat``)
    The explained features are ``features[].name`` (non-empty, unique strings). Those that are numeric or bool columns of the
    staged ``rows`` with at least 2 distinct non-null values are assessed (bool as 0/1); the rest are listed in
    ``details.not_assessed`` as ``not_in_rows`` (an engineered feature), ``not_numeric`` or ``constant`` (constant or all null),
    and the message counts them. |Spearman rho| (pandas, pairwise non-null rows, ``min_periods=MIN_PAIR_ROWS``) is recomputed
    for every assessed pair; a pair with no rho is listed in ``details.pairs_not_assessed`` (``[{features: [a, b], reason}]``,
    ``too_few_rows`` under ``MIN_PAIR_ROWS`` shared rows, else ``constant_on_shared_rows``) and counted in the message. A pair
    strictly above ``CAVEAT_RHO`` is covered when one ``caveats[].features`` list names both. ``fail`` when a pair over the
    constant is uncovered (``details.uncovered``: ``[{features: [a, b], rho}]`` in feature order), else ``pass``.
    ``features`` or ``caveats`` malformed: ``error`` ``explanations_invalid``.
An error's message is its code alone (``details.error`` repeats it). Messages and details carry names, counts and rho, never a
row value.
"""
from __future__ import annotations

from typing import Any

import pandas as pd

CAVEAT_RHO = 0.7                 # 17.5 and 17.11 Q4: "cluster features by |Spearman rho| > 0.7"; no cookbook argument changes it
MIN_PAIR_ROWS = 20               # 17.11 finding 4's MIN_ROWS_PER_LEVEL floor: at n 20 the null SE of r_s is about 0.23
CITATION = ("Hastie, Tibshirani & Friedman 2009 ESL section 7.2; Strobl et al. 2008 BMC Bioinformatics 9:307; "
            "Hooker, Mentch & Zhou 2021 Statistics and Computing 31:82")


class _Invalid(Exception):
    pass


def _result(check_id: str, status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message, "details": details, "citation": CITATION}


def _error(check_id: str) -> dict[str, Any]:
    return _result(check_id, "error", "explanations_invalid", {"error": "explanations_invalid"})


def explanation_on_validation_data(explanations: Any) -> dict[str, Any]:
    """`model.explanation_on_validation_data` (module docstring)."""
    check_id = "model.explanation_on_validation_data"
    where = explanations.get("computed_on") if isinstance(explanations, dict) else None
    if not isinstance(where, str):
        return _error(check_id)
    if where != "validation_folds":
        return _result(check_id, "fail", f"explanations were computed on {where!r}, not on validation folds",
                       {"computed_on": where})
    return _result(check_id, "pass", "explanations were computed on validation folds", {"computed_on": where})


def _names(explanations: Any) -> tuple[list[str], list[set[str]]]:
    """(the explained feature names, each caveat's feature set); raises `_Invalid`."""
    if not isinstance(explanations, dict):
        raise _Invalid
    features, caveats = explanations.get("features"), explanations.get("caveats")
    if not isinstance(features, list) or not features or not isinstance(caveats, list):
        raise _Invalid
    names = [f.get("name") if isinstance(f, dict) else None for f in features]
    if not all(isinstance(n, str) for n in names) or len(set(names)) != len(names):
        raise _Invalid
    groups = []
    for c in caveats:
        listed = c.get("features") if isinstance(c, dict) else None
        if not isinstance(listed, list) or not all(isinstance(n, str) for n in listed):
            raise _Invalid
        groups.append(set(listed))
    return names, groups


def correlated_features_caveat(explanations: Any, rows: pd.DataFrame) -> dict[str, Any]:
    """`model.correlated_features_caveat` (module docstring)."""
    check_id = "model.correlated_features_caveat"
    try:
        names, groups = _names(explanations)
    except _Invalid:
        return _error(check_id)
    not_assessed: dict[str, str] = {}
    assessed = []
    for name in names:
        if name not in rows.columns:
            not_assessed[name] = "not_in_rows"
        elif not (pd.api.types.is_bool_dtype(rows[name].dtype) or pd.api.types.is_numeric_dtype(rows[name].dtype)):
            not_assessed[name] = "not_numeric"
        elif rows[name].dropna().nunique() < 2:
            not_assessed[name] = "constant"
        else:
            assessed.append(name)
    frame = rows[assessed].astype({n: "float64" for n in assessed if pd.api.types.is_bool_dtype(rows[n].dtype)})
    rho = frame.corr(method="spearman", min_periods=MIN_PAIR_ROWS) if len(assessed) > 1 else None
    over, uncovered, skipped = 0, [], []
    for i, a in enumerate(assessed):
        for b in assessed[i + 1:]:
            value = float(rho.loc[a, b])
            if value != value:                   # NaN: under MIN_PAIR_ROWS shared rows, or constant on the shared rows
                shared = int((frame[a].notna() & frame[b].notna()).sum())
                skipped.append({"features": [a, b],
                                "reason": "too_few_rows" if shared < MIN_PAIR_ROWS else "constant_on_shared_rows"})
            elif abs(value) > CAVEAT_RHO:
                over += 1
                if not any(a in g and b in g for g in groups):
                    uncovered.append({"features": [a, b], "rho": value})
    details = {"n_features": len(names), "n_assessed": len(assessed), "not_assessed": not_assessed, "threshold": CAVEAT_RHO,
               "n_pairs_over": over, "uncovered": uncovered, "pairs_not_assessed": skipped}
    tail = (f"; {len(not_assessed)} explained features not assessed" if not_assessed else "") \
        + (f"; {len(skipped)} feature pairs not assessed" if skipped else "")
    if uncovered:
        pairs = ", ".join(f"{p['features'][0]}/{p['features'][1]} (|rho| {abs(p['rho']):.2f})" for p in uncovered)
        return _result(check_id, "fail", f"{len(uncovered)} correlated feature pairs over |rho| {CAVEAT_RHO} have no caveat: "
                                         f"{pairs}{tail}", details)
    return _result(check_id, "pass", f"{over} feature pairs over |rho| {CAVEAT_RHO}, each named in a caveat{tail}", details)


__all__ = ["CAVEAT_RHO", "MIN_PAIR_ROWS", "correlated_features_caveat", "explanation_on_validation_data"]
