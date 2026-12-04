"""dq.rows_min, dq.unique_key, dq.arms_present, dq.target_present, dq.target_categorical: the data-quality guards of a profile
step (COOKBOOKS 6.2 result dict).

Contract: pure functions, no I/O; each module is loaded standalone by the kernel, so only numpy, scipy and pandas may be imported.
- `rows_min(n_rows, *, min)`: `fail` when n_rows < min; `error` (`spec_invalid`) when either value is not an int.
- `unique_key(rows, *, key)`: `fail` when a non-null key value repeats (the randomisation unit is not the row unit), `warn` when
  the key has nulls, `error` (`key_missing`) when the column is absent. A message never prints a key value.
- `arms_present(counts, *, min_arms=2, max_arms=None, control_arm=None)`: `fail` with fewer than min_arms arms, more than
  max_arms arms (when set: stats.ab_test v2 sets 2, since "treatment minus control" needs exactly one treatment), an empty arm,
  or a control arm that is not an arm; `error` (`arms_missing`) when counts is not a mapping.
- `target_present(rows, *, target, min_class_count)` (M5b Revision 17.5, ml.tabular_classification's profile step): rows with a
  null target are left out; `fail` with fewer than 2 target classes or any class under min_class_count rows (the bound is
  inclusive); `error` `target_missing` when the column is absent, `spec_invalid` when min_class_count is not an int >= 1.
  Messages and details carry counts only, never a class label.
- `target_categorical(target_type, *, allowed)` (M5b Revision 17.11, ruling (b)): reads the profile's `target.type`; `pass` when
  it is one of allowed, `fail` naming the type otherwise (for a continuous one, pointing to ml.tabular_regression); `error`
  `target_missing` when target_type is null, `spec_invalid` when allowed is not a non-empty list of strings or target_type is
  not a string.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = ["arms_present", "rows_min", "target_categorical", "target_present", "unique_key"]

MAX_MESSAGE = 300
CITATION_KEY = "Deng, Lu & Litz 2017 (unit of analysis vs unit of randomisation); Kohavi, Tang & Xu 2020 ch. 3, 19"
CITATION_ARMS = "Kohavi, Tang & Xu 2020 ch. 3 (an experiment needs a control and a treatment)"
CITATION_ROWS = "Kohavi, Tang & Xu 2020 ch. 17 (sample size)"
CITATION_TARGET = "Kuhn & Johnson 2013, Applied Predictive Modeling ch. 16 (severe class imbalance)"
CITATION_TARGET_TYPE = "Kuhn & Johnson 2013, Applied Predictive Modeling, parts II and III (regression vs classification models)"


def _result(check_id: str, citation: str, status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message[:MAX_MESSAGE], "details": details, "citation": citation}


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def rows_min(n_rows: int, *, min: int) -> dict[str, Any]:  # noqa: A002 - the parameter name is the bound arg name
    cid = "dq.rows_min"
    if not _is_int(n_rows) or not _is_int(min):
        return _result(cid, CITATION_ROWS, "error", "spec_invalid", {"error": "spec_invalid"})
    details = {"n_rows": n_rows, "min": min}
    if n_rows < min:
        return _result(cid, CITATION_ROWS, "fail", f"{n_rows} rows, fewer than the {min} required", details)
    return _result(cid, CITATION_ROWS, "pass", f"{n_rows} rows (at least {min})", details)


def unique_key(rows: Any, *, key: str) -> dict[str, Any]:
    cid = "dq.unique_key"
    if not hasattr(rows, "columns") or key not in rows.columns:
        return _result(cid, CITATION_KEY, "error", "key_missing", {"error": "key_missing"})
    col = rows[key]
    n_null = int(col.isna().sum())
    kept = col.dropna()
    n_rows, n_unique = int(len(kept)), int(kept.nunique())
    dup = n_rows - n_unique
    details = {"n_rows": n_rows, "n_unique": n_unique, "n_rows_duplicated": dup, "share": dup / n_rows if n_rows else 0.0,
               "n_null": n_null}
    if dup > 0:
        return _result(cid, CITATION_KEY, "fail",
                       f"{dup} of {n_rows} rows repeat a unit already seen ({n_unique} distinct units)", details)
    if n_null:
        return _result(cid, CITATION_KEY, "warn", f"{n_null} rows have no unit key; the other {n_rows} are unique", details)
    return _result(cid, CITATION_KEY, "pass", f"{n_rows} rows, every unit appears once", details)


def arms_present(
    counts: Any, *, min_arms: int = 2, max_arms: int | None = None, control_arm: str | None = None
) -> dict[str, Any]:
    cid = "dq.arms_present"
    if not isinstance(counts, Mapping):
        return _result(cid, CITATION_ARMS, "error", "arms_missing", {"error": "arms_missing"})
    arms = [str(a) for a in counts]
    empty = [str(a) for a, n in counts.items() if not (isinstance(n, (int, float)) and n > 0)]
    details = {"n_arms": len(arms), "min_arms": min_arms, "max_arms": max_arms, "empty_arms": empty, "control_arm": control_arm}
    problems = []
    if len(arms) < min_arms:
        problems.append(f"{len(arms)} arms, fewer than {min_arms}")
    if max_arms is not None and len(arms) > max_arms:
        problems.append(f"{len(arms)} arms, more than {max_arms}: k-arm experiments are outside stats.ab_test v2")
    if empty:
        problems.append(f"{len(empty)} arm(s) with no rows")
    if control_arm is not None and str(control_arm) not in arms:
        problems.append("the control arm is not one of the arms")
    if problems:
        return _result(cid, CITATION_ARMS, "fail", "; ".join(problems), details)
    return _result(cid, CITATION_ARMS, "pass", f"{len(arms)} arms, each with rows", details)


def target_present(rows: Any, *, target: str, min_class_count: int) -> dict[str, Any]:
    cid = "dq.target_present"
    if not hasattr(rows, "columns") or target not in rows.columns:
        return _result(cid, CITATION_TARGET, "error", "target_missing", {"error": "target_missing"})
    if not _is_int(min_class_count) or min_class_count < 1:
        return _result(cid, CITATION_TARGET, "error", "spec_invalid", {"error": "spec_invalid"})
    col = rows[target]
    counts = col.value_counts(dropna=True)
    counts = counts[counts > 0]   # observed classes only: a Categorical's unused categories are not classes
    n_null = int(col.isna().sum())
    under = int((counts < min_class_count).sum())
    smallest = int(counts.min()) if len(counts) else 0
    details = {"n": int(counts.sum()), "n_null": n_null, "n_classes": int(len(counts)), "min_class_count": min_class_count,
               "smallest_class_count": smallest, "n_classes_under": under}
    if len(counts) < 2:
        return _result(cid, CITATION_TARGET, "fail", f"{len(counts)} target class(es) in {details['n']} rows, fewer than 2",
                       details)
    if under:
        return _result(cid, CITATION_TARGET, "fail",
                       f"{under} of {len(counts)} target classes have fewer than {min_class_count} rows (smallest {smallest})",
                       details)
    return _result(cid, CITATION_TARGET, "pass",
                   f"{len(counts)} target classes in {details['n']} rows, each with at least {min_class_count}", details)


def target_categorical(target_type: Any, *, allowed: Any) -> dict[str, Any]:
    cid = "dq.target_categorical"
    if target_type is None:
        return _result(cid, CITATION_TARGET_TYPE, "error", "target_missing", {"error": "target_missing"})
    if (not isinstance(target_type, str) or not isinstance(allowed, list | tuple) or not allowed
            or not all(isinstance(a, str) for a in allowed)):
        return _result(cid, CITATION_TARGET_TYPE, "error", "spec_invalid", {"error": "spec_invalid"})
    details = {"target_type": target_type, "allowed": list(allowed)}
    if target_type not in allowed:
        hint = ": a continuous target is a regression (ml.tabular_regression)" if target_type == "continuous" else ""
        return _result(cid, CITATION_TARGET_TYPE, "fail",
                       f"the profiler reads the target as {target_type}, not one of {', '.join(allowed)}{hint}", details)
    return _result(cid, CITATION_TARGET_TYPE, "pass", f"the target is {target_type}", details)
