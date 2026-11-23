"""``stat.effect_orientation`` (M5b Revision 13 C7): the primary estimate is treatment minus ``control_arm``, from the rows.

Contract: `effect_orientation(rows, result, *, arm_column, metric, control_arm)` is pure (numpy, scipy and pandas only; the kernel
loads the module standalone). `rows` is the staged events frame (`$dataset.events`), `result` the executor's result.json.
Rows with a null metric or a null arm are left out; arms are labelled as the profile labels them (an integral float, from an
int column read as float64 by one empty cell, keeps its integer text). In order:
- Errors (`details.error` and the message are the code):
  1. `arm_column` or `metric` is not a column: `column_missing`.
  2. `control_arm` is not an arm, or there is not exactly one other arm: `arms_missing`.
  3. The metric is neither numeric nor bool: `metric_not_numeric`.
- Statuses:
  4. `result.method_used == "none"`: `pass` (no test ran).
  5. d by `result.effect_size`, with T the treatment's metric values and C the control's (a bool counts as 0/1):
     `risk_difference`, `mean_difference`: mean(T) - mean(C); `cliffs_delta`: P(T > C) - P(T < C) over all pairs, from the
     Mann-Whitney U (ties count half); `rate_ratio`: mean(T) / mean(C), the MLE of a Poisson or quasi-Poisson GLM whose only
     covariate is the arm. Any other effect size (`hazard_ratio`, `none` on a tie), a zero control mean under `rate_ratio`, or a
     non-finite estimate: `warn` with `details.reason: orientation_unverified`.
  6. |estimate - d| > 1e-9 * max(1, |d|): `fail`, `details` {recomputed, estimate, effect_size}; the message holds no arm label
     or row value.
  7. Otherwise `pass`.
- Residual (named): the guardrail members (`family[1:]`) are not recomputed, because ab_result.v1 does not name each member's
  effect scale.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import pandas as pd
from scipy import stats

__all__ = ["effect_orientation"]

CHECK_ID = "stat.effect_orientation"
CITATION = "Kohavi, Tang & Xu 2020, Trustworthy Online Controlled Experiments, ch. 2"
TOLERANCE = 1e-9
MEANS = ("risk_difference", "mean_difference")


def _result(status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": CHECK_ID, "status": status, "message": message, "details": details, "citation": CITATION}


def _error(code: str) -> dict[str, Any]:
    return _result("error", code, {"error": code})


def _unverified(why: str) -> dict[str, Any]:
    return _result("warn", f"the estimate's orientation is not verified: {why}", {"reason": "orientation_unverified"})


def _text(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():  # as dsa_kernel/design.py _text: an int read as float64 keeps its text
        value = int(value)
    return str(value)


def effect_orientation(rows: Any, result: Any, *, arm_column: str, metric: str, control_arm: str) -> dict[str, Any]:
    if not isinstance(rows, pd.DataFrame) or arm_column not in rows.columns or metric not in rows.columns:
        return _error("column_missing")
    kept = rows[rows[metric].notna() & rows[arm_column].notna()]
    arms = kept[arm_column].map(_text)
    others = set(arms) - {str(control_arm)}
    if str(control_arm) not in set(arms) or len(others) != 1:
        return _error("arms_missing")
    values = kept[metric].infer_objects()
    if not (pd.api.types.is_bool_dtype(values) or pd.api.types.is_numeric_dtype(values)) or pd.api.types.is_complex_dtype(values):
        return _error("metric_not_numeric")
    if not isinstance(result, Mapping):
        return _result("error", "result.json is not an object", {})
    if result.get("method_used") == "none":
        return _result("pass", "no test ran, so no estimate is owed", {})
    values = values.astype(float)
    t, c = values[arms != str(control_arm)].to_numpy(), values[arms == str(control_arm)].to_numpy()
    size, est = result.get("effect_size"), result.get("estimate")
    if size in MEANS:
        d = float(t.mean() - c.mean())
    elif size == "cliffs_delta":
        d = float(2 * stats.mannwhitneyu(t, c).statistic / (len(t) * len(c)) - 1)
    elif size == "rate_ratio":
        if c.mean() == 0:
            return _unverified("the control mean is 0")
        d = float(t.mean() / c.mean())
    else:
        return _unverified("no recomputation for this effect size")
    if not (isinstance(est, (int, float)) and not isinstance(est, bool) and math.isfinite(est)):
        return _unverified("the estimate is not a finite number")
    if abs(est - d) > TOLERANCE * max(1.0, abs(d)):
        return _result("fail", "the estimate is not treatment minus control_arm as recomputed from the rows",
                       {"recomputed": d, "estimate": est, "effect_size": size})
    return _result("pass", "the estimate is treatment minus control_arm on the rows", {"recomputed": d})
