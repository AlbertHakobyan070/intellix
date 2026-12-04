"""Pipeline checks of the ``fe.engineering`` pack (docs/contracts/M5b.md Revision 17 section 17.5, as section 17.11 Q3 rules it).

Pure functions (numpy and pandas only; no I/O, no ``ds_agents`` import, loadable standalone) that return COOKBOOKS section 6's
``{check_id, status, message, details, citation}``.

``preprocessing_in_pipeline(report, rows, split_spec, holdout_keys, purged_keys)`` (``leak.preprocessing_in_pipeline``)
    ``report`` is the features step's ``feature_report``:
    - ``preprocessing``: a list of every stateful step ``{name, kind, inside_pipeline, fitted_on}``, names unique strings,
      ``kind`` in ``KINDS``, ``inside_pipeline`` a bool, ``fitted_on`` in ``{train_folds, all_rows}``;
    - ``pipeline_input_columns``: a non-empty list of strings, the columns the pipeline starts from;
    - ``fold_stats``: ``[{step, column, fold, n, mean}]``, ``step`` naming a ``scaler`` or ``imputer`` step. Each ``scaler`` step
      has 1 to 5 columns; each ``(step, column)`` has exactly the folds 0..K-1 once (K = ``split_spec.n_splits``); ``n`` is an
      int >= 1, the fold's training-row count, and ``mean`` a finite number (``StandardScaler.mean_[j]`` or a mean
      ``SimpleImputer.statistics_[j]`` of outer training fold k, repeat 0). A column must be one of ``pipeline_input_columns``
      and a numeric (not bool) column of ``rows``, finite with no null in the CV rows and with at least 2 distinct values there
      (a constant column carries no evidence: its honest fold means are equal and satisfy the weighted-sum identity).
    Anything else in ``report`` is ``error`` ``feature_report_invalid``.
    The CV rows (N of them): in the one-holdout form (``holdout_keys`` one column) the staged rows minus holdout and purge; in the
    fold form (two columns, the second ``fold``) every row. Keys follow section 17.4.1: ``_row`` is the 0-based position, else the
    named column of ``rows``; an int (not bool) or all-string key, no null, every key in ``rows`` (``holdout_keys_invalid``;
    ``purged_keys_invalid`` for the purge, a one-column table under the holdout's key column, any dtype when it has zero rows,
    and zero rows in the fold form). ``split_spec`` must be an object with an int ``n_splits`` >= 1 and a string ``scheme``
    (``spec_invalid``).
    ``fail`` lists each failure in ``details.failures`` (``reason``, ``step`` and/or ``column``):
    - the claim: ``outside_pipeline`` (``inside_pipeline`` false), ``fitted_on_all_rows``;
    - the raw-column test: ``column_not_raw``, a ``pipeline_input_columns`` name the rows lack;
    - the recomputation, for each ``(step, column)`` when K >= 2:
      1. ``one_fit_reused``: ``max_k mean_k - min_k mean_k <= 1e-12 * max(1, max_k |mean_k|)``;
      2. ``not_train_fold_stats``, partitioning schemes (all but ``FORWARD`` and ``stratified_holdout_80_10_10``):
         ``sum_k n_k != (K-1) N``, or ``|sum_k n_k mean_k - (K-1) S| > 1e-9 (K-1) sum|x| + 1e-9`` with S = sum x over the CV
         rows (every CV row is in exactly K-1 training folds of a partition);
      3. forward-chaining schemes: test 1, and ``not_train_fold_stats`` when some ``n_k >= N``.
    K = 1 runs no statistics test (``details.recomputed`` false). Otherwise ``pass``.
An error's message is its code alone (``details.error`` repeats it). Messages and details carry names, counts and the report's
own counts, never a row value.

Residuals (SKILL.md): encoders, resamplers and selectors are claim-only (a resampler shows only through the row counts); an
analyst who writes consistent made-up statistics passes. The check is a tripwire for honest mistakes, not a proof.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

CHECK_ID = "leak.preprocessing_in_pipeline"
CITATION = ("Hastie, Tibshirani & Friedman 2009 ESL section 7.10.2; Kaufman, Rosset, Perlich & Stitelman 2012 ACM TKDD 6:15; "
            "Ambroise & McLachlan 2002 PNAS 99:6562; Kapoor & Narayanan 2023 Patterns 4:100804")
KINDS = ("scaler", "imputer", "encoder", "resampler", "selector", "other")
FITTED_ON = ("train_folds", "all_rows")
STAT_KINDS = ("scaler", "imputer")
MAX_SCALER_COLUMNS = 5
FORWARD = ("grouped_forward_chaining", "expanding_window_forward_chaining")
SINGLE = "stratified_holdout_80_10_10"
ROW_POSITION = "_row"
FOLD = "fold"
SPREAD_TOL = 1e-12               # 17.11 Q3 test 1
SUM_TOL = 1e-9                   # 17.11 Q3 test 2


class _Code(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _result(status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": CHECK_ID, "status": status, "message": message, "details": details, "citation": CITATION}


def _int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


# --- the CV rows ------------------------------------------------------------------------------------------------------------


def _select(rows: pd.DataFrame, keys: pd.Series, name: str, code: str) -> np.ndarray:
    """The rows a key column selects (section 17.4.1's key types); raises `_Code(code)`."""
    mask = np.zeros(len(rows), dtype=bool)
    if keys.empty:
        return mask
    is_int = pd.api.types.is_integer_dtype(keys.dtype) and not pd.api.types.is_bool_dtype(keys.dtype)
    if keys.isna().any() or not (is_int or all(isinstance(v, str) for v in keys.tolist())):
        raise _Code(code)
    if name == ROW_POSITION:
        pos = keys.to_numpy()
        if not is_int or pos.min() < 0 or pos.max() >= len(rows):
            raise _Code(code)
        mask[pos.astype(np.int64)] = True
        return mask
    if name not in rows.columns or not set(keys.tolist()) <= set(rows[name].tolist()):
        raise _Code(code)
    return rows[name].isin(keys.tolist()).to_numpy()


def _cv_mask(rows: pd.DataFrame, holdout_keys: Any, purged_keys: Any) -> np.ndarray:
    if not isinstance(holdout_keys, pd.DataFrame) or holdout_keys.shape[1] not in (1, 2) \
            or (holdout_keys.shape[1] == 2 and str(holdout_keys.columns[1]) != FOLD):
        raise _Code("holdout_keys_invalid")
    key, folded = str(holdout_keys.columns[0]), holdout_keys.shape[1] == 2
    held = None if folded else _select(rows, holdout_keys.iloc[:, 0], key, "holdout_keys_invalid")
    if held is not None and not held.any():
        raise _Code("holdout_keys_invalid")
    if not isinstance(purged_keys, pd.DataFrame) or purged_keys.shape[1] != 1 or str(purged_keys.columns[0]) != key \
            or (folded and len(purged_keys)):   # the fold form: a per-fold purge has no format (Revision 14 T3)
        raise _Code("purged_keys_invalid")
    if held is None:                             # the fold form: the outer folds are the CV rows
        return np.ones(len(rows), dtype=bool)
    purged = _select(rows, purged_keys.iloc[:, 0], key, "purged_keys_invalid")
    if (held & purged).any():
        raise _Code("purged_keys_invalid")
    return ~(held | purged)


# --- the report -------------------------------------------------------------------------------------------------------------


def _steps(report: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(report, dict):
        raise _Code("feature_report_invalid")
    steps, columns = report.get("preprocessing"), report.get("pipeline_input_columns")
    if not isinstance(steps, list) or not isinstance(columns, list) or not columns \
            or not all(isinstance(c, str) for c in columns) or not isinstance(report.get("fold_stats"), list):
        raise _Code("feature_report_invalid")
    out: dict[str, dict[str, Any]] = {}
    for s in steps:
        if not isinstance(s, dict) or not isinstance(s.get("name"), str) or s["name"] in out or s.get("kind") not in KINDS \
                or not isinstance(s.get("inside_pipeline"), bool) or s.get("fitted_on") not in FITTED_ON:
            raise _Code("feature_report_invalid")
        out[s["name"]] = s
    return out


def _fold_stats(report: dict[str, Any], steps: dict[str, dict[str, Any]], rows: pd.DataFrame, cv: np.ndarray,
                k: int) -> dict[tuple[str, str], list[tuple[int, float]]]:
    """(step, column) -> [(n_k, mean_k)] in fold order; raises `_Code("feature_report_invalid")`."""
    seen: dict[tuple[str, str], dict[int, tuple[int, float]]] = {}
    for s in report["fold_stats"]:
        if not isinstance(s, dict) or s.get("step") not in steps or steps[s["step"]]["kind"] not in STAT_KINDS \
                or not isinstance(s.get("column"), str) or not _int(s.get("fold")) or not _int(s.get("n")) or s["n"] < 1 \
                or not isinstance(s.get("mean"), (int, float)) or isinstance(s["mean"], bool) or not math.isfinite(s["mean"]):
            raise _Code("feature_report_invalid")
        folds = seen.setdefault((s["step"], s["column"]), {})
        if s["fold"] in folds:
            raise _Code("feature_report_invalid")
        folds[s["fold"]] = (s["n"], float(s["mean"]))
    for (_, column), folds in seen.items():
        if set(folds) != set(range(k)) or column not in rows.columns or column not in report["pipeline_input_columns"]:
            raise _Code("feature_report_invalid")
        values = rows[column]
        if pd.api.types.is_bool_dtype(values.dtype) or not pd.api.types.is_numeric_dtype(values.dtype):
            raise _Code("feature_report_invalid")
        x = values[cv]
        if x.isna().any() or not np.isfinite(x.to_numpy(dtype=np.float64)).all() or x.nunique() < 2:
            raise _Code("feature_report_invalid")
    for name, s in steps.items():
        n_columns = sum(1 for step, _ in seen if step == name)
        if s["kind"] == "scaler" and not 1 <= n_columns <= MAX_SCALER_COLUMNS:
            raise _Code("feature_report_invalid")
    return {key: [folds[f] for f in range(k)] for key, folds in seen.items()}


def _recompute(stats: list[tuple[int, float]], x: np.ndarray, k: int, scheme: str) -> list[dict[str, Any]]:
    """Q3's tests 1-3 for one (step, column); the failures without step and column."""
    ns, means = [n for n, _ in stats], [m for _, m in stats]
    out = []
    if max(means) - min(means) <= SPREAD_TOL * max(1.0, max(abs(m) for m in means)):
        out.append({"reason": "one_fit_reused"})
    n_cv = len(x)
    if scheme in FORWARD:
        if any(n >= n_cv for n in ns):
            out.append({"reason": "not_train_fold_stats", "n_sum": sum(ns)})
    elif scheme != SINGLE:
        expected = (k - 1) * n_cv
        weighted = math.fsum(n * m for n, m in zip(ns, means, strict=True))
        tol = SUM_TOL * (k - 1) * math.fsum(np.abs(x).tolist()) + SUM_TOL
        if sum(ns) != expected or abs(weighted - (k - 1) * math.fsum(x.tolist())) > tol:
            out.append({"reason": "not_train_fold_stats", "n_sum": sum(ns), "n_expected": expected})
    return out


def preprocessing_in_pipeline(report: Any, rows: pd.DataFrame, split_spec: Any, holdout_keys: Any,
                              purged_keys: Any) -> dict[str, Any]:
    """`leak.preprocessing_in_pipeline` (module docstring)."""
    try:
        if not isinstance(split_spec, dict) or not _int(split_spec.get("n_splits")) or split_spec["n_splits"] < 1 \
                or not isinstance(split_spec.get("scheme"), str):
            raise _Code("spec_invalid")
        k, scheme = split_spec["n_splits"], split_spec["scheme"]
        cv = _cv_mask(rows, holdout_keys, purged_keys)
        steps = _steps(report)
        stats = _fold_stats(report, steps, rows, cv, k)
    except _Code as error:
        return _result("error", error.code, {"error": error.code})
    failures: list[dict[str, Any]] = []
    for name, s in steps.items():
        if not s["inside_pipeline"]:
            failures.append({"reason": "outside_pipeline", "step": name})
        if s["fitted_on"] == "all_rows":
            failures.append({"reason": "fitted_on_all_rows", "step": name})
    failures += [{"reason": "column_not_raw", "column": c} for c in report["pipeline_input_columns"] if c not in rows.columns]
    recomputed = k >= 2 and bool(stats)
    if k >= 2:
        for (step, column), folds in stats.items():
            x = rows[column][cv].to_numpy(dtype=np.float64)
            failures += [{**f, "step": step, "column": column} for f in _recompute(folds, x, k, scheme)]
    details = {"scheme": scheme, "k": k, "n_cv_rows": int(cv.sum()), "n_steps": len(steps),
               "n_stat_columns": len(stats), "recomputed": recomputed, "failures": failures}
    if failures:
        reasons = sorted({f["reason"] for f in failures})
        return _result("fail", f"{len(failures)} preprocessing failures ({', '.join(reasons)}): preprocessing must be fitted "
                               f"inside the pipeline on the training folds, from raw columns", details)
    return _result("pass", f"{len(steps)} stateful steps inside the pipeline on training folds"
                           + (f"; fold statistics of {len(stats)} columns match the {k} training folds" if recomputed else
                              "; no fold statistics tested"), details)


__all__ = ["CHECK_ID", "KINDS", "preprocessing_in_pipeline"]
