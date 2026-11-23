"""``stat.stop_rule_respected``: a fixed-horizon experiment ran the days it planned
(Johari et al. 2022; Kohavi, Tang & Xu 2020 ch. 17).

Contract: `stop_rule_respected(rows, *, rule, time_column=None, planned_days=None)` is pure (pandas only; the kernel loads each
check module standalone). In order:
1. `rule` not `fixed_horizon` is `error` (`rule_unknown`); `sequential_msprt` is not supported in v2 (no always-valid estimator
   row exists in the test selector, so it would silence the peeking guard while the analysis stays fixed-horizon).
2. `time_column` or `planned_days` null is `warn` with `details.reason: horizon_unverified`; a column absent from the rows is
   `error` (`no_time_column`).
3. The time column is parsed: an integer column (or a float column of whole numbers) is a day index; else a datetime64 column,
   date objects, or strings that fully match the ISO time pattern of M5b 7.1 go through `pandas.to_datetime(utc=True)` and are
   floored to dates; anything else is `error` (`unparseable_time`). Null times are counted in `details.n_null_time` and make the
   status at least `warn`.
4. observed_days = max - min + 1: fewer than planned is `fail` ("stopped at day o of a p-day plan"), more is `warn`
   (`horizon_exceeded`), equal is `pass`.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

import pandas as pd

__all__ = ["stop_rule_respected"]

CHECK_ID = "stat.stop_rule_respected"
CITATION = (
    "Johari, Koomen, Pekelis & Walsh 2022, Always valid inference: continuous monitoring of A/B tests, "
    "Operations Research 70:1806; "
    "Kohavi, Tang & Xu 2020, Trustworthy Online Controlled Experiments, ch. 17"
)
RULES = ("fixed_horizon",)
MAX_MESSAGE = 300
# M5b 7.1's ISO time pattern
ISO_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:?\d{2})?)?$")


def _result(status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": CHECK_ID, "status": status, "message": message[:MAX_MESSAGE], "details": details, "citation": CITATION}


def _error(code: str) -> dict[str, Any]:
    return _result("error", code, {"error": code})


def _day_numbers(col: pd.Series) -> pd.Series | None:
    """The non-null values of `col` as whole day numbers, or None when the column is not a time column."""
    values = col.dropna()
    if pd.api.types.is_bool_dtype(col):
        return None
    if pd.api.types.is_integer_dtype(col):
        return values.astype("int64")
    if pd.api.types.is_float_dtype(col):
        return values.astype("int64") if bool((values % 1 == 0).all()) else None
    if pd.api.types.is_datetime64_any_dtype(col):
        parsed = pd.to_datetime(values, utc=True)
    elif not values.empty and all(isinstance(v, dt.date) for v in values):      # a datetime is a date
        parsed = pd.to_datetime(values, utc=True)
    elif not values.empty and all(isinstance(v, str) and ISO_TIME.fullmatch(v) for v in values):
        parsed = pd.to_datetime(values, format="ISO8601", utc=True, errors="coerce")
        if parsed.isna().any():                  # 2025-02-30: ISO-shaped, not a date
            return None
    else:
        return None
    return pd.Series(parsed.dt.floor("D").dt.tz_localize(None).astype("datetime64[ns]").astype("int64") // 86_400_000_000_000,
                     index=values.index)


def stop_rule_respected(
    rows: Any, *, rule: str, time_column: str | None = None, planned_days: int | None = None
) -> dict[str, Any]:
    if rule not in RULES:
        return _error("rule_unknown")
    if time_column is None or planned_days is None:
        return _result("warn", "the horizon cannot be verified without time_column and planned_days",
                       {"reason": "horizon_unverified", "rule": rule})
    if not hasattr(rows, "columns") or time_column not in rows.columns:
        return _error("no_time_column")
    col = rows[time_column]
    days = _day_numbers(col)
    if days is None or days.empty:
        return _error("unparseable_time")
    n_null = int(col.isna().sum())
    observed = int(days.max() - days.min()) + 1
    details: dict[str, Any] = {"rule": rule, "observed_days": observed, "planned_days": planned_days, "n_null_time": n_null}
    if observed < planned_days:
        return _result("fail", f"stopped at day {observed} of a {planned_days}-day plan", details)
    status, message = "pass", f"ran {observed} days of a {planned_days}-day plan"
    if observed > planned_days:
        status, message = "warn", f"ran {observed} days, beyond the {planned_days}-day plan"
        details["reason"] = "horizon_exceeded"
    if n_null:
        status = "warn"
        message += f"; {n_null} rows have no time, so their order cannot be checked"
    return _result(status, message, details)
