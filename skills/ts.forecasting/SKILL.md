---
name: ts.forecasting
version: 1.0.0
description: Design the pre-registered rolling-origin backtest, backtest the simple benchmarks, ETS, ARIMA and the candidates on the same origins, select by the 1-SE rule, forecast with model or step-normalised conformal intervals, and let the platform recompute every score, the selection, the coverage and the Ljung-Box statistic from the staged series.
provides:
  checks: [checks/forecasting_checks.py]
  rubrics: [rubrics/forecast.v1.md]
  templates: [templates/ts_backtest_spec.v1.schema.json, templates/ts_backtest.v1.schema.json, templates/ts_forecast_checks.v1.schema.json]
loads_for: [ts.forecast_univariate, ts.forecast_ml, ts.forecast_hierarchical]
desk: analyst.time_series
---

# ts.forecasting

A forecast's numbers are evidence only when they trace to the origins that produced them. This pack fixes the backtest spec,
the two backtests and the forecast step's `residual_checks`, and the checks the platform runs on them in each step's
acceptance. The agent does not run the checks and never re-implements them; it follows the recipes below exactly, because the
checks recompute every score, scale, summary, selection, coverage figure and Ljung-Box statistic from the staged series and
compare them with what the artifacts say (equality within `1e-9 x max(1, |x|)`). Write point forecasts and bounds only, never
actuals or rows.

## 1. The origins (`ts_backtest_spec.v1`, backtest_design)

- `n` is the diagnostics' `n_obs` (the grid from `time_start` to `time_end` at `freq`), `h` the horizon, `step` the horizon,
  `m` the locked season length (1 when non-seasonal).
- Origin 1's minimum training length is `e_min = max(h, 2m, m + 8)`: two seasons, the largest AICc grid model (`m + 6`
  parameters, and AICc needs `n >= k + 2`), the horizon. For m 1 that is `max(h, 9)`.
- `W` is the owner's `n_backtest_windows` when set, else `min(8, n // (2h), (n - e_min) // h)` (the `n_windows_rule` text).
  An owner's W that leaves `e_1 < e_min` gates at `fc.backtest_windows_min`, which states the history needed, `e_min + W h`.
- Origin j (1 to W) trains on grid positions `[0, e_j)` and is tested on `[e_j, e_j + h)`, with `e_j = n - (W - j + 1) step`:
  `{index j, train_start grid[0], train_end grid[e_j - 1], test_start grid[e_j], test_end grid[e_j + h - 1], n_train e_j}`.
- Timestamps are UTC, `%Y-%m-%dT%H:%M:%SZ`.

## 2. Scores (`ts_backtest.v1`, baselines and candidates)

On the original scale. The MASE scale of origin j is the mean of `|y_t - y_{t-m}|` over training pairs `t in [m, e_j)` with both
values present; RMSSE's is the root of the mean of their squares; MAE, RMSE and sMAPE have `scale: null`. A test point whose
staged value is a gap is left out (never scored against a filled value). The origin's score is the mean over its points (RMSE
and RMSSE: the root of the mean square, divided by the scale for RMSSE); the sMAPE term is `200 |y - y_hat| / (|y| + |y_hat|)`,
and 0 when both are 0 (a convention: Hyndman & Koehler 2006 call it undefined; the report names it when it occurred). `summary`
is the mean, the sample sd (ddof 1) and n over origins. MASE below 1 beats the in-sample seasonal naive error.

## 3. The per-origin transform and the back-transform

Estimate the transform on each origin's own training window only, never on the whole series, and record it in that origin's
`transform`:

```python
grid = numpy.round(numpy.arange(-90, 201) / 100, 2)          # guerrero_grid
def guerrero(window, m):                                       # window: the training values, NaN at gaps
    v = numpy.asarray(window, float); present = v[~numpy.isnan(v)]
    if (present <= 0).any(): return {"kind": "none", "lambda": None, "fallback": "non_positive_values"}
    r = max(m, 2); k = len(v) // r
    subs = v[len(v) - k * r:].reshape(k, r)                    # complete subseries counted back from the window's end
    subs = subs[(~numpy.isnan(subs)).sum(axis=1) >= 2]
    if len(subs) < 2: return {"kind": "none", "lambda": None, "fallback": "too_few_subseries"}
    mu, sd = numpy.nanmean(subs, axis=1), numpy.nanstd(subs, axis=1, ddof=1)
    rat = sd / mu[None, :] ** (1 - grid[:, None])
    cv = rat.std(axis=1, ddof=1) / rat.mean(axis=1)
    return {"kind": "box_cox", "lambda": float(grid[numpy.argmin(cv)]), "fallback": None}
```

With `transform: log` or `none`, every origin records that kind with `lambda: null`. Box-Cox is `log(y)` at lambda 0, else
`(y^lambda - 1) / lambda`. Point forecasts are back-transformed as the **median** (the plain inverse, no bias adjustment) for
every metric; with `rmse` or `rmsse` the report names this as a limitation. The inverse needs `lambda w + 1 > 0`; otherwise
that model is `status: failed` with failure `box_cox_inverse_undefined`, never clipped. Model intervals on a transformed scale
are back-transformed bound by bound.

## 4. Models

statsmodels 0.15.0 and numpy (the image has no StatsForecast, Darts or pmdarima; the API names are verified in the image by
t4's kernel cell). Each model's `family` names its search, e.g. "statsmodels ETSModel, AICc over the 15-model grid"; no report
claims StatsForecast.

- **Baselines**, numpy: `naive` (the last value), `seasonal_naive` (the value one season back), `drift` (the last value plus k
  times the mean step of the window).
- **`ets_auto`**: `ETSModel` over error in {add, mul}, trend in {none, add, add damped}, seasonal in {none, add, mul}; a
  multiplicative error or season only when every window value is > 0; ETS(A, ., M) excluded; no multiplicative trend; a season
  only with `2 <= m <= 24` and `n_train >= 2m`. At most 15 models, chosen by AICc on each origin's window, ties to the earliest
  in this enumeration order.
- **`arima_auto`**: `SARIMAX` with d in {0, 1, 2} by repeated KPSS at 5 %, D in {0, 1} (D 1 iff the STL seasonal strength is at
  least 0.64), p, q in {0, 1, 2}, P, Q in {0, 1} when `2 <= m <= 24`, a constant when `d + D <= 1`. At most 36 models by AICc,
  ties to the earliest.
- **m > 24** (`M_DIRECT_MAX` 24): `ets_auto` and `arima_auto` run through `STLForecast(period=m)` on the seasonally adjusted
  series, the seasonal part forecast seasonal-naively, with `arima_auto`'s seasonal orders 0. `seasonal_naive` is unchanged.
- **Candidates**: `theta` (`ThetaModel`, SES with drift), `mstl_ets` (`MSTL` plus `ETSModel` on the adjusted series; it may add
  further periods from the frequency's candidates with `n_train >= 2 period`, listed in its `family`; only m is locked) and
  `ensemble_mean`, whose `members` are exactly `[ets_auto, arima_auto, theta]`: when any is not `ok` the ensemble is `failed`;
  members are never re-picked.
- A fit that fails or does not converge leaves the AICc table and is counted in `family`; if every fit fails the model is
  `status: failed` with its reason (a required baseline then retries, named).

## 5. Selection (select, `model_choice`)

The benchmarks are `naive`, `seasonal_naive` and `drift`. `fc.beats_seasonal_naive` passes only when the lowest-mean model is
not a benchmark (no benchmark tied with it) and beats each benchmark by more than two standard errors of the paired per-origin
differences; otherwise it gates: the owner is told the series has no forecastable structure beyond the simple benchmarks at
this horizon. "Continue" forecasts with `model_choice` exactly as locked. The selection rule stays the 1-SE rule:

```python
def one_se_choice(scores, order):                       # scores: {name: per-origin scores (W,)}, order: complexity_order
    means = {n: s.mean() for n, s in scores.items()}
    low = min(means.values())
    best = min((n for n, v in means.items() if v <= low + 1e-9 * max(1, abs(low))), key=order.index)
    within = []
    for name in sorted(scores, key=order.index):
        d = scores[name] - scores[best]
        se = d.std(ddof=1) / numpy.sqrt(len(d))
        if name == best or d.mean() <= se + 1e-9 * max(1, abs(d.mean())):
            within.append(name)
    return within[0]                                    # the simplest model within one SE of the best
```

`model_choice` is `method_choice.v1`: `table: backtest_selection`, `rule_id: simplest_within_one_se`, `selected: {model}`, the
other models within one SE as `alternatives`, the evaluated names in `complexity_order` as `options`, `inputs: {metric, means,
ses, n_origins}`, `digest` the sha256 hex of `jcs(inputs)`, `tie: false`, `missing_inputs: []`, `decided_by: llm`, `choice_id:
<step id>:backtest_selection`.

## 6. Intervals (forecast)

The interval method is pre-registered: **model** intervals when the chosen model's backtest record has intervals at every level
and origin and every level's per-origin coverage is inside the band `|cov - level| <= max(tolerance, 1.645 sqrt(level (1 -
level) / W))` (origins are the units); otherwise **step-normalised conformal** intervals (`conformal_recipe:
step_normalised_pooled`). The report says which ran and why.

Conformal, with `a_i` origin i's MASE scale (lag m, its training window) and `e_ik = y - y_hat` on the original scale (missing
at a gap):

- `b_ik = |e_ik| / a_i`; for a calibration set C, `r_ik = b_ik / s_k(C - {i})`, `s_k(S)` the mean of the present `b_i'k` over
  `i'` in S (the **other** calibration origins: a mean that includes the score itself under-covers).
- N is the number of present scores in C; the rank is `ceil((N + 1) level)`, exactly (`fractions.Fraction(str(level))`); `q` is
  the rank-th smallest score, or infinite when the rank exceeds N.
- The deliverable: C is all W origins and `a_F` the full history's MASE scale; bounds `y_hat_k -+ q s_k(C) a_F`, written as
  -inf/+inf when the rank exceeds N (that level is `uncalibratable`, a warning).
- `coverage[level]` is leave-one-origin-out: for origin j, C is every other origin, and j's point is covered when
  `b_jk <= q s_k(C)`; the mean over present (j, k). It is descriptive (W <= 8 origins cannot certify conformal calibration);
  name exchangeability across origins as the assumption. A rank exists only from N >= 4 at 80 % and N >= 19 at 95 %.

The forecast table has the time column, `forecast` and `lo_<p>`/`hi_<p>` per level (`p` is the level x 100 by `%g`, `.` as
`_`: `lo_80`, `hi_97_5`), nested across levels, `lo <= forecast <= hi`. A level key in JSON is the level's shortest repr
(`"0.8"`).

## 7. Residuals (forecast, `fitted` and `residual_checks`)

Write `fitted`: one row per grid time, the refit's in-sample fitted values on the model scale (a leading null block only).
Residuals are `e_t = T(y_t) - fitted_t` (innovation residuals; T the full-history transform, which follows section 3 on the
whole series for `box_cox_auto`, else the locked kind).

- L is `2m` when m >= 2, else 10, capped at `floor(0.2 T_n)` (T_n the non-null residuals); lags are never raised past it.
- K by model: 0 for `naive`, `seasonal_naive`, `drift` and zero-shot models; `p + q + P + Q` for `arima_auto`; for `ets_auto`
  and `mstl_ets` the smoothing parameters among alpha, beta, gamma, phi (`1 + trend + season + damped`); 1 for `theta`; for
  `ensemble_mean` the largest member K. Write `model_spec` (`{kind: ets, error, trend, damped, seasonal}`, `{kind: arima, p, d,
  q, P, D, Q, m, constant}`, `{kind: ensemble, members: {ets_auto: <ets>, arima_auto: <arima>}}` for `ensemble_mean`, or
  null) and `n_params`; the check derives K from the spec.
- `df = L - K`; below 1 the check is `error` `lags_too_few` (warn class).
- `r_k = sum over pairs both present of (e_t - mean)(e_{t+k} - mean) / sum over present of (e_t - mean)^2`;
  `Q = T_n (T_n + 2) sum_{k=1..L} r_k^2 / (T_n - k)`; `p = scipy.stats.chi2.sf(Q, df)` (Ljung & Box 1978). Write
  `ljung_box: {lags, df, statistic, p_value}`.

## 8. The checks

| id | step | rule (fail unless ...) |
|---|---|---|
| `fc.backtest_windows_min` | backtest_design (gate) | `n_windows >= min` and origin 1's `n_train >= e_min` |
| `fc.backtest_spec_matches` | backtest_design | the spec equals section 1's rule field for field |
| `fc.baselines_present` | baselines | the five baselines `ok` with every origin; scales, scores and summaries recompute; the metric and transform are the pre-registered ones; each origin's transform is its window's |
| `fc.rolling_origin_used` | baselines (abort) | the baselines' origins are the spec's, expanding |
| `fc.same_windows_as_baselines` | candidates | the baselines' origins, transforms, metric and pre-registration; names in the order; scores recompute; the ensemble is its members' mean, `failed` only when a member is not `ok` |
| `fc.beats_seasonal_naive` | select (gate) | a non-benchmark beats naive, seasonal naive and drift by more than two SE |
| `fc.selection_rule_followed` | select (gate) | `model_choice` is the 1-SE rule's model |
| `fc.horizon_matches` | forecast | `horizon` rows on the grid after the history, finite |
| `fc.interval_coverage` | forecast (warn) | the pre-registered interval method, the recomputed bounds and coverage, the band for model intervals |
| `fc.residual_autocorrelation` | forecast (warn) | Ljung-Box p at least alpha, K from the spec, the full-history transform, the reported figures |

## 9. Residuals (state them)

- The checks cannot refit: that the points came from the named model is the analyst's statement, traced for consistency only.
- The df correction is derived for ARMA; for ETS and Theta it goes through their ARIMA equivalents.
- The band's power against a slowly rising variance is low, and the conformal leave-one-origin-out coverage is descriptive.
