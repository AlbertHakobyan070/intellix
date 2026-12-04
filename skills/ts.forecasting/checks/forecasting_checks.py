"""The ``ts.forecasting`` checks (docs/contracts/M5b.md Revision 18 sections 18.3-18.4 as amended by section 18.13; WP t2).

Pure functions: numpy, pandas, scipy and the standard library only (no statsmodels, no ``ds_agents`` import), loadable
standalone. Each returns COOKBOOKS section 6.2's ``{check_id, status, message, details, citation}``. Every number a check judges
is recomputed from the staged series and the artifacts' point forecasts; the analyst's scores, scales, summaries, coverage and
Ljung-Box figures are only compared with the recomputation. ``details`` hold names, counts, the artifacts' own aggregates and
the recomputed statistics, never a row value or a timestamp of the series; messages are fixed text plus names and counts.
An input a check cannot read is ``error`` with one code of ``CHECK_ERROR_CODES`` as the message and in ``details.error``
(``details.where`` names the field, never its value).

Shared rules (18.3 as amended):
- **The grid.** ``regular_grid(times, freq)`` (copied from ``ts.diagnostics``; t4 pins the two equal): times are read with
  ``pandas.to_datetime(utc=True)`` (a naive time is UTC); with ``freq`` set the grid is ``date_range(first, last, freq)``, else
  the first candidate (``YS-*``, ``YE-*``, ``QS-*``, ``QE-*``, ``MS``, ``ME``, ``W-*``, ``B``, then the modal step) whose
  ``date_range`` holds every time; it returns ``(parsed, grid, freqstr)`` and raises ``ValueError`` (``unparseable_time``,
  ``freq_invalid``; a sub-second step is ``freq_invalid``). The checks place the staged series on the diagnostics' grid: its
  ``freq``, ``time_start``, ``time_end`` and ``n_obs`` must describe the rows' grid exactly (else ``diagnostics_invalid``);
  a grid point with no row or a null value is a gap (NaN). A missing column is ``column_missing``, a time that does not convert
  ``unparseable_time``, a value that is not a finite number or null ``value_not_numeric``, a duplicated or null time
  ``diagnostics_invalid`` (the diagnostics gate refuses them).
- **Scores** (original scale). Origin j trains on grid positions ``[0, e_j)`` and is tested on ``[e_j, e_j + h)``. The MASE scale
  is the mean of ``|y_t - y_{t-m}|`` over training pairs with both values present (RMSSE: the root of the mean square); a test
  point whose staged value is a gap is left out; the score is the mean over the origin's points (RMSE and RMSSE: the root of the
  mean square); the sMAPE term is ``200 |y - y_hat| / (|y| + |y_hat|)`` and 0 when both are 0 (18.13 Q8: counted in
  ``details.n_smape_zero_terms``). No point left, or a zero or undefined scale, is ``metric_undefined``. ``summary`` is the
  mean, the sample sd (ddof 1; null when n < 2) and n over origins. Equality is within ``1e-9 * max(1, |x|)`` (x recomputed).
- **The per-origin transform** (18.13 Q4, ``guerrero_grid``). ``guerrero(window, m)``: any present value <= 0 gives
  ``{kind: none, lambda: null, fallback: non_positive_values}``; else ``R = max(m, 2)`` and ``floor(n / R)`` complete subseries
  counted back from the window's end, each's mean and sd (ddof 1) over present values, a subseries with fewer than 2 present
  values dropped; fewer than 2 left gives ``too_few_subseries``; else ``CV(lambda) = sd/mean`` of ``sd_i / mean_i^(1 - lambda)``
  over ``LAMBDA_GRID`` and the first minimum, ``{kind: box_cox, lambda, fallback: null}``. An analyst's lambda is accepted when
  it is a grid value with ``CV(lambda) <= CV_min * (1 + 1e-9)``. A window whose CV is undefined everywhere is
  ``metric_undefined``.
- **Paired comparisons.** For models a and b scored on the same W origins, ``d = s_a - s_b`` and
  ``SE = sd(d, ddof 1)/sqrt(W)``; W < 2 is ``metric_undefined``.

The checks (binds as in ``checks.yaml``; ``on_fail`` is the cookbook's):
- ``check_backtest_windows_min(spec, diagnostics, min)`` (gate): ``pass`` iff ``spec.n_windows >= min`` and origin 1's
  ``n_train >= e_min = max(h, 2m, m + 8)`` (18.13 C7; m the diagnostics' season length). The fail message states the history
  needed, ``e_min + max(W, min) * h``. ``spec_invalid``: no integer ``n_windows`` or ``len(origins) != n_windows``.
- ``check_backtest_spec_matches(spec, diagnostics, scheme, horizon, step, n_windows_requested, default_max, min)`` (retry):
  ``W = n_windows_requested`` when set, else ``min(default_max, n // (2h), (n - e_min) // h)`` (18.13 Q6). The grid is rebuilt
  from the diagnostics (its length must be ``n_obs``, else ``diagnostics_invalid``) and the spec must equal it field for field
  (``details.mismatched`` names the fields): ``scheme``, ``horizon``, ``step``, ``n``, ``freq``, ``season_length``,
  ``n_windows``, ``n_windows_requested``, ``n_windows_rule`` (``N_WINDOWS_RULE``), ``min``, ``time_column``, ``value_column``
  and ``origins[j] = {index j, train_start grid[0], train_end grid[e_j - 1], test_start grid[e_j], test_end grid[e_j + h - 1],
  n_train e_j}`` with ``e_j = n - (W - j + 1) * step``. A W whose windows do not fit (``e_1 < 1`` or past the grid) fails.
- ``check_baselines_present(backtest, spec, rows, diagnostics, required)`` (retry): every required name is a model with status
  ``ok``; every ``ok`` model has one ``per_origin`` entry per spec origin, in order, each with ``horizon`` points; its
  ``scale``, ``score`` and ``summary`` equal the recomputation; ``metric`` equals ``prereg.primary_metric`` and ``transform``
  ``prereg.locked.transform``; each origin's
  ``transform`` is ``guerrero`` of its own training window (accepted as above) when ``transform`` is ``box_cox_auto``, else
  ``{kind: <transform>, lambda: null, fallback: null}``.
- ``check_rolling_origin_used(backtest, spec)`` (abort; baselines only, 18.13 Q9): the backtest's origins less ``transform``
  equal the spec's, ``horizon`` and ``season_length`` equal the spec's, the spec's scheme is ``rolling_origin_expanding`` and
  every origin's ``train_start`` is the first origin's.
- ``check_same_windows_as_baselines(candidates, baselines, rows, diagnostics)`` (retry): ``origins`` (with ``transform``),
  ``horizon``, ``season_length``, ``metric``, ``transform`` and ``prereg`` equal the baselines'; every candidate name is in
  ``prereg.locked.complexity_order`` and is no baseline name; every ``ok`` model is traced as in ``fc.baselines_present``; an
  ``ok`` ``ensemble_mean`` has ``members`` exactly ``ENSEMBLE_MEMBERS`` (18.13 C9), each ``ok``, and its points are their mean;
  a ``failed`` ``ensemble_mean`` whose members are all ``ok`` fails (``failed_with_members_ok``).
- ``check_beats_seasonal_naive(baselines, candidates, metric)`` (gate; 18.13 Q1): over the ``ok`` models of both backtests
  (``candidates`` null when degraded), ``best`` is the lowest mean score; ``pass`` iff no benchmark ties for best, best is not in
  ``BENCHMARKS`` and, for every benchmark b and every model t tied for best, ``mean(d_b) > BEAT_SE * SE(d_b) + 1e-9 *
  max(1, |mean(d_b)|)`` with ``d_b = s_b - s_t`` (so the listing order never decides). ``backtest_invalid``: a benchmark
  absent or not ``ok``, a ``metric`` other than the backtests'.
- ``check_selection_rule_followed(choice, baselines, candidates, metric, rule, complexity_order)`` (gate): ``rule`` must be
  ``simplest_within_one_se`` (else ``rule_unknown``); every ``ok`` name is in ``complexity_order`` (else
  ``backtest_invalid``); best is the lowest mean (ties to the earliest in the order); k is within one SE when
  ``mean(s_k - s_best) <= SE + tol``; ``pass`` iff ``choice.selected.model`` is the earliest such model in the order and
  ``choice.rule_id == rule``. ``choice_invalid``: no ``selected.model`` or ``rule_id`` string.
- ``check_horizon_matches(forecast, diagnostics, horizon)`` (retry): the frame has exactly ``horizon`` rows, in time order the
  ``horizon`` grid points after ``time_end``, and a finite ``forecast``. ``forecast_invalid``: a missing column or a time that
  does not convert.
- ``check_interval_coverage(forecast, checks, choice, baselines, candidates, rows, diagnostics, levels, tolerance,
  calibration)`` (warn; 18.13 Q2): ``calibration`` must be ``disjoint_origins``. The chosen model's backtest record is read.
  The expected ``interval_method`` is ``model`` iff that record has intervals at every level and origin and every level's
  per-origin coverage is inside ``coverage_band``; else ``conformal`` (step-normalised pooled scores: ``b_ik = |e_ik| / a_i``,
  ``r_ik = b_ik / s_k(C - {i})``, the rank ``conformal_rank(N, level)``; the deliverable bounds ``y_hat_k +- q * s_k(C) * a_F``,
  infinite when the rank exceeds N). It fails on: a missing, non-finite (other than an uncalibratable conformal level), crossed
  or unnested ``lo_<p>``/``hi_<p>``; ``checks.interval_method`` not the expected one; ``checks.model`` not the choice;
  ``checks.levels`` not ``levels``; ``checks.coverage`` not the recomputation (model: per-origin coverage; conformal:
  leave-one-origin-out, descriptive, no band); a model level outside its band; a conformal level ``uncalibratable``; conformal
  bounds that differ from the recomputation. ``forecast_checks_invalid``: an unreadable ``checks``; ``forecast_invalid``: an
  unreadable frame; ``backtest_invalid``: the chosen model absent or not ``ok``.
- ``check_residual_autocorrelation(fitted, rows, checks, diagnostics, test, season_length, seasons, nonseasonal_lags,
  max_lag_share, fitdf, alpha)`` (warn; 18.13 Q3, Q4): ``test`` must be ``ljung_box`` and ``fitdf`` ``model`` (else
  ``forecast_checks_invalid``). ``fitted`` has one row per grid time; its null values form a leading block only (else
  ``forecast_invalid``). ``e_t = T(y_t) - fitted_t`` with T ``checks.transform``; L is ``ljung_box_lags``; K is ``model_k``;
  ``df = L - K`` below 1 is ``error`` ``lags_too_few`` (``details`` L, K, T_n). It fails when ``p < alpha``, when
  ``checks.n_params != K``, when ``checks.transform`` is not the locked recipe on the whole series (``guerrero`` for
  ``box_cox_auto``, else the locked kind), or when ``checks.ljung_box`` differs from the recomputation.

Named residuals: the checks cannot refit, so whether the points came from the named model is the analyst's statement, traced
for consistency only; the leave-one-origin-out coverage of conformal intervals is descriptive
(W <= 8 origins cannot certify it); the Ljung-Box df correction for ETS and Theta goes through their ARIMA equivalents.
"""
from __future__ import annotations

import functools
import math
from fractions import Fraction
from typing import Any

import numpy as np
import pandas as pd
from pandas.tseries.frequencies import to_offset
from scipy import stats

BENCHMARKS = ("naive", "seasonal_naive", "drift")      # 18.13 Q1: FPP3 5.2's simple methods less the mean
BEAT_SE = 2.0                                          # 18.13 Q1 (C1): about a one-sided paired t-test at 5 %
Z_BAND = 1.645                                         # 18.13 Q2 (C4): the band for model intervals, origins as units
ENSEMBLE_MEMBERS = ("ets_auto", "arima_auto", "theta")  # 18.13 C9: pre-registered, never re-picked
LAMBDA_GRID = np.round(np.arange(-90, 201) / 100, 2)   # 18.13 Q4: feasts::guerrero's bounds, by 0.01
N_WINDOWS_RULE = ("min(8, floor(n / (2 * horizon)), floor((n - max(horizon, 2 * season_length, season_length + 8)) / horizon))")
METRICS = ("mase", "rmsse", "smape", "mae", "rmse")
TRANSFORMS = ("none", "log", "box_cox_auto")
FALLBACKS = (None, "non_positive_values", "too_few_subseries")
SCHEME = "rolling_origin_expanding"
RULE = "simplest_within_one_se"
CALIBRATION = "disjoint_origins"
TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
RTOL = 1e-9
ZERO_K = ("naive", "seasonal_naive", "drift", "chronos2", "timesfm")   # 18.13 Q3: the drift constant is not counted

CITATIONS = {
    "fc.backtest_windows_min": "Tashman 2000, IJF 16:437; Hyndman & Kostenko 2007, Foresight 6:12",
    "fc.backtest_spec_matches": "Tashman 2000, IJF 16:437; Hyndman & Athanasopoulos 2021, FPP3 section 5.10",
    "fc.baselines_present": "Hyndman & Koehler 2006, IJF 22:679; Makridakis, Spiliotis & Assimakopoulos 2020, IJF 36:54; "
                            "Guerrero 1993, J Forecasting 12:37",
    "fc.rolling_origin_used": "Tashman 2000, IJF 16:437; Bergmeir & Benitez 2012, Information Sciences 191:192",
    "fc.same_windows_as_baselines": "Tashman 2000, IJF 16:437; Hyndman & Koehler 2006, IJF 22:679",
    "fc.beats_seasonal_naive": "Diebold & Mariano 1995, JBES 13:253; Makridakis, Spiliotis & Assimakopoulos 2020, IJF 36:54; "
                               "Hyndman & Athanasopoulos 2021, FPP3 section 5.2",
    "fc.selection_rule_followed": "Breiman, Friedman, Olshen & Stone 1984 (the one-standard-error rule); "
                                  "Hastie, Tibshirani & Friedman 2009, section 7.10",
    "fc.horizon_matches": "Hyndman & Athanasopoulos 2021, FPP3 section 5.10",
    "fc.interval_coverage": "Papadopoulos, Gammerman & Vovk 2008; "
                            "Lei, G'Sell, Rinaldo, Tibshirani & Wasserman 2018, JASA 113:1094; Angelopoulos & Bates 2021",
    "fc.residual_autocorrelation": "Ljung & Box 1978, Biometrika 65:297; Box & Pierce 1970, JASA 65:1509; "
                                   "Hyndman & Athanasopoulos 2021, FPP3 section 5.4",
}

BEATS_FAIL = ("no model beats the simple benchmarks (naive, seasonal naive, drift) by more than two standard errors of the "
              "paired per-origin differences at this horizon")


class CheckError(Exception):
    """An input a check cannot use: status ``error`` with ``code`` (one of ``CHECK_ERROR_CODES``) as the message."""

    def __init__(self, code: str, where: str | None = None) -> None:
        super().__init__(code)
        self.code, self.where = code, where


def _result(check_id: str, status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message, "details": details, "citation": CITATIONS[check_id]}


def _guarded(check_id: str) -> Any:
    def wrap(fn: Any) -> Any:
        @functools.wraps(fn)
        def run(*args: Any, **kwargs: Any) -> dict[str, Any]:
            try:
                return fn(*args, **kwargs)
            except CheckError as error:
                details: dict[str, Any] = {"error": error.code}
                if error.where is not None:
                    details["where"] = error.where
                details.update(getattr(error, "extra", {}))
                return _result(check_id, "error", error.code, details)
        return run
    return wrap


# --- reading --------------------------------------------------------------------------------------------------------------------


def _need(ok: bool, code: str, where: str | None = None) -> None:
    if not ok:
        raise CheckError(code, where)


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _close(a: float | None, b: float | None) -> bool:
    """``a`` (stated) equals ``b`` (recomputed) within ``RTOL * max(1, |b|)``; two nulls are equal."""
    if a is None or b is None:
        return a is None and b is None
    if math.isinf(b) or math.isinf(a):
        return a == b
    return abs(a - b) <= RTOL * max(1.0, abs(b))


def _fmt(t: pd.Timestamp) -> str:
    return t.strftime(TS_FORMAT)


def _diagnostics(d: Any) -> dict[str, Any]:
    code = "diagnostics_invalid"
    _need(isinstance(d, dict), code, "diagnostics")
    for key in ("time_column", "value_column", "freq", "time_start", "time_end"):
        _need(isinstance(d.get(key), str), code, key)
    for key in ("season_length", "n_obs"):
        _need(_is_int(d.get(key)) and d[key] >= 1, code, key)
    try:
        offset = to_offset(d["freq"])
        start = pd.Timestamp(d["time_start"])
        end = pd.Timestamp(d["time_end"])
    except (ValueError, TypeError) as error:
        raise CheckError(code, "freq") from error
    _need(start.tzinfo is not None and end.tzinfo is not None and _fmt(start) == d["time_start"] and _fmt(end) == d["time_end"],
          code, "time_start")
    grid = pd.date_range(start, end, freq=offset)
    _need(len(grid) == d["n_obs"] and len(grid) > 0 and grid[0] == start and grid[-1] == end, code, "n_obs")
    return {**d, "offset": offset, "grid": grid}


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


def _staged(rows: Any, diagnostics: Any) -> tuple[np.ndarray, dict[str, Any]]:
    """The staged series on the diagnostics' grid (NaN at gaps), and the read diagnostics."""
    diag = _diagnostics(diagnostics)
    _need(isinstance(rows, pd.DataFrame), "column_missing", "rows")
    tc, vc = diag["time_column"], diag["value_column"]
    _need(tc in rows.columns, "column_missing", "time_column")
    _need(vc in rows.columns, "column_missing", "value_column")
    try:
        times = pd.to_datetime(rows[tc], utc=True)
    except (ValueError, TypeError, OverflowError) as error:
        raise CheckError("unparseable_time", "time_column") from error
    _need(not times.isna().any() and not times.duplicated().any(), "diagnostics_invalid", "time_column")
    raw = rows[vc]
    _need(not pd.api.types.is_bool_dtype(raw), "value_not_numeric", "value_column")
    try:
        values = pd.to_numeric(raw, errors="raise").astype(float)
    except (ValueError, TypeError) as error:
        raise CheckError("value_not_numeric", "value_column") from error
    _need(not np.isinf(values.to_numpy()).any(), "value_not_numeric", "value_column")
    try:
        _, grid, freqstr = regular_grid(times, diag["freq"])
    except ValueError as error:                                     # the copy raises ValueError(code)
        raise CheckError(str(error), "time_column") from None
    _need(freqstr == diag["offset"].freqstr and bool(times.isin(grid).all()), "diagnostics_invalid", "freq")
    _need(len(grid) == len(diag["grid"]) and grid[0] == diag["grid"][0] and grid[-1] == diag["grid"][-1],
          "diagnostics_invalid", "n_obs")
    y = np.full(len(grid), np.nan)
    y[grid.get_indexer(pd.DatetimeIndex(times))] = values.to_numpy()
    return y, diag


def _spec(s: Any, windows_low: int = 1) -> dict[str, Any]:
    code = "spec_invalid"
    _need(isinstance(s, dict), code, "spec")
    for key in ("horizon", "step", "n", "season_length"):
        _need(_is_int(s.get(key)) and s[key] >= 1, code, key)
    _need(_is_int(s.get("n_windows")) and s["n_windows"] >= windows_low, code, "n_windows")
    _need(isinstance(s.get("origins"), list) and len(s["origins"]) == s["n_windows"], code, "origins")
    for o in s["origins"]:
        _need(isinstance(o, dict) and _is_int(o.get("index")) and _is_int(o.get("n_train")), code, "origins")
    return s


def _origin_record(o: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in o.items() if k != "transform"}


def _backtest(b: Any, where: str = "backtest") -> dict[str, Any]:
    code = "backtest_invalid"
    _need(isinstance(b, dict), code, where)
    _need(isinstance(b.get("prereg"), dict), code, "prereg")
    _need(b.get("metric") in METRICS, code, "metric")
    _need(b.get("transform") in TRANSFORMS, code, "transform")
    for key in ("horizon", "season_length"):
        _need(_is_int(b.get(key)) and b[key] >= 1, code, key)
    _need(isinstance(b.get("origins"), list) and len(b["origins"]) > 0, code, "origins")
    for o in b["origins"]:
        _need(isinstance(o, dict) and _is_int(o.get("index")) and _is_int(o.get("n_train")), code, "origins")
        _need(isinstance(o.get("transform"), dict), code, "origins")
    _need(isinstance(b.get("models"), list), code, "models")
    names = []
    for m in b["models"]:
        _need(isinstance(m, dict) and isinstance(m.get("name"), str) and m.get("status") in ("ok", "failed"), code, "models")
        _need(isinstance(m.get("per_origin"), list), code, "per_origin")
        for p in m["per_origin"]:
            _need(isinstance(p, dict) and _is_int(p.get("index")) and isinstance(p.get("point"), list), code, "per_origin")
            _need(all(_is_num(v) for v in p["point"]) and _is_num(p.get("score")), code, "per_origin")
            _need(p.get("scale") is None or _is_num(p["scale"]), code, "per_origin")
        names.append(m["name"])
    _need(len(set(names)) == len(names), code, "models")
    return b


def _ok(b: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {m["name"]: m for m in b["models"] if m["status"] == "ok"}


def _per_origin_scores(model: dict[str, Any], indices: list[int]) -> np.ndarray:
    by = {p["index"]: p["score"] for p in model["per_origin"]}
    _need(sorted(by) == sorted(indices) and len(by) == len(model["per_origin"]), "backtest_invalid", "per_origin")
    return np.array([by[i] for i in indices], dtype=float)


# --- scores, the transform, the paired differences ------------------------------------------------------------------------------


def scale(y: np.ndarray, e: int, m: int, metric: str) -> float | None:
    """Origin scale on the training window ``[0, e)`` with lag m: MASE's mean absolute, RMSSE's root mean square; else None."""
    if metric not in ("mase", "rmsse"):
        return None
    if e - m < 1:
        raise CheckError("metric_undefined", "scale")
    d = y[m:e] - y[:e - m]
    d = d[~np.isnan(d)]
    _need(len(d) > 0, "metric_undefined", "scale")
    s = float(np.mean(np.abs(d))) if metric == "mase" else math.sqrt(float(np.mean(d * d)))
    _need(s > 0, "metric_undefined", "scale")
    return s


def score(y: np.ndarray, e: int, points: list[float], metric: str, scale_: float | None) -> tuple[float, int]:
    """The origin's score over its present test points, and its count of sMAPE terms at y = y_hat = 0."""
    actual = y[e:e + len(points)]
    _need(len(actual) == len(points), "metric_undefined", "score")
    yhat = np.asarray(points, dtype=float)
    keep = ~np.isnan(actual)
    _need(bool(keep.any()), "metric_undefined", "score")
    a, f = actual[keep], yhat[keep]
    err = a - f
    zero = 0
    if metric == "mase":
        s = float(np.mean(np.abs(err))) / scale_
    elif metric == "rmsse":
        s = math.sqrt(float(np.mean(err * err))) / scale_
    elif metric == "mae":
        s = float(np.mean(np.abs(err)))
    elif metric == "rmse":
        s = math.sqrt(float(np.mean(err * err)))
    else:
        den = np.abs(a) + np.abs(f)
        both = den == 0
        zero = int(both.sum())
        terms = np.where(both, 0.0, 200 * np.abs(err) / np.where(both, 1.0, den))
        s = float(np.mean(terms))
    return s, zero


def _cv_grid(window: np.ndarray, m: int) -> np.ndarray | str:
    v = np.asarray(window, dtype=float)
    present = v[~np.isnan(v)]
    if (present <= 0).any():
        return "non_positive_values"
    r = max(m, 2)
    k = len(v) // r
    subs = v[len(v) - k * r:].reshape(k, r) if k else np.empty((0, r))
    subs = subs[(~np.isnan(subs)).sum(axis=1) >= 2]
    if len(subs) < 2:
        return "too_few_subseries"
    mu = np.nanmean(subs, axis=1)
    sd = np.nanstd(subs, axis=1, ddof=1)
    rat = sd[None, :] / mu[None, :] ** (1 - LAMBDA_GRID[:, None])
    with np.errstate(invalid="ignore", divide="ignore"):
        cv = np.std(rat, axis=1, ddof=1) / np.mean(rat, axis=1)
    return np.where(np.isfinite(cv), cv, np.inf)


def guerrero(window: Any, m: int) -> dict[str, Any]:
    """The per-origin transform of 18.13 Q4 for a training window (NaN or None at gaps)."""
    cvs = _cv_grid(np.array([np.nan if v is None else v for v in window], dtype=float), m)
    if isinstance(cvs, str):
        return {"kind": "none", "lambda": None, "fallback": cvs}
    _need(bool(np.isfinite(cvs).any()), "metric_undefined", "transform")
    return {"kind": "box_cox", "lambda": float(LAMBDA_GRID[int(np.argmin(cvs))]), "fallback": None}


def _lambda_accepted(lam: Any, cvs: np.ndarray) -> bool:
    if not _is_num(lam):
        return False
    j = round(lam * 100) + 90
    if not 0 <= j < len(LAMBDA_GRID) or abs(lam - LAMBDA_GRID[j]) > 1e-12:
        return False
    return bool(cvs[j] <= float(np.min(cvs)) * (1 + RTOL))


def _transform_ok(stated: Any, window: np.ndarray, m: int, transform: str) -> bool:
    if not isinstance(stated, dict) or set(stated) != {"kind", "lambda", "fallback"}:
        return False
    if transform != "box_cox_auto":
        return stated == {"kind": transform, "lambda": None, "fallback": None}
    cvs = _cv_grid(window, m)
    if isinstance(cvs, str):
        return stated == {"kind": "none", "lambda": None, "fallback": cvs}
    _need(bool(np.isfinite(cvs).any()), "metric_undefined", "transform")
    return stated["kind"] == "box_cox" and stated["fallback"] is None and _lambda_accepted(stated["lambda"], cvs)


def _paired(a: np.ndarray, b: np.ndarray) -> tuple[float, float]:
    """``mean(a - b)`` and its standard error over the W paired origins."""
    _need(len(a) >= 2, "metric_undefined", "n_origins")
    d = a - b
    return float(np.mean(d)), float(np.std(d, ddof=1)) / math.sqrt(len(d))


def _summary(scores: list[float]) -> dict[str, Any]:
    n = len(scores)
    return {"mean": float(np.mean(scores)), "sd": float(np.std(scores, ddof=1)) if n >= 2 else None, "n": n}


def _trace(model: dict[str, Any], origins: list[dict[str, Any]], y: np.ndarray, m: int, h: int, metric: str,
           mismatched: list[dict[str, Any]]) -> tuple[bool, int, dict[int, list[float]]]:
    """Recompute one ``ok`` model; returns (complete, sMAPE zero terms, points by origin index) and appends mismatches."""
    per = model["per_origin"]
    if [p["index"] for p in per] != [o["index"] for o in origins] or any(len(p["point"]) != h for p in per):
        return False, 0, {}
    scores, zero = [], 0
    for o, p in zip(origins, per, strict=True):
        sc = scale(y, o["n_train"], m, metric)
        s, z = score(y, o["n_train"], p["point"], metric, sc)
        zero += z
        scores.append(s)
        for field, stated, value in (("scale", p.get("scale"), sc), ("score", p["score"], s)):
            if not _close(stated, value):
                mismatched.append({"model": model["name"], "field": field, "index": o["index"]})
    want, got = _summary(scores), model.get("summary")
    if not isinstance(got, dict):
        mismatched.append({"model": model["name"], "field": "summary", "index": None})
    else:
        for field in ("mean", "sd"):
            if not (got.get(field) is None or _is_num(got.get(field))) or not _close(got.get(field), want[field]):
                mismatched.append({"model": model["name"], "field": f"summary.{field}", "index": None})
        if got.get("n") != want["n"] or not _is_int(got.get("n")):
            mismatched.append({"model": model["name"], "field": "summary.n", "index": None})
    return True, zero, {p["index"]: p["point"] for p in per}


# --- the backtest design --------------------------------------------------------------------------------------------------------


def e_min(h: int, m: int) -> int:
    """Origin 1's minimum training length (18.13 C7): two seasons, AICc's largest grid model, the horizon."""
    return max(h, 2 * m, m + 8)


@_guarded("fc.backtest_windows_min")
def check_backtest_windows_min(spec: Any, diagnostics: Any, min: Any) -> dict[str, Any]:
    s = _spec(spec, windows_low=0)          # no window at all reaches the owner as the history needed, not spec_invalid
    d = _diagnostics(diagnostics)
    _need(_is_int(min) and min >= 1, "spec_invalid", "min")
    h, m, w = s["horizon"], d["season_length"], s["n_windows"]
    first = s["origins"][0]["n_train"] if s["origins"] else None
    need = e_min(h, m)
    history = need + max(w, min) * h
    details = {"n_windows": w, "min": min, "n_train_first": first, "e_min": need, "horizon": h, "season_length": m,
               "history_needed": history, "n_obs": d["n_obs"]}
    if w >= min and first is not None and first >= need:
        return _result("fc.backtest_windows_min", "pass", f"{w} rolling origins; the first trains on {first} points", details)
    message = (f"the backtest needs at least {min} origins whose first trains on at least {need} points (two seasons, the "
               f"horizon and the model's parameters): a history of {history} points; the series has {d['n_obs']}")
    return _result("fc.backtest_windows_min", "fail", message, details)


def expected_windows(n: int, h: int, m: int, requested: int | None, default_max: int) -> int:
    """W: the owner's count, else ``min(default_max, n // (2h), (n - e_min) // h)`` (18.13 Q6)."""
    return requested if requested is not None else min(default_max, n // (2 * h), (n - e_min(h, m)) // h)


@_guarded("fc.backtest_spec_matches")
def check_backtest_spec_matches(spec: Any, diagnostics: Any, scheme: Any, horizon: Any, step: Any, n_windows_requested: Any,
                                default_max: Any, min: Any) -> dict[str, Any]:
    d = _diagnostics(diagnostics)
    _need(isinstance(spec, dict) and isinstance(spec.get("origins"), list), "spec_invalid", "spec")
    for name, value in (("horizon", horizon), ("step", step), ("default_max", default_max), ("min", min)):
        _need(_is_int(value) and value >= 1, "spec_invalid", name)
    _need(n_windows_requested is None or _is_int(n_windows_requested), "spec_invalid", "n_windows_requested")
    _need(all(isinstance(o, dict) for o in spec["origins"]), "spec_invalid", "origins")
    n, m, grid = d["n_obs"], d["season_length"], d["grid"]
    w = expected_windows(n, horizon, m, n_windows_requested, default_max)
    want = {"scheme": scheme, "horizon": horizon, "step": step, "n": n, "freq": d["offset"].freqstr, "season_length": m,
            "n_windows": w, "n_windows_requested": n_windows_requested, "n_windows_rule": N_WINDOWS_RULE, "min": min,
            "time_column": d["time_column"], "value_column": d["value_column"]}
    mismatched = [k for k, v in want.items() if spec.get(k) != v or isinstance(spec.get(k), bool) != isinstance(v, bool)]
    ends = [n - (w - j + 1) * step for j in range(1, w + 1)]
    fits = w >= 1 and ends[0] >= 1 and ends[-1] + horizon <= n
    if fits:
        origins = [{"index": j, "train_start": _fmt(grid[0]), "train_end": _fmt(grid[e - 1]), "test_start": _fmt(grid[e]),
                    "test_end": _fmt(grid[e + horizon - 1]), "n_train": e} for j, e in enumerate(ends, start=1)]
        if spec["origins"] != origins:
            mismatched.append("origins")
    details = {"n_windows": w, "n_train": ends if fits else [], "mismatched": mismatched, "windows_fit": fits}
    if fits and not mismatched:
        return _result("fc.backtest_spec_matches", "pass", f"the spec follows the locked rule: {w} origins", details)
    why = "no window fits the history" if not fits else "the spec differs from the locked rule in " + ", ".join(mismatched)
    return _result("fc.backtest_spec_matches", "fail", why, details)


# --- the backtests --------------------------------------------------------------------------------------------------------------


@_guarded("fc.baselines_present")
def check_baselines_present(backtest: Any, spec: Any, rows: Any, diagnostics: Any, required: Any) -> dict[str, Any]:
    b = _backtest(backtest)
    s = _spec(spec)
    _need(isinstance(required, list) and all(isinstance(r, str) for r in required), "backtest_invalid", "required")
    y, _ = _staged(rows, diagnostics)
    names = {m["name"]: m for m in b["models"]}
    missing = [r for r in required if r not in names]
    not_ok = [r for r in required if r in names and names[r]["status"] != "ok"]
    origins = s["origins"]
    for o in origins:
        _need(1 <= o["n_train"] and o["n_train"] + s["horizon"] <= len(y), "spec_invalid", "origins")
    mismatched: list[dict[str, Any]] = []
    incomplete, zero = [], 0
    for name, model in _ok(b).items():
        complete, z, _ = _trace(model, origins, y, s["season_length"], s["horizon"], b["metric"], mismatched)
        zero += z
        if not complete:
            incomplete.append(name)
    by = {o["index"]: o for o in b["origins"]}
    transform_mismatch = [o["index"] for o in origins
                          if o["index"] not in by or not _transform_ok(by[o["index"]]["transform"], y[:o["n_train"]],
                                                                       s["season_length"], b["transform"])]
    prereg_ok = b["metric"] == b["prereg"].get("primary_metric")
    locked = b["prereg"].get("locked")
    transform_locked = isinstance(locked, dict) and b["transform"] == locked.get("transform")
    details = {"missing": missing, "not_ok": not_ok, "incomplete": incomplete, "mismatched": mismatched,
               "transform_mismatch": transform_mismatch, "metric_matches_prereg": prereg_ok,
               "transform_matches_prereg": transform_locked, "n_models": len(b["models"]), "n_origins": len(origins),
               "metric": b["metric"]}
    if b["metric"] == "smape":
        details["n_smape_zero_terms"] = zero
    problems = []
    if missing or not_ok:
        problems.append("required baselines missing or not ok: " + ", ".join(missing + not_ok))
    if incomplete:
        problems.append("models without a full forecast at every origin: " + ", ".join(incomplete))
    if mismatched:
        problems.append("scores, scales or summaries that differ from the recomputation: "
                        + ", ".join(sorted({x["model"] for x in mismatched})))
    if transform_mismatch:
        problems.append(f"{len(transform_mismatch)} origins whose transform is not their own training window's")
    if not prereg_ok:
        problems.append("the metric is not the pre-registered one")
    if not transform_locked:
        problems.append("the transform is not the pre-registered one")
    if problems:
        return _result("fc.baselines_present", "fail", "; ".join(problems), details)
    return _result("fc.baselines_present", "pass", f"{len(_ok(b))} models traced over {len(origins)} origins", details)


@_guarded("fc.rolling_origin_used")
def check_rolling_origin_used(backtest: Any, spec: Any) -> dict[str, Any]:
    b = _backtest(backtest)
    s = _spec(spec)
    mismatched = []
    if [_origin_record(o) for o in b["origins"]] != s["origins"]:
        mismatched.append("origins")
    for field in ("horizon", "season_length"):
        if b[field] != s[field]:
            mismatched.append(field)
    starts = {o.get("train_start") for o in b["origins"]}
    if s.get("scheme") != SCHEME or len(starts) != 1 or starts != {s["origins"][0].get("train_start")}:
        mismatched.append("scheme")
    details = {"mismatched": mismatched, "n_origins": len(b["origins"])}
    if mismatched:
        return _result("fc.rolling_origin_used", "fail",
                       "the baselines were not backtested on the locked expanding rolling origins: " + ", ".join(mismatched),
                       details)
    return _result("fc.rolling_origin_used", "pass", "the baselines use the locked rolling origins", details)


@_guarded("fc.same_windows_as_baselines")
def check_same_windows_as_baselines(candidates: Any, baselines: Any, rows: Any, diagnostics: Any) -> dict[str, Any]:
    c = _backtest(candidates, "candidates")
    b = _backtest(baselines, "baselines")
    y, _ = _staged(rows, diagnostics)
    mismatched = [f for f in ("origins", "horizon", "season_length", "metric", "transform", "prereg") if c[f] != b[f]]
    order = c["prereg"].get("locked", {}).get("complexity_order") if isinstance(c["prereg"].get("locked"), dict) else None
    _need(isinstance(order, list), "backtest_invalid", "prereg")
    base_names = {m["name"] for m in b["models"]}
    names = [m["name"] for m in c["models"]]
    not_in_order = [n for n in names if n not in order]
    reused = [n for n in names if n in base_names]
    origins = b["origins"]
    for o in origins:
        _need(1 <= o["n_train"] and o["n_train"] + b["horizon"] <= len(y), "backtest_invalid", "origins")
    traced: list[dict[str, Any]] = []
    incomplete, points, zero = [], {}, 0
    for name, model in _ok(c).items():
        complete, z, pts = _trace(model, origins, y, b["season_length"], b["horizon"], b["metric"], traced)
        zero += z
        points[name] = pts
        if not complete:
            incomplete.append(name)
    ensemble = None
    ens = _ok(c).get("ensemble_mean")
    members_ok = {**_ok(b), **_ok(c)}
    listed = {m["name"]: m for m in c["models"]}.get("ensemble_mean")
    if listed is not None and listed["status"] == "failed" and all(n in members_ok for n in ENSEMBLE_MEMBERS):
        ensemble = "failed_with_members_ok"                     # C9: failed only when a member is not ok
    if ens is not None:
        if ens.get("members") != list(ENSEMBLE_MEMBERS):
            ensemble = "members_not_preregistered"
        elif any(name not in members_ok for name in ENSEMBLE_MEMBERS):
            ensemble = "member_not_ok"
        elif "ensemble_mean" not in incomplete:
            pts = {n: {p["index"]: p["point"] for p in members_ok[n]["per_origin"]} for n in ENSEMBLE_MEMBERS}
            for o in origins:
                i = o["index"]
                if any(i not in pts[n] or len(pts[n][i]) != b["horizon"] for n in ENSEMBLE_MEMBERS):
                    ensemble = "member_not_ok"
                    break
                mean = np.mean([pts[n][i] for n in ENSEMBLE_MEMBERS], axis=0)
                if not all(_close(a, float(v)) for a, v in zip(points["ensemble_mean"][i], mean, strict=True)):
                    ensemble = "points_not_the_members_mean"
                    break
    details = {"mismatched": mismatched, "not_in_order": not_in_order, "baseline_names": reused, "incomplete": incomplete,
               "traced_mismatched": traced, "ensemble": ensemble, "n_models": len(c["models"])}
    if c["metric"] == "smape":
        details["n_smape_zero_terms"] = zero
    problems = []
    if mismatched:
        problems.append("differs from the baselines in " + ", ".join(mismatched))
    if not_in_order or reused:
        problems.append("candidate names outside the locked order or reusing a baseline name: "
                        + ", ".join(not_in_order + reused))
    if incomplete:
        problems.append("models without a full forecast at every origin: " + ", ".join(incomplete))
    if traced:
        problems.append("scores that differ from the recomputation: " + ", ".join(sorted({x["model"] for x in traced})))
    if ensemble:
        problems.append("ensemble_mean: " + ensemble.replace("_", " "))
    if problems:
        return _result("fc.same_windows_as_baselines", "fail", "; ".join(problems), details)
    return _result("fc.same_windows_as_baselines", "pass", f"{len(_ok(c))} candidates on the baselines' origins", details)


# --- the selection --------------------------------------------------------------------------------------------------------------


def _pool(baselines: Any, candidates: Any, metric: Any) -> tuple[dict[str, np.ndarray], list[str], int]:
    """The ``ok`` models' per-origin scores of both backtests, in pooled order, on the baselines' origins."""
    b = _backtest(baselines, "baselines")
    backtests = [b] if candidates is None else [b, _backtest(candidates, "candidates")]
    _need(all(x["metric"] == metric for x in backtests), "backtest_invalid", "metric")
    indices = [o["index"] for o in b["origins"]]
    scores: dict[str, np.ndarray] = {}
    for x in backtests:
        _need([o["index"] for o in x["origins"]] == indices, "backtest_invalid", "origins")
        for name, model in _ok(x).items():
            _need(name not in scores, "backtest_invalid", "models")
            scores[name] = _per_origin_scores(model, indices)
    _need(len(scores) > 0, "backtest_invalid", "models")
    return scores, list(scores), len(indices)


def _tied(means: dict[str, float]) -> list[str]:
    low = min(means.values())
    return [n for n, v in means.items() if v <= low + RTOL * max(1.0, abs(low))]


@_guarded("fc.beats_seasonal_naive")
def check_beats_seasonal_naive(baselines: Any, candidates: Any, metric: Any) -> dict[str, Any]:
    scores, names, w = _pool(baselines, candidates, metric)
    for bench in BENCHMARKS:
        _need(bench in scores, "backtest_invalid", "models")
    means = {n: float(np.mean(s)) for n, s in scores.items()}
    tied = _tied(means)
    tied_bench = [n for n in tied if n in BENCHMARKS]
    best = tied_bench[0] if tied_bench else tied[0]
    margins: dict[str, dict[str, Any]] = {}
    beaten = not tied_bench
    for bench in BENCHMARKS:
        if bench == best:
            margins[bench] = {"mean_diff": 0.0, "se": 0.0, "margin_in_se": None}
            continue
        mean_d, se = _paired(scores[bench], scores[best])
        margins[bench] = {"mean_diff": mean_d, "se": se, "margin_in_se": mean_d / se if se > 0 else None}
    for top in [] if tied_bench else tied:                      # a tie for best: the margin against every tied model, so the
        for bench in BENCHMARKS:                                # outcome never depends on the artifact's listing order
            mean_d, se = _paired(scores[bench], scores[top])
            if not mean_d > BEAT_SE * se + RTOL * max(1.0, abs(mean_d)):
                beaten = False
    details = {"best": best, "W": w, "benchmarks": margins, "beat_se": BEAT_SE, "n_models": len(names)}
    if beaten:
        return _result("fc.beats_seasonal_naive", "pass",
                       f"{best} beats naive, seasonal naive and drift by more than two standard errors at this horizon", details)
    return _result("fc.beats_seasonal_naive", "fail", BEATS_FAIL, details)


def one_se_choice(scores: dict[str, np.ndarray], order: list[str]) -> tuple[str, list[str], dict[str, float]]:
    """The 1-SE rule (18.3): (best, the models within one SE of it in ``order``, each model's SE of its difference)."""
    means = {n: float(np.mean(s)) for n, s in scores.items()}
    best = min(_tied(means), key=order.index)
    within, ses = [], {}
    for name in sorted(scores, key=order.index):
        if name == best:
            within.append(name)
            ses[name] = 0.0
            continue
        mean_d, se = _paired(scores[name], scores[best])
        ses[name] = se
        if mean_d <= se + RTOL * max(1.0, abs(mean_d)):
            within.append(name)
    return best, within, ses


@_guarded("fc.selection_rule_followed")
def check_selection_rule_followed(choice: Any, baselines: Any, candidates: Any, metric: Any, rule: Any,
                                  complexity_order: Any) -> dict[str, Any]:
    if rule != RULE:
        raise CheckError("rule_unknown", "rule")
    _need(isinstance(complexity_order, list) and all(isinstance(n, str) for n in complexity_order), "backtest_invalid",
          "complexity_order")
    scores, _, w = _pool(baselines, candidates, metric)
    _need(all(n in complexity_order for n in scores), "backtest_invalid", "complexity_order")
    _need(isinstance(choice, dict) and isinstance(choice.get("selected"), dict), "choice_invalid", "selected")
    selected, rule_id = choice["selected"].get("model"), choice.get("rule_id")
    _need(isinstance(selected, str) and isinstance(rule_id, str), "choice_invalid", "selected")
    best, within, ses = one_se_choice(scores, complexity_order)
    expected = within[0]
    details = {"expected": expected, "best": best, "within_one_se": within, "W": w,
               "means": {n: float(np.mean(s)) for n, s in scores.items()}, "ses": ses, "selected": selected}
    if selected == expected and rule_id == rule:
        return _result("fc.selection_rule_followed", "pass", f"{expected} is the simplest model within one SE of {best}", details)
    return _result("fc.selection_rule_followed", "fail",
                   f"the pre-registered rule gives {expected} (the simplest model within one standard error of {best}), "
                   f"not {selected}" + ("" if rule_id == rule else "; the choice names another rule"), details)


# --- the forecast ------------------------------------------------------------------------------------------------------------


def _forecast_frame(forecast: Any, d: dict[str, Any]) -> tuple[pd.DataFrame, list[pd.Timestamp]]:
    _need(isinstance(forecast, pd.DataFrame), "forecast_invalid", "forecast")
    tc = d["time_column"]
    _need(tc in forecast.columns and "forecast" in forecast.columns, "forecast_invalid", "columns")
    try:
        times = list(pd.to_datetime(forecast[tc], utc=True))
    except (ValueError, TypeError, OverflowError) as error:
        raise CheckError("forecast_invalid", "time_column") from error
    _need(not any(pd.isna(t) for t in times), "forecast_invalid", "time_column")
    return forecast, times


def _future(d: dict[str, Any], h: int) -> list[str]:
    return [_fmt(t) for t in pd.date_range(d["grid"][-1], periods=h + 1, freq=d["offset"])[1:]]


def _numbers(frame: pd.DataFrame, column: str) -> np.ndarray:
    try:
        return pd.to_numeric(frame[column], errors="raise").astype(float).to_numpy()
    except (ValueError, TypeError) as error:
        raise CheckError("forecast_invalid", column) from error


@_guarded("fc.horizon_matches")
def check_horizon_matches(forecast: Any, diagnostics: Any, horizon: Any) -> dict[str, Any]:
    d = _diagnostics(diagnostics)
    _need(_is_int(horizon) and horizon >= 1, "forecast_invalid", "horizon")
    frame, times = _forecast_frame(forecast, d)
    values = _numbers(frame, "forecast")
    rows_ok = len(frame) == horizon
    times_ok = rows_ok and [_fmt(t) for t in times] == _future(d, horizon)
    finite = bool(np.isfinite(values).all())
    details = {"n_rows": len(frame), "horizon": horizon, "times_match": times_ok, "finite": finite}
    if rows_ok and times_ok and finite:
        return _result("fc.horizon_matches", "pass", f"{horizon} forecast rows on the grid after the history", details)
    problems = [p for p, bad in ((f"{len(frame)} rows, not {horizon}", not rows_ok),
                                 ("the times are not the grid points after the history", rows_ok and not times_ok),
                                 ("a forecast value is not finite", not finite)) if bad]
    return _result("fc.horizon_matches", "fail", "; ".join(problems), details)


def level_column(level: float) -> str:
    """``p`` of ``lo_<p>``/``hi_<p>``: the level x 100 by ``%g``, with ``.`` as ``_``."""
    return ("%g" % (level * 100)).replace(".", "_")


def level_key(level: float) -> str:
    """The JSON key of a level: its shortest ``repr``."""
    return repr(float(level))


def conformal_rank(n: int, level: float) -> int:
    """``ceil((N + 1) level)``, exactly (18.13 C10)."""
    return math.ceil((n + 1) * Fraction(str(level)))


def coverage_band(level: float, w: int, tolerance: float) -> float:
    """The half-width of rule (iv)'s band for model intervals (18.13 Q2, C4)."""
    return max(tolerance, Z_BAND * math.sqrt(level * (1 - level) / w))


def _step_mean(b: np.ndarray, rows: list[int], k: int) -> float:
    vals = b[rows, k]
    vals = vals[~np.isnan(vals)]
    _need(len(vals) > 0, "metric_undefined", "conformal")
    s = float(np.mean(vals))
    _need(s > 0, "metric_undefined", "conformal")
    return s


def _conformal_q(b: np.ndarray, cal: list[int], level: float) -> tuple[float, int]:
    """q at ``level`` over calibration origins ``cal`` (rows of b), each score over the other calibration origins' step mean."""
    scores = []
    for i in cal:
        others = [j for j in cal if j != i]
        for k in range(b.shape[1]):
            if not np.isnan(b[i, k]):
                scores.append(b[i, k] / _step_mean(b, others, k))
    n = len(scores)
    rho = conformal_rank(n, level)
    return (sorted(scores)[rho - 1] if rho <= n else math.inf), n


def _checks_record(c: Any) -> dict[str, Any]:
    code = "forecast_checks_invalid"
    _need(isinstance(c, dict), code, "checks")
    _need(isinstance(c.get("prereg"), dict) and isinstance(c.get("model"), str), code, "model")
    t = c.get("transform")
    _need(isinstance(t, dict) and t.get("kind") in ("none", "log", "box_cox") and t.get("fallback") in FALLBACKS
          and (t.get("lambda") is None or _is_num(t.get("lambda"))), code, "transform")
    _need(_is_int(c.get("n_params")) and c["n_params"] >= 0, code, "n_params")
    _need(c.get("model_spec") is None or isinstance(c.get("model_spec"), dict), code, "model_spec")
    _need(c.get("interval_method") in ("model", "conformal"), code, "interval_method")
    _need(isinstance(c.get("levels"), list) and all(_is_num(v) for v in c["levels"]), code, "levels")
    _need(isinstance(c.get("coverage"), dict) and all(_is_num(v) for v in c["coverage"].values()), code, "coverage")
    lb = c.get("ljung_box")
    _need(isinstance(lb, dict) and _is_int(lb.get("lags")) and _is_int(lb.get("df")) and _is_num(lb.get("statistic"))
          and _is_num(lb.get("p_value")), code, "ljung_box")
    return c


@_guarded("fc.interval_coverage")
def check_interval_coverage(forecast: Any, checks: Any, choice: Any, baselines: Any, candidates: Any, rows: Any,
                            diagnostics: Any, levels: Any, tolerance: Any, calibration: Any) -> dict[str, Any]:
    if calibration != CALIBRATION:
        raise CheckError("forecast_checks_invalid", "calibration")
    _need(isinstance(levels, list) and levels and all(_is_num(v) and 0 < v < 1 for v in levels), "forecast_checks_invalid",
          "levels")
    _need(_is_num(tolerance) and tolerance >= 0, "forecast_checks_invalid", "tolerance")
    c = _checks_record(checks)
    _need(isinstance(choice, dict) and isinstance(choice.get("selected"), dict)
          and isinstance(choice["selected"].get("model"), str), "choice_invalid", "selected")
    chosen = choice["selected"]["model"]
    b = _backtest(baselines, "baselines")
    pool = {**_ok(b), **(_ok(_backtest(candidates, "candidates")) if candidates is not None else {})}
    _need(chosen in pool, "backtest_invalid", "models")
    record = pool[chosen]
    y, d = _staged(rows, diagnostics)
    frame, _ = _forecast_frame(forecast, d)
    h, m = b["horizon"], b["season_length"]
    _need(len(frame) == h, "forecast_invalid", "horizon")
    point = _numbers(frame, "forecast")
    origins = b["origins"]
    per = {p["index"]: p for p in record["per_origin"]}
    _need(all(o["index"] in per and len(per[o["index"]]["point"]) == h for o in origins), "backtest_invalid", "per_origin")
    for o in origins:
        _need(1 <= o["n_train"] and o["n_train"] + h <= len(y), "backtest_invalid", "origins")
    w = len(origins)
    actual = np.array([y[o["n_train"]:o["n_train"] + h] for o in origins])
    yhat = np.array([per[o["index"]]["point"] for o in origins], dtype=float)
    present = ~np.isnan(actual)
    keys = [level_key(lv) for lv in levels]
    failures: list[dict[str, Any]] = []
    # the model's own per-origin intervals, when complete
    model_cov: dict[str, float] | None = {}
    for key in keys:
        lo, hi = [], []
        for o in origins:
            iv = per[o["index"]].get("intervals")
            band = iv.get(key) if isinstance(iv, dict) else None
            if not (isinstance(band, dict) and isinstance(band.get("lo"), list) and isinstance(band.get("hi"), list)
                    and len(band["lo"]) == len(band["hi"]) == h and all(_is_num(v) for v in band["lo"] + band["hi"])):
                model_cov = None
                break
            lo.append(band["lo"])
            hi.append(band["hi"])
        if model_cov is None:
            break
        inside = (np.array(lo) <= actual) & (actual <= np.array(hi))
        model_cov[key] = float(inside[present].mean()) if present.any() else math.nan
    bands = {key: coverage_band(lv, w, tolerance) for lv, key in zip(levels, keys, strict=True)}
    in_band = model_cov is not None and all(not math.isnan(model_cov[k]) and abs(model_cov[k] - lv) <= bands[k]
                                            for lv, k in zip(levels, keys, strict=True))
    expected = "model" if in_band else "conformal"
    coverage: dict[str, float] = {}
    uncalibratable: list[str] = []
    want_lo: dict[str, np.ndarray] = {}
    want_hi: dict[str, np.ndarray] = {}
    if expected == "model":
        coverage = dict(model_cov)                                           # type: ignore[arg-type]
    else:
        scales = np.array([scale(y, o["n_train"], m, "mase") for o in origins])
        bmat = np.where(present, np.abs(actual - yhat), np.nan) / scales[:, None]
        a_full = scale(y, len(y), m, "mase")
        everyone = list(range(w))
        for lv, key in zip(levels, keys, strict=True):
            q, _ = _conformal_q(bmat, everyone, lv)
            half = np.array([q * _step_mean(bmat, everyone, k) * a_full if math.isfinite(q) else math.inf for k in range(h)])
            want_lo[key], want_hi[key] = point - half, point + half
            covered, total, loo_inf = 0, 0, not math.isfinite(q)
            for j in everyone:
                rest = [i for i in everyone if i != j]
                qj, _ = _conformal_q(bmat, rest, lv)
                loo_inf = loo_inf or not math.isfinite(qj)
                for k in range(h):
                    if present[j, k]:
                        total += 1
                        covered += bool(bmat[j, k] <= qj * _step_mean(bmat, rest, k))
            _need(total > 0, "metric_undefined", "conformal")
            coverage[key] = covered / total
            if loo_inf:
                uncalibratable.append(key)
    # (i) the forecast's bounds
    bounds: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for lv, key in zip(levels, keys, strict=True):
        p = level_column(lv)
        if f"lo_{p}" not in frame.columns or f"hi_{p}" not in frame.columns:
            failures.append({"rule": "bounds_present", "level": key})
            continue
        lo, hi = _numbers(frame, f"lo_{p}"), _numbers(frame, f"hi_{p}")
        infinite_ok = expected == "conformal" and key in want_lo and not np.isfinite(want_hi[key]).all()
        if not infinite_ok and not (np.isfinite(lo).all() and np.isfinite(hi).all()):
            failures.append({"rule": "bounds_finite", "level": key})
        if np.isnan(lo).any() or np.isnan(hi).any() or not ((lo <= point) & (point <= hi)).all():
            failures.append({"rule": "bounds_order", "level": key})
        bounds[key] = (lo, hi)
        if expected == "conformal" and c["interval_method"] == "conformal" and key in want_lo:
            same = all(_close(float(a), float(v)) for a, v in zip(lo, want_lo[key], strict=True)) and all(
                _close(float(a), float(v)) for a, v in zip(hi, want_hi[key], strict=True))
            if not same:
                failures.append({"rule": "conformal_bounds", "level": key})
    ranked = sorted(zip(levels, keys, strict=True))
    for (_, k1), (_, k2) in zip(ranked, ranked[1:], strict=False):
        if k1 in bounds and k2 in bounds and not (
                (bounds[k2][0] <= bounds[k1][0]).all() and (bounds[k1][1] <= bounds[k2][1]).all()):
            failures.append({"rule": "nested"})
            break
    if c["interval_method"] != expected:
        failures.append({"rule": "interval_method"})
    if c["model"] != chosen:
        failures.append({"rule": "model"})
    if [float(v) for v in c["levels"]] != [float(v) for v in levels]:
        failures.append({"rule": "levels"})
    for key in keys:
        if not _close(c["coverage"].get(key), coverage[key]):
            failures.append({"rule": "coverage_reported", "level": key})
    if expected == "model":
        failures += [{"rule": "band", "level": k} for lv, k in zip(levels, keys, strict=True) if abs(coverage[k] - lv) > bands[k]]
    failures += [{"rule": "uncalibratable", "level": k} for k in uncalibratable]
    details = {"interval_method": c["interval_method"], "expected_method": expected, "coverage": coverage,
               "band": bands if expected == "model" else None, "uncalibratable": uncalibratable, "W": w,
               "failures": failures}
    if failures:
        rules = ", ".join(sorted({f["rule"] for f in failures}))
        return _result("fc.interval_coverage", "fail", f"the intervals fail: {rules}", details)
    return _result("fc.interval_coverage", "pass", f"{expected} intervals; coverage recomputed over {w} origins", details)


# --- the residuals ------------------------------------------------------------------------------------------------------------


def ljung_box_lags(m: int, t_n: int, seasons: int, nonseasonal_lags: int, max_lag_share: float) -> int:
    """L: ``seasons * m`` when m >= 2, else ``nonseasonal_lags``, capped at ``floor(max_lag_share * T_n)`` (exactly)."""
    lags = seasons * m if m >= 2 else nonseasonal_lags
    return min(lags, math.floor(Fraction(str(max_lag_share)) * t_n))


def model_k(model: str, spec: Any) -> int:
    """K of 18.13 Q3 from the model and its ``model_spec``. ``ensemble_mean``'s spec is ``{kind: ensemble, members:
    {ets_auto: <ets>, arima_auto: <arima>}}`` (theta's spec is null, K 1); its K is the largest member K (review w31)."""
    code = "forecast_checks_invalid"
    if model == "ensemble_mean":
        _need(isinstance(spec, dict) and set(spec) == {"kind", "members"} and spec["kind"] == "ensemble"
              and isinstance(spec["members"], dict) and set(spec["members"]) == {"ets_auto", "arima_auto"}, code, "model_spec")
        return max(model_k("ets_auto", spec["members"]["ets_auto"]), model_k("arima_auto", spec["members"]["arima_auto"]), 1)
    if model in ZERO_K:
        _need(spec is None, code, "model_spec")
        return 0
    if model == "theta":
        _need(spec is None, code, "model_spec")
        return 1
    if model in ("ets_auto", "mstl_ets"):
        _need(isinstance(spec, dict) and spec.get("kind") == "ets" and spec.get("error") in ("add", "mul")
              and spec.get("trend") in ("none", "add") and isinstance(spec.get("damped"), bool)
              and spec.get("seasonal") in ("none", "add", "mul") and not (spec["damped"] and spec["trend"] == "none"),
              code, "model_spec")
        return 1 + (spec["trend"] == "add") + (spec["seasonal"] != "none") + spec["damped"]
    if model == "arima_auto":
        orders = ("p", "d", "q", "P", "D", "Q", "m")
        _need(isinstance(spec, dict) and spec.get("kind") == "arima"
              and all(_is_int(spec.get(k)) and spec[k] >= 0 for k in orders) and spec["m"] >= 1
              and isinstance(spec.get("constant"), bool), code, "model_spec")
        return spec["p"] + spec["q"] + spec["P"] + spec["Q"]
    raise CheckError(code, "model")


def _transformed(y: np.ndarray, t: dict[str, Any]) -> np.ndarray:
    if t["kind"] == "none":
        return y
    present = y[~np.isnan(y)]
    _need(bool((present > 0).all()), "metric_undefined", "transform")
    if t["kind"] == "log":
        return np.log(y)
    lam = t["lambda"]
    _need(_is_num(lam), "forecast_checks_invalid", "transform")
    return np.log(y) if lam == 0 else (y ** lam - 1) / lam


@_guarded("fc.residual_autocorrelation")
def check_residual_autocorrelation(fitted: Any, rows: Any, checks: Any, diagnostics: Any, test: Any, season_length: Any,
                                   seasons: Any, nonseasonal_lags: Any, max_lag_share: Any, fitdf: Any,
                                   alpha: Any) -> dict[str, Any]:
    if test != "ljung_box":
        raise CheckError("forecast_checks_invalid", "test")
    if fitdf != "model":
        raise CheckError("forecast_checks_invalid", "fitdf")
    for name, value in (("season_length", season_length), ("seasons", seasons), ("nonseasonal_lags", nonseasonal_lags)):
        _need(_is_int(value) and value >= 1, "forecast_checks_invalid", name)
    _need(_is_num(max_lag_share) and 0 < max_lag_share <= 1 and _is_num(alpha) and 0 < alpha < 1, "forecast_checks_invalid",
          "max_lag_share")
    c = _checks_record(checks)
    k = model_k(c["model"], c["model_spec"])
    y, d = _staged(rows, diagnostics)
    _need(isinstance(fitted, pd.DataFrame) and d["time_column"] in fitted.columns and "fitted" in fitted.columns,
          "forecast_invalid", "fitted")
    try:
        times = pd.DatetimeIndex(pd.to_datetime(fitted[d["time_column"]], utc=True))
    except (ValueError, TypeError, OverflowError) as error:
        raise CheckError("forecast_invalid", "time_column") from error
    _need(len(times) == len(y) and times.is_unique and bool(times.isin(d["grid"]).all()), "forecast_invalid", "time_column")
    values = _numbers(fitted, "fitted")
    fit = np.full(len(y), np.nan)
    fit[d["grid"].get_indexer(times)] = values
    nulls = np.isnan(fit)
    lead = int(np.argmin(nulls)) if not nulls.all() else len(fit)
    _need(not nulls[lead:].any() and bool(np.isfinite(fit[lead:]).all()), "forecast_invalid", "fitted")
    locked = c["prereg"].get("locked", {}).get("transform") if isinstance(c["prereg"].get("locked"), dict) else None
    _need(locked in TRANSFORMS, "forecast_checks_invalid", "prereg")
    kind = {"box_cox_auto": "box_cox_auto", "log": "log", "none": "none"}[locked]
    transform_ok = _transform_ok(c["transform"], y, d["season_length"], kind)
    e = _transformed(y, c["transform"]) - fit
    keep = ~np.isnan(e)
    t_n = int(keep.sum())
    lags = ljung_box_lags(season_length, t_n, seasons, nonseasonal_lags, max_lag_share)
    df = lags - k
    if df < 1:
        error = CheckError("lags_too_few", "ljung_box")
        error.extra = {"L": lags, "K": k, "T_n": t_n}                         # type: ignore[attr-defined]
        raise error
    centred = e - float(np.mean(e[keep]))
    den = float(np.nansum(centred ** 2))
    _need(den > 0, "metric_undefined", "residuals")
    q = 0.0
    for lag in range(1, lags + 1):
        r = float(np.nansum(centred[:-lag] * centred[lag:])) / den
        q += r * r / (t_n - lag)
    q *= t_n * (t_n + 2)
    p = float(stats.chi2.sf(q, df))
    lb = c["ljung_box"]
    reported = lb["lags"] == lags and lb["df"] == df and _close(lb["statistic"], q) and abs(lb["p_value"] - p) <= RTOL
    details = {"statistic": q, "p_value": p, "lags": lags, "df": df, "K": k, "T_n": t_n, "alpha": alpha,
               "n_params_matches": c["n_params"] == k, "transform_matches": transform_ok, "reported_matches": reported,
               "model": c["model"]}
    problems = [text for text, bad in (
        (f"the residuals are autocorrelated (Ljung-Box p {p:.3g} below {alpha:g} at {lags} lags, df {df})", p < alpha),
        (f"n_params is not the model's K ({k})", not details["n_params_matches"]),
        ("the full-history transform is not the locked recipe", not transform_ok),
        ("the reported Ljung-Box figures differ from the recomputation", not reported)) if bad]
    if problems:
        return _result("fc.residual_autocorrelation", "fail", "; ".join(problems), details)
    return _result("fc.residual_autocorrelation", "pass", f"no residual autocorrelation at {lags} lags (p {p:.3g})", details)
