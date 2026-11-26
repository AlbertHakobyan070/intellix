---
name: ts.diagnostics
version: 1.0.0
description: Read one series on its regular time grid (frequency, gaps, duplicates, season length), describe its trend, seasonality, stationarity and outliers, and let the platform recompute the grid, the history and the outlier share from the staged rows and gate a series too irregular or too short to forecast.
provides:
  checks: [checks/diagnostics_checks.py]
  templates: [templates/ts_diagnostics.v1.schema.json]
loads_for: [ts.forecast_univariate, ts.diagnostics, ts.anomaly_detection]
desk: analyst.time_series
---

# ts.diagnostics

A forecast is only as good as the series under it. This pack fixes how the diagnostics step reads the series and writes
`ts_diagnostics.v1`, and the three checks the platform runs on it. The checks run on the platform, in the step's acceptance,
on the staged rows: they rebuild the grid and recount everything themselves, so a number written here that differs from theirs
fails. Do not re-implement them; follow the rules below exactly so that your numbers equal theirs.

The kernel image has numpy, pandas 3.1, scipy and statsmodels 0.15.0. There is no statsforecast, darts or pmdarima.

## 1. The grid (the checks' rule; write exactly what it gives)

- **Times.** `pandas.to_datetime(df[time_column], utc=True)`. A naive time is UTC; an offset is converted. Rows with a null time
  fail `fc.regular_frequency`. Times with a UTC offset are converted to UTC, so a daily or coarser series stamped at local
  midnight across a daylight-saving change is off any grid. Stamp it as dates without an offset, or in UTC.
- **The owner's `freq`** (when set) is used as given: `to_offset(freq)`. pandas 3.1 refuses the old aliases `M`, `Q`, `Y`, `A`,
  `H` and `T` (use `ME`/`MS`, `QE`/`QS`, `YE`/`YS`, `h`, `min`); a refused alias is `error` `freq_invalid`. Every time must lie
  on `date_range(first, last, freq)`. A `freq` coarser than the series' span gives an empty grid, which is `freq_invalid`.
- **Inferred** (no owner `freq`): the first of these whose `date_range(first, last, freq)` contains every observed time:
  `YS-JAN` … `YS-DEC`, `YE-JAN` … `YE-DEC`, `QS-JAN`, `QS-FEB`, `QS-MAR`, `QE-DEC`, `QE-JAN`, `QE-FEB`, `MS`, `ME`, `W-MON` …
  `W-SUN`, `B`, then the fixed step `to_offset(modal difference)`. The modal difference is the most common positive difference
  between consecutive unique times (the smallest when modes tie). Never call `infer_freq`: it returns None on one gap. A step
  under one second, a grid point that is not a whole second (a `1500ms` step), or no candidate at all, is `freq_invalid`. A monthly or quarterly series stamped mid-period (on the 15th)
  has no candidate: stamp each value at the start (MS/QS) or end (ME/QE) of its period.
- **`freq`** is written as `to_offset(...).freqstr`. The owner's `QE` is written `QE-DEC`, `W` is `W-SUN`. pandas 3.1 writes a
  fixed step in its largest whole unit, so an inferred daily series is **`24h`**, hourly `h` and 15-minute `15min`. The owner's
  `D` stays `D`.
- **Counts.** `n_obs` is the grid's length. `n_present` counts the grid points with at least one non-null value. `n_missing` is
  `n_obs - n_present`, and `gap_share` is `n_missing / n_obs`. `n_duplicated` counts the times that occur more than once.
  `time_start` and `time_end` are the grid's ends as `%Y-%m-%dT%H:%M:%SZ`.

```python
grid = pd.date_range(t.dropna().min(), t.dropna().max(), freq=freq)       # t = pd.to_datetime(df[time_column], utc=True)
n_present = int(grid.isin(t[df[value_column].notna()]).sum())
```

**Season length `m`.** It is the owner's `season_length` when set (`season_length_source: owner`). Otherwise
(`inferred`) it must be one of these candidates:
- 1 (non-seasonal), always;
- `MS`/`ME` 12, `QS`/`QE` 4, `W-<DAY>` 52, `B` 5, `YS`/`YE` none;
- for a fixed step Δ, `c/Δ` for each cycle c in (1 min, 1 h, 1 day, 7 days, 365 days) where that is a whole number of at
  least 2. Daily gives 7 and 365; hourly 24, 168 and 8760.

An inferred m must also fit the history, `n_obs >= min_seasons · m` (2 seasons): with 500 daily points, 365 does not fit and 7
does. Pick it from the STL seasonal strength at each fitting candidate, and say why.

**Duplicated times gate the run.** Do not aggregate them, not even exact duplicate rows. Sum, mean or last depends on whether
the series is a flow or a stock, and that choice is the owner's.

## 2. Gaps

Fill gaps explicitly, never silently. `gap_fill.method` is one of `none`, `linear`, `seasonal_naive` or `carry_forward`, and
`n_filled` counts the filled points. Never fill with zeros: a count that was not recorded is not a zero. The fill serves models
that need a complete series. The platform's checks always score against the staged values, and leave a gap out.

## 3. Description (descriptive; the checks do not recompute it)

- **STL** (Cleveland et al. 1990) at period m, when m >= 2 and the series holds two seasons. The strengths of FPP3 §4.3 are
  `max(0, 1 - var(R)/var(S + R))` for the season and `max(0, 1 - var(R)/var(T + R))` for the trend. Otherwise `stl: null`.
- **Stationarity**: ADF (`statsmodels.tsa.stattools.adfuller`, null: a unit root) with KPSS (`kpss`, null: stationarity;
  `regression` `c` or `ct`) at 5 % (Kwiatkowski et al. 1992). The four cases are:
  - ADF rejects and KPSS does not: `stationary`;
  - ADF does not reject and KPSS does: `non_stationary`;
  - neither rejects: `trend_stationary` (remove the trend);
  - both reject: `difference_stationary` (difference it).
- **`box_cox_lambda`** is the Guerrero value over the whole series (§5; `descriptive: true`). Never apply it inside a backtest:
  each origin estimates its own λ on its training window.

## 4. The outlier scan (`fc.outlier_share`, `outliers.method: remainder_mad`)

This is a robust seasonal remainder, computed on the grid in time order, with gaps as NaN. Write the `n_flagged` it gives.

1. **The scan's season and window.** Take `w = m` when m is odd, else `m + 1`. When `m >= 2` and `n_obs - 2·(w // 2) >= 3m`,
   `m_scan = m`. Otherwise `m_scan = 1` and `w = 7`.
2. **The trend.** `trend_t` is the median of the `w - 1` neighbours of t, **leaving t itself out**, over the present values. t
   is scored only when it is present, its whole window lies on the grid, and at least `ceil((w - 1)/2)` neighbours are
   present.
3. **The remainder.** `d_t = y_t - trend_t`. When `m_scan >= 2`, subtract the median of the scored `d` at the same position
   `t mod m` (counted from the grid start). The result is `r`.
4. **The flag.** A point is flagged when `|r - median(r)| > 3 · 1.4826 · MAD(r)`, with one MAD over all scored points. The
   check warns when `n_flagged / n_scored > max_share` (0.05). MAD 0, or nothing scored, is `metric_undefined`.

Why not a rolling Hampel filter: its window median is often the centre point itself, which shrinks the MAD so that a plain random
walk always warns. Inside the window, a seasonal swing inflates the MAD, so seasonal spikes are never flagged (M5b 18.13 Q5).
Name the flagged points' treatment in the report. Never fix an outlier on the whole series and then backtest on it.

## 5. The Guerrero λ (`guerrero_grid`)

The same recipe runs per backtest origin in ts.forecasting, and its check traces it there.

```python
def guerrero_lambda(y, m):                     # y: the window's values on the grid (NaN for a gap), in time order
    if np.nanmin(y) <= 0:
        return None, "non_positive_values"     # kind none, lambda null
    r = max(m, 2)
    n_sub = len(y) // r
    blocks = y[len(y) - n_sub * r:].reshape(n_sub, r)          # counted back from the end; the oldest part is dropped
    blocks = blocks[(~np.isnan(blocks)).sum(axis=1) >= 2]      # a subseries needs 2 present values
    if len(blocks) < 2:
        return None, "too_few_subseries"       # kind none, lambda null
    mu, sd = np.nanmean(blocks, axis=1), np.nanstd(blocks, axis=1, ddof=1)
    lam = np.round(np.arange(-90, 201) / 100, 2)               # -0.9 .. 2.0 by 0.01
    ratio = sd[None, :] / mu[None, :] ** (1 - lam[:, None])
    cv = ratio.std(axis=1, ddof=1) / ratio.mean(axis=1)
    return float(lam[np.argmin(cv)]), None                     # the first minimum
```

## 6. The checks

| id | on fail | rule (fail unless …) |
|---|---|---|
| `fc.regular_frequency` | gate | no null or duplicated time; with an owner `freq`, every time on its grid; `gap_share <= max_gap_share` (0.02); `time_column`, `value_column`, `freq`, `freq_source`, `season_length` and `season_length_source` as §1 says; `n_obs`, `n_present`, `n_missing`, `n_duplicated`, `gap_share`, `time_start` and `time_end` equal the recomputation; with `transform: log`, every value is above 0 |
| `fc.minimum_history` | gate | `n_obs >= min_points` (3 × horizon) and, when m >= 2, `n_obs >= min_seasons · m` (two seasons; Hyndman & Kostenko 2007). Below it, a forecast is a guess, and the owner decides |
| `fc.outlier_share` | warn | the §4 share is at most `max_share` (0.05) |

Error codes: `column_missing`, `unparseable_time`, `value_not_numeric` (a non-numeric, boolean or infinite value), `freq_invalid`,
`diagnostics_invalid` (a field the check reads is absent or of the wrong type), `metric_undefined`.

## 7. Residuals (state them)

- The STL, ADF/KPSS and Box-Cox figures are your statements. The checks cannot recompute them without statsmodels.
- `outliers.n_flagged` is not compared with the check's count. The check's own share decides the warning.
- The gap fill is your statement. The checks score against the staged values.
