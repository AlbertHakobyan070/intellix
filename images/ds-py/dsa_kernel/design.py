"""`dsa_kernel.design`: the outcome and the arms of a profile, as a pure function of a pandas frame (docs/contracts/M4b.md section
7).

Contract:
- ``outcome_and_arms(frame, args)`` returns ``(outcome, arms)``: the dicts of ``OutcomeProfile`` and ``ArmsProfile`` (``arms``
  is None when the long form has no ``arm_column``). ``args`` is a ``ProfileArgs`` or a mapping with its field names; absent or
  null optional fields are None. Nothing here reads a file, a clock or a random source.
- It imports only numpy, scipy, pandas and the standard library, and no ``dsa_kernel`` module (no presidio, no pyarrow), so it
  loads by path (``cli_cookbook``) as well as by package (``dsa_kernel.profile``).
- Every refusal is a ``ValueError`` whose text starts with its code: ``profile_args``, ``clustered_units``,
  ``outcome_type_mismatch`` or ``outcome_constant``. Texts hold counts and 8-hex hashes, never a data value.
- Outcome-blind (M4b-D18): no field is a statistic of the outcome by arm. ``skew_severe`` is ``|G1_w| > 2``, the pooled within-arm
  skewness of centred per-arm k-statistics (ADR-0013; Fisher's G1 with one arm), invariant to an additive shift of any arm, or
  ``|G1| > 2`` on the within-unit differences of complete pairs for a paired two-arm design (the one allowed
  contrast). Only the boolean leaves. One arm level keeps the 1.0.0 rule, whose constancy guard is relative to ``max |value|``:
  a sample whose range is at most 1e-9 of its magnitude is null there, the one case a shift can move (M4b Revision 19).
"""
from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from typing import Any

import numpy as np
import pandas as pd
from scipy.stats import skew

__all__ = ["MAX_ARMS", "MAX_LABEL", "WIDE", "check_layout", "outcome_and_arms"]

WIDE = "layout_wide"                    # the reserved column name of the wide layout
MAX_ARMS = 20
MAX_LABEL = 64
_SKEW_CUT = 2.0
_CONST_TOL = 1e-9


def _get(args: Any, name: str) -> Any:
    return args.get(name) if isinstance(args, Mapping) else getattr(args, name, None)


def _h(value: Any) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:8]


def check_layout(args: Any) -> str:
    """"wide", "long" or "none", else ``ValueError("profile_args: ...")``. "none" (M5b section 7.1, Revision 7): no value_columns,
    arm_column, outcome_column, unit_column or declared_outcome_type (each absent or null) and no ``paired: true``; it is the only
    layout that may carry ``target``, ``time_column`` or ``group_column``."""
    values = tuple(_get(args, "value_columns") or ())
    arm, outcome, unit, paired = (_get(args, n) for n in ("arm_column", "outcome_column", "unit_column", "paired"))
    given = ("value_columns", "arm_column", "outcome_column", "unit_column", "declared_outcome_type")
    if all(_get(args, n) is None for n in given) and not paired:
        return "none"
    if any(_get(args, n) is not None for n in ("target", "time_column", "group_column")):
        raise ValueError("profile_args: target, time_column and group_column need the none layout")
    if values:
        if len(values) < 2 or arm is not None or outcome is not None:
            raise ValueError(
                "profile_args: the wide form needs at least two value_columns and neither arm_column nor outcome_column")
        if len(set(values)) != len(values):
            raise ValueError("profile_args: value_columns repeats a column")
        return "wide"
    if outcome is None:
        raise ValueError("profile_args: give outcome_column (long form) or value_columns (wide form)")
    named = [c for c in (arm, outcome, unit) if c is not None]
    if len(set(named)) != len(named):
        raise ValueError("profile_args: arm_column, outcome_column and unit_column must be three different columns")
    if paired and unit is None:
        raise ValueError("profile_args: paired long form needs unit_column")
    if paired and arm is None:
        raise ValueError("profile_args: paired long form needs arm_column")
    return "long"


def _need(frame: pd.DataFrame, name: str) -> None:
    if name not in frame.columns:
        raise ValueError(f"profile_args: no column named {name[:64]!r} in the file")
    head = frame[name].dropna().iloc[:1]
    if any(isinstance(v, (list, dict, np.ndarray)) for v in head):
        raise ValueError(f"profile_args: column {name[:64]!r} holds list or struct values")


def _numeric(s: pd.Series) -> bool:
    return pd.api.types.is_numeric_dtype(s) or pd.api.types.is_bool_dtype(s)


def _levels(s: pd.Series) -> list:
    return sorted(s.unique().tolist(), key=lambda v: (isinstance(v, str), v))


def g1_or_none(values: Any) -> float | None:
    """Fisher's bias-adjusted G1 (``scipy.stats.skew(bias=False)``), None below 3 values, for a numerically constant sample or a
    non-finite result."""
    x = np.asarray(values, dtype=float)
    if x.size < 3 or not np.isfinite(x).all():
        return None
    if float(x.max() - x.min()) <= _CONST_TOL * max(1.0, float(np.abs(x).max())):
        return None
    g = float(skew(x, bias=False))
    return g if math.isfinite(g) else None


def g1_within(groups: Any) -> float | None:
    """ADR-0013: the pooled within-arm skewness G1_w of the arms with at least 3 values, from each arm's own mean-centred values
    (centred first: raw power sums cancel catastrophically under a large offset). None below 5 eligible values, for a numerically
    zero within-arm variance or a non-finite result. One arm gives Fisher's G1."""
    arms = [np.asarray(g, dtype=float) for g in groups]
    arms = [a for a in arms if a.size >= 3]
    n_total = sum(a.size for a in arms)
    if n_total < 5 or not all(np.isfinite(a).all() for a in arms):
        return None
    d = [a - a.mean() for a in arms]
    n = [a.size for a in arms]
    k2 = sum(m * float(np.mean(x**2)) for m, x in zip(n, d, strict=True)) / (n_total - len(arms))  # sum (n-1) k2_i = n mean(d^2)
    k3 = sum(m**2 / (m - 1) * float(np.mean(x**3)) for m, x in zip(n, d, strict=True)) / sum(m - 2 for m in n)
    if k2 <= (_CONST_TOL * max(1.0, max(float(np.abs(x).max()) for x in d))) ** 2:
        return None
    g = k3 / k2**1.5
    return g if math.isfinite(g) else None


def _skew_severe(values: Any) -> bool | None:
    """None below 5 values: for n <= 4 the sample skewness is bounded by (n - 2)/sqrt(n - 1) (Dalen 1987), so |G1| > 2 is
    unreachable and a False would read "not skewed" where the gate cannot see; the table's skew_severe cells then fail to match
    and the method_inputs_missing banner names the gap."""
    if np.asarray(values).size < 5:
        return None
    g = g1_or_none(values)
    return None if g is None else abs(g) > _SKEW_CUT


def _non_empty(y: pd.Series) -> None:
    if y.empty:
        raise ValueError("outcome_constant: 0 distinct values")


def _check_declared(y: pd.Series, declared: str | None) -> None:
    n = int(y.nunique())
    if declared is None:
        return
    if declared != "binary" and n < 2:
        raise ValueError(f"outcome_constant: {n} distinct values")
    if declared == "binary" and n > 2:
        raise ValueError(f"outcome_type_mismatch: declared binary, data {n} distinct values")
    if declared == "continuous" and n == 2:
        raise ValueError("outcome_type_mismatch: declared continuous, data 2 distinct values")
    if declared in ("continuous", "count") and not _numeric(y):
        raise ValueError(f"outcome_type_mismatch: declared {declared}, data non-numeric")
    if declared == "ordinal" and not _numeric(y):
        raise ValueError("outcome_type_mismatch: declared ordinal, data non-numeric labels (order unknown)")
    if declared in ("ordinal", "count"):
        v = y.astype(float)
        if not (v == np.floor(v)).all():
            raise ValueError(f"outcome_type_mismatch: declared {declared}, data non-integral values")
        if declared == "count" and (v < 0).any():
            raise ValueError("outcome_type_mismatch: declared count, data negative values")


def _min_expected(y: pd.Series, counts: Mapping[Any, int]) -> float:
    """Cochran 1954: min over arms of n_i * min(p, 1 - p), p the pooled rate of the larger level (0 with one observed level)."""
    levels = _levels(y)
    p = float((y == levels[-1]).mean()) if len(levels) == 2 else 0.0
    return float(min(counts.values()) * min(p, 1.0 - p))


def _skew_flag(sample: Any) -> bool | None:
    """A tuple of arrays is the unpaired per-arm sample (G1_w); anything else is one sample (differences, or all values)."""
    if isinstance(sample, tuple) and len(sample) == 1:
        return _skew_severe(sample[0])                      # one arm is exactly today's rule (ADR-0013 item 2)
    if isinstance(sample, tuple):
        g = g1_within(sample)
        return None if g is None else abs(g) > _SKEW_CUT
    return _skew_severe(sample)


def _outcome(column: str, y: pd.Series, counts: Mapping[Any, int], declared: str | None, sample: Any) -> dict[str, Any]:
    _check_declared(y, declared)
    distinct = int(y.nunique())
    num = _numeric(y) and not pd.api.types.is_bool_dtype(y)
    values = y.astype(float) if num else None
    integral = bool(num and (values == np.floor(values)).all())
    if distinct == 2:
        kind: str | None = "binary"
    elif num and distinct > 2 and not integral:
        kind = "continuous"
    else:
        kind = None
    skewed = _skew_flag(sample) if num and distinct > 2 else None
    expected = _min_expected(y, counts) if kind == "binary" or declared == "binary" else None
    return {"column": column, "type": kind, "skew_severe": skewed, "min_expected_count": expected}


def _text(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():       # an int column read as float64 by one empty cell keeps its text
        value = int(value)
    return str(value)


def _label(value: Any) -> str:
    text = _text(value)
    if len(text) > MAX_LABEL:
        raise ValueError(f"profile_args: an arm label is longer than {MAX_LABEL} characters")
    return text


def _wide(frame: pd.DataFrame, args: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    cols = tuple(_get(args, "value_columns"))
    for c in cols:
        _need(frame, c)
    if len(cols) > MAX_ARMS:
        raise ValueError(f"profile_args: {len(cols)} arms, at most {MAX_ARMS}")
    block = frame[list(cols)]
    numeric = all(_numeric(block[c]) for c in cols)          # as in the long form, the type rule decides on non-numeric values
    if numeric:
        block = block.astype(float)
    labels = [_label(c) for c in cols]
    if len(set(labels)) != len(labels):
        raise ValueError("profile_args: value column names must differ within 64 characters")
    counts = {label: int(block[c].notna().sum()) for label, c in zip(labels, cols, strict=True)}
    pooled = pd.Series(block.to_numpy().ravel()).dropna().reset_index(drop=True)
    _non_empty(pooled)
    paired = bool(_get(args, "paired"))
    complete = block.dropna()
    n_min = len(complete) if paired else min(counts.values())
    sample: Any = tuple(block[c].dropna().to_numpy() for c in cols) if numeric else ()   # numeric guard
    if paired:                                  # the differences (second minus first) of complete pairs; nothing for k > 2
        sample = (complete[cols[1]] - complete[cols[0]]).to_numpy() if len(cols) == 2 and numeric else []
    outcome = _outcome(WIDE, pooled, counts, _get(args, "declared_outcome_type"), sample)
    return outcome, {"column": WIDE, "k": len(cols), "counts": counts, "n_min": int(n_min)}


def _long(frame: pd.DataFrame, args: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
    ycol, acol, ucol = (_get(args, n) for n in ("outcome_column", "arm_column", "unit_column"))
    paired = bool(_get(args, "paired"))
    for c in (ycol, acol, ucol):
        if c is not None:
            _need(frame, c)
    keep = frame[ycol].notna()
    if acol is not None:
        keep &= frame[acol].notna()
    y = frame.loc[keep, ycol]
    if pd.api.types.is_bool_dtype(y):
        y = y.astype("int8")
    _non_empty(y)
    arms = frame.loc[keep, acol] if acol is not None else None
    if ucol is not None:
        units = frame.loc[keep, ucol].dropna()
        if not paired and units.duplicated().any():
            raise ValueError(f"clustered_units: {int(units.nunique())} units for {len(units)} rows")
    if arms is None:
        counts: dict[str, int] = {"all": len(y)}
        outcome = _outcome(ycol, y.reset_index(drop=True), counts, _get(args, "declared_outcome_type"), y.to_numpy())
        return outcome, None
    levels = _levels(frame.loc[frame[acol].notna(), acol])     # an arm whose outcomes are all missing stays an arm, with count 0
    if len(levels) > MAX_ARMS:
        raise ValueError(f"profile_args: {len(levels)} arms, at most {MAX_ARMS}")
    names = {lv: _label(lv) for lv in levels}
    if len(set(names.values())) != len(levels):
        raise ValueError("profile_args: two arm labels are the same text")
    counts = {names[lv]: int((arms == lv).sum()) for lv in levels}
    sample: Any = tuple(y[arms == lv].to_numpy(dtype=float) for lv in levels) if _numeric(y) else ()
    if paired:
        table = pd.DataFrame({"u": frame.loc[keep, ucol], "a": arms, "y": y}).dropna(subset=["u"])
        dup = table.duplicated(["u", "a"], keep=False)
        if dup.any():
            u, a = table.loc[dup, "u"].iloc[0], table.loc[dup, "a"].iloc[0]       # per column: a row would upcast ints to float
            raise ValueError(f"profile_args: duplicate unit {_h(_text(u))} in arm {_h(_text(a))}")
        wide = table.pivot(index="u", columns="a", values="y").reindex(columns=levels)
        complete = wide.dropna()
        n_min = len(complete)
        sample = (complete[levels[1]] - complete[levels[0]]).to_numpy(dtype=float) if len(levels) == 2 and _numeric(y) else []
    else:
        n_min = min(counts.values())
    outcome = _outcome(ycol, y.reset_index(drop=True), counts, _get(args, "declared_outcome_type"), sample)
    return outcome, {"column": acol, "k": len(levels), "counts": counts, "n_min": int(n_min)}


def outcome_and_arms(frame: pd.DataFrame, args: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """``(outcome, arms)`` of M4b section 7 for ``frame`` under ``args`` (a ``ProfileArgs`` or a mapping); ``(None, None)`` for
    the ``none`` layout."""
    layout = check_layout(args)
    if layout == "none":
        return None, None
    return _wide(frame, args) if layout == "wide" else _long(frame, args)
