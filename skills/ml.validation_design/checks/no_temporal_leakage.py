"""``leak.temporal`` — split-leakage checks of the ``ml.validation_design`` pack.

Three pure functions (numpy + pandas only) that run before any model is fitted
and return the check-result dict of ``docs/COOKBOOKS.md`` §6:

``check_no_temporal_leakage(train_times, test_times, *, embargo=None)``
    The latest training timestamp must precede the earliest test timestamp; with
    an ``embargo`` (a purge gap at least as long as the forecast horizon or the
    label's look-ahead window) the gap between them must be at least that long.
    Overlap is temporal leakage: the model is scored on a period it has already
    seen (Bergmeir & Benítez 2012; Hyndman & Athanasopoulos 2021 §5.10; López de
    Prado 2018 ch. 7 on purging and embargo).
``check_split_disjoint(train_keys, test_keys, *, key_name="row")``
    No row key or entity key may appear in both splits: duplicate rows across
    splits and entity leakage are the commonest leaks (Kaufman et al. 2012;
    Kapoor & Narayanan 2023).
``check_features_not_after_label(feature_times, label_times, *, tolerance=None)``
    A feature value must not be observed after the label it predicts; otherwise
    the feature carries information from the future (look-ahead leakage).

Timestamps may be numeric, ``datetime64``, pandas ``Timestamp`` objects or ISO
strings; ``embargo``/``tolerance`` is a number for numeric times and a
``Timedelta``-like value (``"7D"``, ``pd.Timedelta``) for datetimes.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

CHECK_TEMPORAL = "leak.temporal_split"
CHECK_DISJOINT = "leak.split_disjoint"
CHECK_FEATURE_TIME = "leak.feature_after_label"
CITATION = ("Bergmeir & Benitez 2012 Inf Sci 191:192; Hyndman & Athanasopoulos 2021 FPP3 section 5.10; "
            "Lopez de Prado 2018 Advances in Financial Machine Learning ch. 7; Kaufman, Rosset, Perlich & "
            "Stitelman 2012 ACM TKDD 6:15; Kapoor & Narayanan 2023 Patterns 4:100804")


def _result(check_id: str, status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message, "details": details, "citation": CITATION}


def _times(values: Any) -> tuple[np.ndarray, bool]:
    """Timestamps as float64 (nanoseconds for datetimes); the flag says whether they were datetimes."""
    arr = np.asarray(values)
    if arr.dtype.kind == "M":
        dt = arr.astype("datetime64[ns]")
    elif arr.dtype.kind in ("O", "U", "S"):
        dt = pd.to_datetime(pd.Index(arr.ravel())).values.astype("datetime64[ns]")
    else:
        return arr.astype(float).ravel(), False
    out = dt.astype("int64").astype(float)
    out[np.isnat(dt)] = np.nan
    return out.ravel(), True


def _span(value: Any, is_datetime: bool) -> float | None:
    if value is None:
        return None
    if is_datetime:
        return float(pd.Timedelta(value).value)
    return float(value)


def _show(v: float, is_datetime: bool) -> str:
    if np.isnan(v):
        return "nan"
    return str(pd.Timestamp(int(v))) if is_datetime else f"{v:g}"


def _show_span(v: float, is_datetime: bool) -> str:
    return str(pd.Timedelta(int(v))) if is_datetime else f"{v:g}"


def check_no_temporal_leakage(train_times: Any, test_times: Any, *, embargo: Any = None) -> dict[str, Any]:
    """``fail`` when any training timestamp lies after the first test timestamp, or
    when the gap before the test period is shorter than ``embargo``; ``warn`` when the
    boundary timestamp is shared; ``error`` on empty or missing timestamps."""
    tr, dt_tr = _times(train_times)
    te, dt_te = _times(test_times)
    if tr.size == 0 or te.size == 0:
        return _result(CHECK_TEMPORAL, "error", "both splits need at least one timestamp",
                       {"n_train": int(tr.size), "n_test": int(te.size)})
    if dt_tr != dt_te:
        return _result(CHECK_TEMPORAL, "error", "train and test timestamps are of different kinds", {})
    if np.isnan(tr).any() or np.isnan(te).any():
        return _result(CHECK_TEMPORAL, "error", "missing timestamps in a split: fix the data before splitting",
                       {"n_missing_train": int(np.isnan(tr).sum()), "n_missing_test": int(np.isnan(te).sum())})
    is_dt = dt_tr
    max_train, min_test = float(tr.max()), float(te.min())
    gap = min_test - max_train
    emb = _span(embargo, is_dt)
    n_after = int((tr >= min_test).sum())
    details = {
        "max_train": _show(max_train, is_dt), "min_test": _show(min_test, is_dt),
        "gap": _show_span(gap, is_dt) if gap >= 0 else f"-{_show_span(-gap, is_dt)}",
        "embargo": _show_span(emb, is_dt) if emb is not None else None,
        "n_train": int(tr.size), "n_test": int(te.size),
        "n_train_at_or_after_test_start": n_after, "share_train_at_or_after_test_start": n_after / tr.size,
    }
    if max_train > min_test:
        return _result(CHECK_TEMPORAL, "fail",
                       f"temporal leakage: {n_after} training rows ({n_after / tr.size:.1%}) are at or after the "
                       f"test period starts ({details['min_test']}); the latest training row is {details['max_train']}",
                       details)
    if emb is not None and gap < emb:
        return _result(CHECK_TEMPORAL, "fail",
                       f"embargo violated: the gap before the test period ({details['gap']}) is shorter than the "
                       f"required embargo ({details['embargo']})", details)
    if max_train == min_test:
        return _result(CHECK_TEMPORAL, "warn",
                       "the last training timestamp equals the first test timestamp: rows at the boundary must "
                       "belong to one split only", details)
    return _result(CHECK_TEMPORAL, "pass", f"training ends {details['gap']} before the test period starts", details)


def _keys(values: Any) -> list[Any]:
    arr = np.asarray(values)
    if arr.ndim == 2:
        return [tuple(row.tolist()) for row in arr]
    return [v.item() if hasattr(v, "item") else v for v in arr.ravel()]


def check_split_disjoint(train_keys: Any, test_keys: Any, *, key_name: str = "row") -> dict[str, Any]:
    """``fail`` when a key (row id, entity id, or a full row as a tuple) is in both splits."""
    tr, te = _keys(train_keys), _keys(test_keys)
    if not tr or not te:
        return _result(CHECK_DISJOINT, "error", "both splits need at least one key", {"n_train": len(tr), "n_test": len(te)})
    overlap = set(tr) & set(te)
    details = {"key_name": key_name, "n_train": len(tr), "n_test": len(te), "n_overlap": len(overlap),
               "share_of_test_overlapping": sum(1 for k in te if k in overlap) / len(te),
               "sample_overlap": [str(k) for k in sorted(overlap, key=str)[:10]]}
    if overlap:
        return _result(CHECK_DISJOINT, "fail",
                       f"{len(overlap)} {key_name} key(s) appear in both splits "
                       f"({details['share_of_test_overlapping']:.1%} of the test split)", details)
    return _result(CHECK_DISJOINT, "pass", f"no {key_name} key is shared between the splits", details)


def check_features_not_after_label(feature_times: Any, label_times: Any, *, tolerance: Any = None) -> dict[str, Any]:
    """``fail`` when a feature timestamp is later than its label timestamp (plus ``tolerance``)."""
    ft, dt_f = _times(feature_times)
    lt, dt_l = _times(label_times)
    if ft.size == 0 or ft.size != lt.size:
        return _result(CHECK_FEATURE_TIME, "error", "feature and label timestamps must be non-empty and aligned",
                       {"n_features": int(ft.size), "n_labels": int(lt.size)})
    if dt_f != dt_l:
        return _result(CHECK_FEATURE_TIME, "error", "feature and label timestamps are of different kinds", {})
    if np.isnan(ft).any() or np.isnan(lt).any():
        return _result(CHECK_FEATURE_TIME, "error", "missing timestamps", {})
    tol = _span(tolerance, dt_f) or 0.0
    lead = ft - lt
    violations = lead > tol
    n_viol = int(violations.sum())
    details = {"n": int(ft.size), "n_violations": n_viol, "share_violations": n_viol / ft.size,
               "max_lead": _show_span(float(lead.max()), dt_f) if lead.max() > 0 else "0",
               "tolerance": _show_span(tol, dt_f)}
    if n_viol:
        return _result(CHECK_FEATURE_TIME, "fail",
                       f"look-ahead leakage: {n_viol} feature values ({n_viol / ft.size:.1%}) were observed after "
                       f"their label, by up to {details['max_lead']}", details)
    return _result(CHECK_FEATURE_TIME, "pass", "no feature value is observed after its label", details)


__all__ = ["CHECK_TEMPORAL", "CHECK_DISJOINT", "CHECK_FEATURE_TIME", "check_no_temporal_leakage",
           "check_split_disjoint", "check_features_not_after_label"]
