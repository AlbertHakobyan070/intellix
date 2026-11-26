"""The ``ts.diagnostics`` checks (docs/contracts/M5b.md Revision 18 section 18.3 as amended by section 18.13 Q5-Q7 and C5, C8;
wave 30 WP t1).

Pure functions: numpy and pandas only (no statsmodels, which the venv lacks; no ``ds_agents`` import), loadable standalone. Each
returns COOKBOOKS section 6.2's ``{check_id, status, message, details, citation}``. ``rows`` is the staged series (a DataFrame as
the checks kernel reads it: a CSV's time column is text); ``diagnostics`` is the decoded ``ts_diagnostics.v1`` body. Every
number a check decides on is recomputed from ``rows``; the analyst's figures are compared, never used. ``details`` hold names,
counts, the checks' recomputed aggregates and the frequency's name, never a row value or a timestamp of the series. An ``error``
carries its code as the message and in ``details.error``.

The grid (18.3), ``regular_grid(times, freq)``: self-contained (it reads only ``pd`` and ``np``) so that ts.forecasting copies it
byte for byte; t4 pins the two sources AST-equal.
- Times: ``pandas.to_datetime(utc=True)`` (a naive time is read as UTC; an offset is converted). A column that does not convert
  raises ``ValueError("unparseable_time")``. Null times are kept as NaT in ``parsed`` and left out of the grid.
- The owner's ``freq`` (not None): ``to_offset(freq)``; not a string, refused by pandas 3 (``M``, ``Q``, ``Y``, ``A``, ``H``,
  ``T``), a step below one second or a multiple below 1 raises ``ValueError("freq_invalid")``. The grid is ``date_range(first,
  last, freq)``; times off it are the checks' ``off_grid`` failure, not an error.
- Inferred (``freq`` None): the first candidate whose ``date_range(first, last)`` contains every observed time, in the order
  ``YS-<MON>`` (JAN..DEC), ``YE-<MON>`` (JAN..DEC), ``QS-JAN``, ``QS-FEB``, ``QS-MAR``, ``QE-DEC``, ``QE-JAN``,
  ``QE-FEB`` (pandas' default anchor first; the three anchors cover every quarter phase), ``MS``, ``ME``, ``W-<DAY>``
  (MON..SUN), ``B``, then the fixed step ``to_offset(<the modal positive difference of consecutive unique times>)`` (the
  smallest among tied modes). Fewer than two distinct times, no candidate, or a sub-second step raises
  ``ValueError("freq_invalid")``. No call to ``infer_freq`` (F6).
- No non-null time at all, an empty grid (an owner's ``freq`` coarser than the span) or a grid point that is not a whole second
  (a ``1500ms`` step: the stamp ``%Y-%m-%dT%H:%M:%SZ`` cannot write it) is ``freq_invalid``. Returns ``(parsed, grid,
  freqstr)``: the times as a UTC Series, the DatetimeIndex, and ``to_offset(...).freqstr``. pandas 3.1 writes a fixed step in
  its largest whole unit: a one-day step is ``24h`` (the owner's ``D`` stays ``D``).
- A limit of the UTC grid: a daily or coarser series stamped at local midnight with an offset, across a daylight-saving change,
  is off every grid (the stamps shift by an hour); SKILL.md tells the analyst to stamp it without an offset or in UTC.

``seasonal_periods(freq)`` (18.3's ``SEASONAL_PERIODS``, 18.13 Q6): ``YS``/``YE`` none, ``QS``/``QE`` 4, ``MS``/``ME`` 12,
``W-<DAY>`` 52, ``B`` 5, each only with a multiple of 1; a fixed step Δ gives ``c/Δ`` for c in (1 min, 1 h, 1 day, 7 days,
365 days) where that is an integer of at least 2 (daily 7 and 365; hourly 24, 168 and 8760); any other offset none. 1
(non-seasonal) is a candidate on top, always.

Shared reading of the series (the counts):
- ``n_null_time`` rows with a null time (left out of everything below); ``n_obs`` the grid's length; ``n_present`` the grid points
  with at least one non-null value; ``n_missing = n_obs - n_present``; ``gap_share = n_missing / n_obs``; ``n_duplicated`` the
  times that occur more than once and ``n_duplicate_rows`` the rows at such a time; ``n_off_grid`` the rows whose time is not on
  the grid; ``time_start``/``time_end`` the grid's ends as ``%Y-%m-%dT%H:%M:%SZ``.
- The value column must be numeric (not bool) with every non-null value finite, else ``value_not_numeric``. A missing column is
  ``column_missing``.

Checks:
- ``check_regular_frequency(rows, diagnostics, time_column, value_column, freq, season_length, max_gap_share, transform,
  min_seasons)`` (``fc.regular_frequency``, gate). ``fail`` unless all hold, each named in ``details.failures``: no null time
  (``null_time``); no duplicated time (``duplicated``, Q7: the message names the owner's aggregation choice); with ``freq`` set,
  every time on its grid (``off_grid``); ``gap_share <= max_gap_share`` (``gap_share``); ``diagnostics.time_column`` and
  ``value_column`` equal the args (by those names); ``diagnostics.freq`` equals the effective freqstr (``freq``) and
  ``freq_source`` is ``owner`` exactly when ``freq`` is set (``freq_source``); with ``season_length`` set,
  ``diagnostics.season_length`` equals it (``season_length``) with source ``owner``, else source ``inferred``
  (``season_length_source``), m in ``{1} | seasonal_periods(freq)`` (``season_not_candidate``) and, for m >= 2,
  ``n_obs >= min_seasons * m`` (``season_too_long``, C8); ``diagnostics.{n_obs, n_present, n_missing, n_duplicated, gap_share,
  time_start, time_end}`` equal the recomputation (``mismatched`` lists the fields, never a value; ``gap_share`` within
  ``1e-9 * max(1, |x|)``); ``transform == "log"`` implies every non-null value is > 0 (``log_non_positive``, Q4). Codes:
  ``column_missing``, ``unparseable_time``, ``value_not_numeric``, ``freq_invalid`` (inferred, with a modal step of 28 to 92
  days: ``details.hint`` says how to stamp a monthly or quarterly series, Q6), ``diagnostics_invalid`` (the artifact or an
  argument the check cannot read).
- ``check_minimum_history(rows, diagnostics, min_seasons, min_points)`` (``fc.minimum_history``, gate): on
  ``diagnostics.freq``'s grid over ``diagnostics.time_column``, with ``m = diagnostics.season_length``, ``fail`` unless
  ``n_obs >= min_points`` (``min_points``) and, when m >= 2, ``n_obs >= min_seasons * m`` (``min_seasons``). Codes as above.
- ``check_outlier_share(rows, diagnostics, max_share)`` (``fc.outlier_share``, warn; 18.13 Q5, replacing the drafted Hampel
  ``dq.outlier_share``): on ``diagnostics.freq``'s grid in time order (gaps, and the values at a duplicated time, are NaN;
  ``details.n_duplicated`` names the latter), with ``m = diagnostics.season_length``:
  ``m_scan = m`` when m >= 2 and ``n_obs - 2 * (w // 2) >= 3 * m`` with ``w = m`` (odd) or ``m + 1`` (even); else ``m_scan = 1``
  and ``w = 7``. ``trend_t`` is the median of the w - 1 neighbours (t itself left out) over present values; t is scored when it is
  present, its whole window lies on the grid and at least ``ceil((w - 1) / 2)`` neighbours are present (computed in blocks of
  centres of ``NEIGHBOUR_BLOCK`` cells, so memory stays bounded at m 8760 or 35040; the result does not depend on the block).
  ``d_t = y_t - trend_t``; for ``m_scan >= 2`` the median of the scored ``d`` at the same ``t mod m`` (from the grid start) is
  subtracted, giving ``r``.
  Flagged: ``|r - median(r)| > HAMPEL_T * MAD_SCALE * MAD(r)`` with the MAD global over the scored points. ``fail`` when
  ``n_flagged / n_scored > max_share``. ``n_scored == 0`` or ``MAD == 0`` is ``metric_undefined``. ``details``: ``n_scored``,
  ``n_flagged``, ``m_scan``, ``w``, ``share``, ``max_share``, ``n_duplicated``; never positions or values.

Residuals (named): the STL, ADF/KPSS and Box-Cox figures of ``ts_diagnostics.v1`` are descriptive and not recomputed (no
statsmodels); ``diagnostics.outliers.n_flagged`` is the analyst's and is not compared; the gap fill is the analyst's statement.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

HAMPEL_T = 3.0                       # 18.13 Q5: the flag threshold in robust standard deviations
MAD_SCALE = 1.4826                   # the MAD's consistency factor at the normal (Rousseeuw & Croux 1993)
TRANSFORMS = ("none", "log", "box_cox_auto")
SOURCES = ("owner", "inferred")
TIMESTAMP = "%Y-%m-%dT%H:%M:%SZ"
RTOL = 1e-9
SEASON_CYCLES = tuple(pd.Timedelta(c) for c in ("1min", "1h", "1D", "7D", "365D"))
STAMP_HINT = "stamp each value at the start (MS/QS) or end (ME/QE) of its period"
HINT_STEPS = (pd.Timedelta(28, "D"), pd.Timedelta(92, "D"))   # the modal steps of a monthly or quarterly series
NEIGHBOUR_BLOCK = 2**22              # neighbour cells per block of the trend medians (about 32 MiB of float64)
ERROR_CODES = ("column_missing", "unparseable_time", "value_not_numeric", "freq_invalid", "diagnostics_invalid",
               "metric_undefined")
_COUNTED = ("n_obs", "n_present", "n_missing", "n_duplicated", "gap_share", "time_start", "time_end")

CITATIONS = {
    "fc.regular_frequency": "Hyndman & Athanasopoulos 2021, Forecasting: Principles and Practice (3rd ed.), ch. 2; "
                            "Silvestrini & Veredas 2008, J. Economic Surveys 22(3):458 (temporal aggregation)",
    "fc.minimum_history": "Hyndman & Kostenko 2007, Foresight 6:12 (minimum sample size for seasonal models)",
    "fc.outlier_share": "Rousseeuw & Croux 1993, JASA 88:1273; Cleveland, Cleveland, McRae & Terpenning 1990, J. Official "
                        "Statistics 6(1):3 (the seasonal remainder)",
}


class CheckError(Exception):
    """An input the check cannot read; ``code`` is one of ``ERROR_CODES``."""

    def __init__(self, code: str, **details: Any) -> None:
        super().__init__(code)
        self.code, self.details = code, details


def regular_grid(times, freq):
    """M5b 18.3's grid rule (the module docstring): ``(parsed, grid, freqstr)``, or ``ValueError`` with message
    ``unparseable_time`` or ``freq_invalid``. Self-contained: ts.forecasting carries a byte-for-byte copy."""
    try:
        parsed = pd.Series(pd.to_datetime(pd.Series(times), utc=True))
    except (ValueError, TypeError, OverflowError):
        raise ValueError("unparseable_time") from None
    uniq = pd.DatetimeIndex(parsed.dropna().unique()).sort_values()
    if len(uniq) == 0:
        raise ValueError("freq_invalid")
    first, last = uniq[0], uniq[-1]
    if freq is not None:
        try:
            offset = pd.tseries.frequencies.to_offset(freq) if isinstance(freq, str) else None
        except ValueError:
            offset = None
        fixed = isinstance(offset, (pd.tseries.offsets.Tick, pd.tseries.offsets.Day))
        if offset is None or offset.n < 1 or (fixed and pd.Timedelta(offset) < pd.Timedelta(1, "s")):
            raise ValueError("freq_invalid")
        grid = pd.date_range(first, last, freq=offset)
    else:
        if len(uniq) < 2:
            raise ValueError("freq_invalid")
        months = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
        step = pd.Series(uniq[1:] - uniq[:-1]).mode().iloc[0]
        if step < pd.Timedelta(1, "s"):
            raise ValueError("freq_invalid")
        candidates = [*(f"YS-{m}" for m in months), *(f"YE-{m}" for m in months), "QS-JAN", "QS-FEB", "QS-MAR", "QE-DEC",
                      "QE-JAN", "QE-FEB", "MS", "ME", *(f"W-{d}" for d in ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")),
                      "B", pd.tseries.frequencies.to_offset(step)]
        for candidate in candidates:
            offset = pd.tseries.frequencies.to_offset(candidate)
            grid = pd.date_range(first, last, freq=offset)
            if len(grid) >= len(uniq) and bool(uniq.isin(grid).all()):
                break
        else:
            raise ValueError("freq_invalid")
    if len(grid) == 0 or bool((grid != grid.floor("s")).any()):     # an empty grid, or a point the stamp cannot write
        raise ValueError("freq_invalid")
    return parsed, grid, offset.freqstr


def seasonal_periods(freq: str) -> tuple[int, ...]:
    """18.3's season candidates for a freqstr, 1 excluded (the module docstring)."""
    o = pd.tseries.offsets
    offset = pd.tseries.frequencies.to_offset(freq)
    if isinstance(offset, (o.Tick, o.Day)):
        step = pd.Timedelta(offset)
        return tuple(int(c // step) for c in SEASON_CYCLES if c % step == pd.Timedelta(0) and c // step >= 2)
    if offset.n != 1:
        return ()
    if isinstance(offset, (o.QuarterBegin, o.QuarterEnd)):
        return (4,)
    if isinstance(offset, (o.MonthBegin, o.MonthEnd)):
        return (12,)
    if isinstance(offset, o.Week) and offset.weekday is not None:
        return (52,)
    if isinstance(offset, o.BusinessDay):
        return (5,)
    return ()


# --- reading -------------------------------------------------------------------------------------------------------------------


def _result(check_id: str, status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message, "details": details, "citation": CITATIONS[check_id]}


def _error(check_id: str, e: CheckError) -> dict[str, Any]:
    return _result(check_id, "error", e.code, {"error": e.code, **e.details})


def _is_int(value: Any, low: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= low


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _require(ok: bool) -> None:
    if not ok:
        raise CheckError("diagnostics_invalid")


def _diagnostics(diagnostics: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    """The ``fields`` of a ts_diagnostics.v1 body, each of its schema type, else ``diagnostics_invalid``."""
    _require(isinstance(diagnostics, dict))
    for f in fields:
        v = diagnostics.get(f)
        if f in ("time_column", "value_column", "freq", "time_start", "time_end"):
            _require(isinstance(v, str) and v != "")
        elif f in ("freq_source", "season_length_source"):
            _require(v in SOURCES)
        elif f == "season_length":
            _require(_is_int(v, 1))
        elif f == "gap_share":
            _require(_is_number(v))
        else:
            _require(_is_int(v))
    return diagnostics


def _column(rows: Any, name: Any) -> pd.Series:
    if not isinstance(name, str) or not isinstance(rows, pd.DataFrame) or name not in rows.columns:
        raise CheckError("column_missing")
    return rows[name]


def _values(rows: Any, name: Any) -> np.ndarray:
    col = _column(rows, name)
    if not pd.api.types.is_numeric_dtype(col) or pd.api.types.is_bool_dtype(col):
        raise CheckError("value_not_numeric")
    values = col.astype("float64").to_numpy()
    if np.isinf(values).any():
        raise CheckError("value_not_numeric")
    return values


def _grid(rows: Any, time_column: Any, freq: Any) -> tuple[pd.Series, pd.DatetimeIndex, str]:
    col = _column(rows, time_column)
    try:
        return regular_grid(col, freq)
    except ValueError as e:
        code = str(e)
        hint = {}
        if code == "freq_invalid" and freq is None:                    # Q6: the hint fits a monthly or quarterly step only
            uniq = pd.DatetimeIndex(pd.to_datetime(col, utc=True).dropna().unique()).sort_values()
            if len(uniq) >= 2 and HINT_STEPS[0] <= pd.Series(uniq[1:] - uniq[:-1]).mode().iloc[0] <= HINT_STEPS[1]:
                hint = {"hint": STAMP_HINT}
        raise CheckError(code, **hint) from None


def _counts(parsed: pd.Series, values: np.ndarray, grid: pd.DatetimeIndex) -> dict[str, Any]:
    known = parsed.notna().to_numpy()
    times = pd.DatetimeIndex(parsed[known])
    dup = times.duplicated(keep=False)
    n_obs = len(grid)
    n_present = int(grid.isin(times[~np.isnan(values[known])]).sum())
    return {"n_obs": n_obs, "n_present": n_present, "n_missing": n_obs - n_present,
            "n_duplicated": int(times[dup].nunique()), "n_duplicate_rows": int(dup.sum()),
            "gap_share": (n_obs - n_present) / n_obs, "n_null_time": int((~known).sum()),
            "n_off_grid": int((~times.isin(grid)).sum()),
            "time_start": grid[0].strftime(TIMESTAMP), "time_end": grid[-1].strftime(TIMESTAMP)}


def _same(a: Any, b: Any) -> bool:
    if isinstance(b, float):
        return _is_number(a) and abs(a - b) <= RTOL * max(1.0, abs(b))
    return type(a) is type(b) and a == b


# --- fc.regular_frequency -------------------------------------------------------------------------------------------------------


def check_regular_frequency(rows: Any, diagnostics: Any, time_column: Any, value_column: Any, freq: Any, season_length: Any,
                            max_gap_share: Any, transform: Any, min_seasons: Any) -> dict[str, Any]:
    cid = "fc.regular_frequency"
    try:
        _require(_is_number(max_gap_share) and 0 <= max_gap_share <= 1 and transform in TRANSFORMS and _is_int(min_seasons, 1)
                 and (season_length is None or _is_int(season_length, 1)))
        values = _values(rows, value_column)
        parsed, grid, freqstr = _grid(rows, time_column, freq)
        d = _diagnostics(diagnostics, ("time_column", "value_column", "freq", "freq_source", "season_length",
                                       "season_length_source", *_COUNTED))
    except CheckError as e:
        return _error(cid, e)
    c = _counts(parsed, values, grid)
    m, candidates = d["season_length"], sorted({1, *seasonal_periods(freqstr)})
    failures: list[str] = []
    if c["n_null_time"]:
        failures.append("null_time")
    if c["n_duplicated"]:
        failures.append("duplicated")
    if freq is not None and c["n_off_grid"]:
        failures.append("off_grid")
    if c["gap_share"] > max_gap_share:
        failures.append("gap_share")
    failures += [f for f, arg in (("time_column", time_column), ("value_column", value_column)) if d[f] != arg]
    if d["freq"] != freqstr:
        failures.append("freq")
    if (d["freq_source"] == "owner") is not (freq is not None):
        failures.append("freq_source")
    if season_length is not None:
        if m != season_length:
            failures.append("season_length")
    elif m not in candidates:
        failures.append("season_not_candidate")
    elif m >= 2 and c["n_obs"] < min_seasons * m:
        failures.append("season_too_long")
    if (d["season_length_source"] == "owner") is not (season_length is not None):
        failures.append("season_length_source")
    mismatched = [f for f in _COUNTED if not _same(d[f], c[f])]
    if mismatched:
        failures.append("mismatched")
    present = values[~np.isnan(values)]
    n_non_positive = int((present <= 0).sum())
    if transform == "log" and n_non_positive:
        failures.append("log_non_positive")
    details = {"freq": freqstr, "freq_source": "owner" if freq is not None else "inferred", "season_candidates": candidates,
               "failures": failures, "mismatched": mismatched, "max_gap_share": max_gap_share,
               "n_non_positive": n_non_positive, **{k: v for k, v in c.items() if k not in ("time_start", "time_end")}}
    if not failures:
        return _result(cid, "pass", f"the series is regular at {freqstr}: {c['n_obs']} grid points, {c['n_missing']} gaps "
                                    f"(share {c['gap_share']:.4g}), no duplicated or null time", details)
    parts = []
    if "duplicated" in failures:
        parts.append(f"{c['n_duplicated']} times occur more than once ({c['n_duplicate_rows']} rows): the owner decides how "
                     "to combine them (sum, mean or last, depending on whether the series is a flow or a stock)")
    if "gap_share" in failures:
        parts.append(f"gap share {c['gap_share']:.4g} exceeds {max_gap_share:g}")
    if "off_grid" in failures:
        parts.append(f"{c['n_off_grid']} rows lie off the owner's {freqstr} grid")
    if "log_non_positive" in failures:
        parts.append(f"the log transform needs every value above zero ({n_non_positive} are not)")
    if mismatched:
        parts.append(f"diagnostics fields differ from the recomputation: {', '.join(mismatched)}")
    rest = [f for f in failures if f not in ("duplicated", "gap_share", "off_grid", "log_non_positive", "mismatched")]
    if rest:
        parts.append(f"failed: {', '.join(rest)}")
    return _result(cid, "fail", "; ".join(parts), details)


# --- fc.minimum_history ---------------------------------------------------------------------------------------------------------


def check_minimum_history(rows: Any, diagnostics: Any, min_seasons: Any, min_points: Any) -> dict[str, Any]:
    cid = "fc.minimum_history"
    try:
        _require(_is_int(min_seasons, 1) and _is_int(min_points, 1))
        d = _diagnostics(diagnostics, ("time_column", "freq", "season_length"))
        _, grid, freqstr = _grid(rows, d["time_column"], d["freq"])
    except CheckError as e:
        return _error(cid, e)
    n_obs, m = len(grid), d["season_length"]
    seasons = min_seasons * m if m >= 2 else 0
    failures = [name for name, need in (("min_points", min_points), ("min_seasons", seasons)) if n_obs < need]
    details = {"n_obs": n_obs, "m": m, "min_points": min_points, "min_seasons": min_seasons, "needed": max(min_points, seasons),
               "failures": failures}
    if not failures:
        return _result(cid, "pass", f"{n_obs} points at {freqstr} meet the minimum of {details['needed']}", details)
    return _result(cid, "fail", f"the history holds {n_obs} points at {freqstr}; at least {details['needed']} are needed "
                                f"({min_points} points" + (f", {min_seasons} seasons of {m}" if m >= 2 else "") +
                                "): a forecast from it would be a guess", details)


# --- fc.outlier_share ----------------------------------------------------------------------------------------------------------


def check_outlier_share(rows: Any, diagnostics: Any, max_share: Any) -> dict[str, Any]:
    cid = "fc.outlier_share"
    try:
        _require(_is_number(max_share) and 0 <= max_share <= 1)
        d = _diagnostics(diagnostics, ("time_column", "value_column", "freq", "season_length"))
        values = _values(rows, d["value_column"])
        parsed, grid, _ = _grid(rows, d["time_column"], d["freq"])
    except CheckError as e:
        return _error(cid, e)
    known = parsed.notna().to_numpy()
    series = pd.Series(values[known], index=pd.DatetimeIndex(parsed[known]))
    dup = series.index.duplicated(keep=False)
    y = series[~dup].reindex(grid).to_numpy(dtype="float64")
    n, m = len(y), d["season_length"]
    w_m = m if m % 2 else m + 1
    m_scan, w = (m, w_m) if m >= 2 and n - 2 * (w_m // 2) >= 3 * m else (1, 7)
    half = w // 2
    details = {"m_scan": m_scan, "w": w, "max_share": max_share, "n_duplicated": int(series.index[dup].nunique())}
    pos, d_t = np.array([], dtype=int), np.array([])
    if n >= w:
        windows = np.lib.stride_tricks.sliding_window_view(y, w)
        block = max(1, NEIGHBOUR_BLOCK // w)       # blocks of centres: an hourly m 8760 would need GiBs as one matrix
        parts_pos, parts_d = [pos], [d_t]
        for a in range(0, len(windows), block):
            neighbours = np.delete(windows[a:a + block], half, axis=1)
            centre = np.arange(a, a + len(neighbours)) + half
            ok = ((~np.isnan(neighbours)).sum(axis=1) >= math.ceil((w - 1) / 2)) & ~np.isnan(y[centre])
            if ok.any():
                parts_pos.append(centre[ok])
                parts_d.append(y[centre[ok]] - np.nanmedian(neighbours[ok], axis=1))
        pos, d_t = np.concatenate(parts_pos), np.concatenate(parts_d)
    if m_scan >= 2 and len(pos):
        phase = pos % m_scan
        r = d_t.copy()
        for p in np.unique(phase):
            r[phase == p] -= np.median(d_t[phase == p])
    else:
        r = d_t
    n_scored = len(r)
    mad = float(np.median(np.abs(r - np.median(r)))) if n_scored else 0.0
    if n_scored == 0 or mad == 0:
        return _result(cid, "error", "metric_undefined", {"error": "metric_undefined", "n_scored": n_scored, **details})
    n_flagged = int((np.abs(r - np.median(r)) > HAMPEL_T * MAD_SCALE * mad).sum())
    share = n_flagged / n_scored
    details = {"n_scored": n_scored, "n_flagged": n_flagged, "share": share, **details}
    if share <= max_share:
        return _result(cid, "pass", f"{n_flagged} of {n_scored} scored points are outliers of the seasonal remainder "
                                    f"(share {share:.4g}, at most {max_share:g})", details)
    return _result(cid, "fail", f"{n_flagged} of {n_scored} scored points are outliers of the seasonal remainder: share "
                                f"{share:.4g} exceeds {max_share:g}; name them and say how they were treated", details)
