---
id: ts.forecast_univariate
version: 2.1.0
title: Univariate forecasting — diagnostics, rolling-origin backtest, statistical baselines, selection, intervals
area: ts
status: draft
tier_min: T2
desk: analyst.time_series
explain:
  plain: "Forecasts one series ahead, with a range showing how uncertain each value is. Several models compete on the past as they would have been used, and simple methods are kept unless something beats them."
  technical: "Diagnostics (frequency, gaps, STL, ADF with KPSS), a pre-registered rolling-origin backtest with an expanding window, statsmodels and numpy baselines (naive, seasonal naive, drift, ETS and ARIMA by AICc) against Theta, MSTL with ETS and an ensemble on the same origins, selection by the pre-registered metric and one-standard-error rule, and prediction intervals that are model-based when their backtest coverage is inside the band, else step-normalised conformal."
match:
  intents: [forecast, predict_future_values, demand_forecast, sales_forecast]
  keywords: [forecast, next month, next quarter, horizon, seasonal, trend, time series, arima, ets, demand]
  data_kinds: [timeseries.univariate, tabular.with_time_index]
  question_kinds: [empirical]
params:
  time_column: {type: column_ref, required: true,
    label: "Time column",
    explain: {plain: "The column with the date or time of each value.",
      technical: "The time index; the diagnostics infer its frequency, fill gaps explicitly and count missing and duplicated timestamps."}}
  value_column: {type: column_ref, required: true,
    label: "Value to forecast",
    explain: {plain: "The column with the numbers you want to forecast, such as daily sales.",
      technical: "The univariate target series; no exogenous drivers are used."}}
  horizon: {type: int, min: 1, required: true, description: "steps ahead at the series' frequency",
    label: "How far ahead",
    explain: {plain: "How many steps ahead to forecast, counted in the series' own time step: days for a daily series, months for a monthly one.",
      technical: "The forecast horizon h in steps of the inferred frequency; each backtest origin forecasts h steps and the origins step by h."}}
  freq: {type: string, default: null, description: "pandas offset alias; inferred when null",
    label: "Time step (optional)",
    explain: {plain: "The spacing of the series, such as daily or monthly. Leave it empty and it is worked out from the dates.",
      technical: "A pandas offset alias; inferred from the time column when empty."}}
  season_length: {type: int, min: 1, default: null, description: "inferred from freq and STL when null",
    label: "Season length (optional)",
    explain: {plain: "How many steps make one repeating cycle, such as seven for a daily series with a weekly pattern. Leave it empty and it is worked out.",
      technical: "The seasonal period used by the seasonal baselines; inferred from the frequency and the STL decomposition when empty."}}
  metric: {type: enum, values: [mase, rmsse, smape, mae, rmse], default: mase,
    label: "Accuracy measure",
    explain: {plain: "How forecast errors are scored when the models compete. It is fixed before any model is tried.",
      technical: "The pre-registered backtest metric used for selection. A scaled error compares with the in-sample seasonal naive error, so below one beats it; sMAPE is a percentage; MAE and RMSE are in the series' units."},
    value_labels: {mase: "Error relative to a naive forecast (MASE)", rmsse: "Squared error relative to a naive forecast (RMSSE)", smape: "Percentage error, symmetric (sMAPE)", mae: "Average absolute error (MAE)", rmse: "Root mean squared error (RMSE)"}}
  interval_levels: {type: "list[float]", default: [0.8, 0.95],
    label: "Uncertainty range levels",
    explain: {plain: "How wide the uncertainty ranges are: each level is the share of future values its range should contain.",
      technical: "Nominal coverage levels of the prediction intervals; fc.interval_coverage checks model intervals' out-of-sample coverage on the backtest windows against the band (a warning); for conformal intervals it recomputes the bounds and reports the leave-one-origin-out coverage descriptively."}}
  n_backtest_windows: {type: int, min: 3, default: null, description: "rolling origins; default = min(8, floor(n / (2*horizon)), floor((n - e_min) / horizon)), e_min = max(horizon, 2*season_length, season_length + 8)",
    label: "Number of backtest windows (optional)",
    explain: {plain: "How many past cut-off points the models are tested from. Leave it empty for a number based on the length of the series.",
      technical: "Rolling origins with an expanding window, stepping by the horizon; when empty, the smallest of eight, the floor of n over twice the horizon, and the floor of what is left after the first window's minimum training length (the largest of the horizon, two seasons, and a season plus eight) over the horizon. A short series whose default falls below the form's minimum stops the run at a gate (fc.backtest_windows_min), as does a requested number that leaves the first window too short."}}
  transform: {type: enum, values: [none, log, box_cox_auto], default: box_cox_auto,
    label: "Transform before fitting",
    explain: {plain: "Whether the values are reshaped before the models are fitted, which helps when the ups and downs grow with the level of the series. The logarithm needs every value above zero, and the choice made from the data may need it too.",
      technical: "A variance-stabilising transform: none, the logarithm, or Box-Cox with its lambda estimated from the data (Guerrero); the logarithm and Box-Cox at lambda at or below zero need strictly positive values."},
    value_labels: {none: "No transform", log: "Logarithm", box_cox_auto: "Chosen from the data (Box-Cox)"}}
requires:
  - {name: series, kind: dataset.tabular, contract: tabular.v1}
produces:
  - {name: diagnostics, kind: result.json, schema: ts_diagnostics.v1}
  - {name: baseline_backtest, kind: result.json, schema: ts_backtest.v1}
  - {name: forecast, kind: table.parquet, deliverable: true}
  - {name: forecast_report, kind: report.md, deliverable: true}
preregistration:
  confirmatory_when: "true"
  primary_metric: $params.metric
  horizon: $params.horizon
  season_length: $steps.diagnostics.diagnostics.season_length
  transform: $params.transform
  backtest: {scheme: rolling_origin_expanding, step: $params.horizon, n_windows_requested: $params.n_backtest_windows,
    n_windows_default: "min(8, floor(n / (2 * horizon)), floor((n - max(horizon, 2 * season_length, season_length + 8)) / horizon))",
    min: 3}
  baselines: [naive, seasonal_naive, drift, ets_auto, arima_auto]
  selection_rule: "lowest mean backtest metric; a difference within one standard error of the best prefers the simpler model"
  complexity_order: [naive, seasonal_naive, drift, ets_auto, arima_auto, theta, mstl_ets, ensemble_mean, chronos2, timesfm]
  interval_levels: $params.interval_levels
  outcome_blind_profile: false
skills: [ts.diagnostics, ts.forecasting, ml.validation_design]
steps:
  - id: profile
    kind: tool
    tool: profiler.profile
    args: {dataset: $inputs.series, target: $params.value_column, time_column: $params.time_column}
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]
    budget: {wall_s: 90, sandbox_cpu_s: 90}
    eta_prior: {p50_s: 30, p90_s: 90}
  - id: diagnostics
    kind: agent_task
    agent: analyst
    desk: time_series
    skills: [ts.diagnostics]
    depends_on: [profile]
    inputs: [{name: series}, {name: profile, from: profile.profile}]
    outputs: [{name: diagnostics, kind: result.json, schema: ts_diagnostics.v1}, {name: diagnostic_figures, kind: figure.png}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: fc.regular_frequency, args: {max_gap_share: 0.02, time_column: $params.time_column, value_column: $params.value_column, freq: $params.freq, season_length: $params.season_length, transform: $params.transform, min_seasons: 2}, on_fail: gate}
      - {check: fc.minimum_history, args: {min_seasons: 2, min_points: 3 * $params.horizon}, on_fail: gate}
      - {check: fc.outlier_share, args: {max_share: 0.05}, on_fail: warn}
    budget: {usd: 0.15, tokens: 60000, wall_s: 240, tool_calls: 10, sandbox_cpu_s: 240}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 60, p90_s: 180}
  - id: backtest_design
    kind: agent_task
    agent: analyst
    desk: time_series
    skills: [ts.forecasting]
    depends_on: [diagnostics]
    inputs: [{name: diagnostics, from: diagnostics.diagnostics}]
    outputs: [{name: backtest_spec, kind: spec.json, schema: ts_backtest_spec.v1}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: fc.backtest_windows_min, args: {min: 3}, on_fail: gate}
      - {check: fc.backtest_spec_matches, args: {scheme: rolling_origin_expanding, horizon: $params.horizon, step: $params.horizon, n_windows_requested: $params.n_backtest_windows, default_max: 8, min: 3}, on_fail: retry}
    budget: {usd: 0.05, tokens: 30000, wall_s: 120, tool_calls: 5, sandbox_cpu_s: 30}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 30, p90_s: 90}
  - id: baselines
    kind: agent_task
    agent: analyst
    desk: time_series
    skills: [ts.forecasting]
    depends_on: [backtest_design]
    inputs: [{name: series}, {name: profile, from: profile.profile}, {name: diagnostics, from: diagnostics.diagnostics}, {name: backtest_spec, from: backtest_design.backtest_spec}]
    outputs: [{name: baseline_backtest, kind: result.json, schema: ts_backtest.v1}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: fc.baselines_present, args: {required: [naive, seasonal_naive, drift, ets_auto, arima_auto]}, on_fail: retry}
      - {check: fc.rolling_origin_used, on_fail: abort}
      - {check: repro.seeded, on_fail: warn}
    budget: {usd: 0.25, tokens: 100000, wall_s: 660, tool_calls: 15, sandbox_cpu_s: 660}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 180, p90_s: 480}
  - id: candidates
    kind: agent_task
    agent: analyst
    desk: time_series
    skills: [ts.forecasting]
    depends_on: [baselines]
    inputs: [{name: series}, {name: profile, from: profile.profile}, {name: diagnostics, from: diagnostics.diagnostics}, {name: backtest_spec, from: backtest_design.backtest_spec}, {name: baseline_backtest, from: baselines.baseline_backtest}]
    outputs: [{name: candidate_backtest, kind: result.json, schema: ts_backtest.v1}]
    tools: [sandbox.exec, artifact.write, knowledge.ask]
    side_effect_max: L1
    acceptance:
      - {check: fc.same_windows_as_baselines, on_fail: retry}
    budget: {usd: 0.35, tokens: 120000, wall_s: 900, tool_calls: 15, sandbox_cpu_s: 1200}
    retry: {max_attempts: 1, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: degrade:baselines_only
    eta_prior: {p50_s: 240, p90_s: 700}
  - id: select
    kind: agent_task
    agent: analyst
    desk: time_series
    skills: [ts.forecasting]
    depends_on: [candidates]
    inputs: [{name: baseline_backtest, from: baselines.baseline_backtest}, {name: candidate_backtest, from: candidates.candidate_backtest, optional: true}, {name: backtest_spec, from: backtest_design.backtest_spec}]
    outputs: [{name: model_choice, kind: method_choice.json, schema: method_choice.v1}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: fc.beats_seasonal_naive, args: {metric: $params.metric}, on_fail: gate}
      - {check: fc.selection_rule_followed, args: {metric: $params.metric, rule: simplest_within_one_se, complexity_order: [naive, seasonal_naive, drift, ets_auto, arima_auto, theta, mstl_ets, ensemble_mean, chronos2, timesfm]}, on_fail: gate}
    budget: {usd: 0.05, tokens: 30000, wall_s: 120, tool_calls: 5, sandbox_cpu_s: 30}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 30, p90_s: 90}
  - id: forecast
    kind: agent_task
    agent: analyst
    desk: time_series
    skills: [ts.forecasting]
    depends_on: [select]
    inputs: [{name: series}, {name: profile, from: profile.profile}, {name: model_choice, from: select.model_choice}, {name: diagnostics, from: diagnostics.diagnostics}, {name: backtest_spec, from: backtest_design.backtest_spec}, {name: baseline_backtest, from: baselines.baseline_backtest}, {name: candidate_backtest, from: candidates.candidate_backtest, optional: true}]
    outputs: [{name: forecast, kind: table.parquet}, {name: fitted, kind: table.parquet}, {name: residual_checks, kind: result.json, schema: ts_forecast_checks.v1}, {name: forecast_figure, kind: figure.png}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: fc.residual_autocorrelation, args: {test: ljung_box, season_length: $steps.diagnostics.diagnostics.season_length, seasons: 2, nonseasonal_lags: 10, max_lag_share: 0.2, fitdf: model, alpha: 0.05}, on_fail: warn}
      - {check: fc.interval_coverage, args: {levels: $params.interval_levels, tolerance: 0.1, calibration: disjoint_origins}, on_fail: warn}
      - {check: fc.horizon_matches, args: {horizon: $params.horizon}, on_fail: retry}
      - {check: repro.seeded, on_fail: warn}
      - {check: critic, rubric: skills/ts.forecasting/rubrics/forecast.v1.md, min_score: 0.7, blocking: false}
    budget: {usd: 0.20, tokens: 80000, wall_s: 360, tool_calls: 10, sandbox_cpu_s: 360}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 90, p90_s: 240}
  - id: report
    kind: agent_task
    agent: reporter
    depends_on: [forecast]
    inputs: [{name: forecast, from: forecast.forecast}, {name: residual_checks, from: forecast.residual_checks}, {name: model_choice, from: select.model_choice}, {name: baseline_backtest, from: baselines.baseline_backtest}, {name: candidate_backtest, from: candidates.candidate_backtest, optional: true}, {name: diagnostics, from: diagnostics.diagnostics}]
    outputs: [{name: forecast_report, kind: report.md}]
    tools: [artifact.read, evidence.lookup, report.render]
    side_effect_max: L1
    acceptance:
      - {check: report.numbers_traced, on_fail: retry}
      - {check: report.citations_resolve, on_fail: retry}
      - {check: report.limitations_present, on_fail: retry}
      - {check: report.prereg_adherence, on_fail: gate}
    budget: {usd: 0.15, tokens: 50000, wall_s: 240, tool_calls: 6}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 60, p90_s: 150}
budgets:
  T2: {usd: 1.75, wall_s: 3600}
eta_priors:
  profile: {p50_s: 30, p90_s: 90}
  diagnostics: {p50_s: 60, p90_s: 180}
  backtest_design: {p50_s: 30, p90_s: 90}
  baselines: {p50_s: 180, p90_s: 480}
  candidates: {p50_s: 240, p90_s: 700}
  select: {p50_s: 30, p90_s: 90}
  forecast: {p50_s: 90, p90_s: 240}
  report: {p50_s: 60, p90_s: 150}
knowledge:
  noetrix_queries: ["rolling origin time series cross-validation", "seasonal naive benchmark MASE", "ETS ARIMA model selection", "Ljung-Box residual autocorrelation", "prediction interval coverage forecast"]
  argus: never
goldens: [goldens/ts_ar1_seasonal_known_future.yaml, goldens/ts_nonstationary_trap.yaml, goldens/ts_random_walk_no_signal.yaml, goldens/ts_short_history_gate.yaml]
changelog:
  - {version: 1.2.0, date: 2026-11-01, note: "pre-registered backtest and selection rule, foundation-model option behind a flag, interval coverage check"}
  - {version: 1.2.1, date: 2026-11-12, note: "grant lines follow the M5 agent profiles (M5a W0c: tool names renamed or removed)"}
  - {version: 1.2.2, date: 2026-11-24, note: "plain and technical explanations, plain labels and value labels for the cookbook and every param (ADR-0018 3.1, M5a Revision 21); display only: no prompt, compiler stage or decision table reads them, so the plan is unchanged"}
  - {version: 2.0.0, date: 2026-11-25, note: "loads again (B-83): `backtest_design` and `select` are analyst agent_task steps (M5b 7, Revision 3; the tools ts.backtest_spec and ts.select_by_backtest are not declared), `select` writing only model_choice (M5a 4.2); the `backtest` produce is baselines' `baseline_backtest`, the pre-registered one; the Ljung-Box lags read the diagnostics' season length by reference (no arithmetic on a late value), 10 lags when non-seasonal, at most T/5, df less the fitted parameters (FPP3 5.4); report.citations_resolve on the report (M5b 7). Every param is bound again: a profiler.profile step binds time_column and value_column (as target) and every series reader takes its profile; freq and season_length are fc.regular_frequency args on diagnostics; transform is pre-registered; n_backtest_windows and horizon are pre-registered and fc.backtest_spec_matches args (the 1.x tool's n_windows arg was lost in the rewrite). The pre-registration locks the backtest rule (requested windows, default formula, min 3) instead of the realised n_windows, plus season_length, transform and a complexity_order, so backtest_design is the lock step and sees them; fc.selection_rule_followed holds select to the 1-SE rule. Transforms are fitted per origin, conformal intervals are calibrated and scored on disjoint origins. tier_min T2 (seven executor steps: no single-step path); step budgets trimmed and T2 usd 1.75 so the plan fits the T2 caps. Draft: it compiles at T2 but for V009/V010 (no ts.diagnostics or ts.forecasting pack: its checks, three schemas, the forecast.v1 rubric) and its goldens are absent; stable again when it compiles (L-154)"}
  - {version: 2.1.0, date: 2026-11-26, note: "the packs land (M5b Revision 18 as 18.13 amends it): diagnostics passes transform and min_seasons to fc.regular_frequency and runs fc.outlier_share (the seasonal-remainder rule, renamed from dq.outlier_share); fc.rolling_origin_used takes the spec from its pack bind and runs on baselines only, where fc.same_windows_as_baselines covers candidates; forecast reads both backtests (candidates' optional) and writes the refit's fitted values, and residual_checks is ts_forecast_checks.v1; allow_foundation_models and the ts.foundation skill entry are removed (M9-1), complexity_order kept as locked; the default window count also leaves origin 1 at least max(horizon, 2m, m + 8) points (18.13 Q6); the narrative is statsmodels 0.15.0 and numpy, the image's libraries (18.2 F5), the benchmark gate is two standard errors over naive, seasonal naive and drift (Q1), intervals are model-based inside the band, else step-normalised conformal (Q2); the four goldens and traps 11 and 12 ship. Still draft: stable after one measured live T2 run (18.11)"}
---

# Univariate forecasting

## Purpose

Forecast one series `horizon` steps ahead with honest uncertainty, choosing the
model by a **pre-registered rolling-origin backtest** against strong simple
baselines. Most series are won or tied by seasonal naive, ETS or ARIMA
(Makridakis, Spiliotis & Assimakopoulos 2020, M4); the cookbook's job is to
prove whether anything beats them on this series, not to assume it.

## When to use, when not

One series (or a handful run independently), no or few exogenous drivers. Use
`ts.forecast_ml` for many related series or rich exogenous features,
`ts.forecast_hierarchical` when the series add up (regions → country) and the
forecasts must reconcile, `ts.anomaly_detection` when the question is "is this
point unusual", `ts.diagnostics` alone when the owner only wants to understand
the series.

## Procedure

### `profile`

The platform profiler reads the series with the owner's time column and value
column (as the target), so every later step sees which columns to use, their
types and their missing counts.

### `diagnostics`

Use the profile's time column and target column, never another one. Infer the
frequency and fill gaps explicitly (never silently); count missing
and duplicated timestamps; STL decomposition to read trend and seasonality
(Cleveland et al. 1990); ADF and KPSS together to classify stationarity (both
agree → clear; disagree → difference-stationary vs trend-stationary; Kwiatkowski
et al. 1992); ACF/PACF; robust outlier scan on the remainder; a Box-Cox lambda
estimate (Guerrero 1993), descriptive only. When the owner set the time step or
the season length, the diagnostics use those values and `fc.regular_frequency`
fails on a different one; an inferred season length must fit two seasons of the
history. Gate when more than 2 % of the timestamps are gaps, when any timestamp
is duplicated (the owner decides how to aggregate: a sum, a mean or the last value
depends on what the series measures), when the owner chose the logarithm and a
value is zero or below, or when the history holds fewer than two full seasons or
3× the horizon: a forecast from that is a guess and the owner should say so
explicitly. `fc.outlier_share` warns when more than 5 % of the points stand out
from a robust seasonal remainder.

### `backtest_design`

Rolling-origin evaluation with an expanding window (Tashman 2000; Hyndman &
Athanasopoulos 2021 §5.10): `n_windows` origins, each forecasting `horizon`
steps, stepping by `horizon`. `n_windows` is the owner's requested number when
set, else `min(8, floor(n / (2·horizon)), floor((n - e_min) / horizon))`, at least
3, where `e_min = max(horizon, 2·m, m + 8)` is origin 1's minimum training length
(two seasons, and enough points for the largest model of the search; Hyndman &
Kostenko 2007). A requested number that leaves origin 1 shorter gates at
`fc.backtest_windows_min`, which states the history needed. The rule, the horizon and
the season length are locked in the pre-registration when this step starts, before
any model is fitted; the spec follows the locked rule exactly (`fc.backtest_spec_matches`).

### `baselines`

statsmodels 0.15.0 and numpy, the ds-py image's libraries:
naive, seasonal naive and drift in numpy; `ets_auto`, `ETSModel` over the error,
trend (none, additive, additive damped) and season configurations, chosen by AICc
on each origin's window; `arima_auto`, `SARIMAX` over a bounded order grid with d
from repeated KPSS and D from the seasonal strength (Hyndman & Khandakar 2008;
FPP3 §9.7), chosen by AICc, without their stepwise search. Above a season of 24
both run through `STLForecast` on the seasonally adjusted series. Each model's
`family` names its search; all run on the same origins, with the pre-registered
metric and transform. MASE (Hyndman & Koehler 2006) is the
default because it is scale-free and reads directly as "× the in-sample seasonal
naive one-season error"; whether a model beats seasonal naive is read from the
two backtest scores, never from MASE < 1. Every transform parameter
(Box-Cox lambda by the Guerrero grid, outlier treatment, differencing order) is
estimated on each origin's training window only; the diagnostics' estimates are
descriptive and never applied inside the backtest. Point forecasts are
back-transformed as the median.

### `candidates`

Theta (`ThetaModel`; Assimakopoulos & Nikolopoulos 2000), `MSTL` plus `ETSModel`
on the seasonally adjusted series for multiple seasonalities, and the ensemble
mean of exactly ETS, ARIMA and Theta, fixed before the backtest (simple
combinations are hard to beat; Makridakis et al. 2020). The pretrained models
(Chronos-2, TimesFM) keep their place in the pre-registered `complexity_order`
but do not run until their pack ships (M9-1). Every
candidate is backtested on the baselines' windows (`fc.same_windows_as_baselines`).
As for the baselines, every transform parameter is estimated on each origin's
training window only; the diagnostics' estimates are never applied inside the
backtest.

### `select`

The analyst applies the pre-registered rule, never a new one: the lowest mean metric across origins; if the best and a simpler
model differ by less than one standard error of the paired per-origin
differences, the simpler model wins. "Simpler" is the pre-registered
`complexity_order` (naive, seasonal naive, drift, ETS, ARIMA, Theta, MSTL + ETS,
the ensemble, Chronos-2, TimesFM): the earliest model within one standard error
of the best. `fc.selection_rule_followed` recomputes the choice from the two
backtests and gates on any other. If no model beats the simple benchmarks (naive,
seasonal naive, drift) by more than two standard errors of the paired per-origin
differences (Diebold & Mariano 1995), the step **gates**: the owner is told the
series has no forecastable structure beyond the simple benchmarks at this horizon.
If the owner continues, the forecast uses the locked choice (then usually a
benchmark), with intervals.

### `forecast`

Refit the chosen model on the full history; write point forecasts, the refit's
fitted values and prediction intervals at `interval_levels`. Intervals are
model-based when the chosen model's backtest has intervals at every level and
origin and their coverage is inside the band at every level (within ±10 points of
nominal, or 1.645 binomial standard errors over the origins when that is wider),
else step-normalised conformal: each
backtest error is scaled by its origin's MASE scale and by the other origins'
error at the same step (Papadopoulos, Gammerman & Vovk 2008; Angelopoulos &
Bates 2021); the report says which method ran and why. Model intervals are
scored on every origin; the conformal coverage is leave-one-origin-out and
descriptive, because a few origins cannot certify it, so the report names
exchangeability across origins as the assumption. Check residuals with Ljung-Box
(Ljung & Box 1978) at 10 lags for a non-seasonal series and 2 × season lags for a
seasonal one, at most a fifth of the series, with the fitted model's parameters
taken from the degrees of freedom (Hyndman & Athanasopoulos 2021 §5.4). Plot
history, fit, forecast and intervals.

### `report`

Decision first ("next quarter's demand: 12.4k units, 80 % interval 11.1–13.8k"),
then the model and why it won, the backtest table with all baselines, residual
and coverage checks, and limitations (structural breaks, short history, regime
changes the backtest did not cover). Name the interval method (model or
conformal) and why; with rmse or rmsse, that the point forecasts are
back-transformed medians; any sMAPE term at y = ŷ = 0 and its count.

## Interpretation language

Intervals are the result; the point forecast is their centre. "The 80 % interval
covered 76 % of the backtest points; the 95 % interval 93 %" (model intervals;
for conformal, the leave-one-origin-out figure, descriptive). Report the backtest
MASE of the chosen model and of seasonal naive side by side: "0.72 against 1.10
for repeating last year, a 35 % lower error on the same origins", each number
from the backtests' summaries.

## Pitfalls

Random-split cross-validation on a series; selecting the model on in-sample fit;
one origin only; differencing away a seasonality the model handles; reporting
only point forecasts; trusting a foundation model's zero-shot number without a
backtest; filling gaps with zeros for a count series that was simply not recorded.

## References

Hyndman & Athanasopoulos 2021 *FPP3* (ch. 3, 5, 8, 9) · Hyndman & Koehler 2006
(MASE) · Hyndman & Khandakar 2008 · Tashman 2000 · Bergmeir & Benítez 2012 ·
Makridakis, Spiliotis & Assimakopoulos 2020 (M4) · Cleveland et al. 1990 (STL) ·
Kwiatkowski, Phillips, Schmidt & Shin 1992 · Ljung & Box 1978 · Guerrero 1993 ·
Assimakopoulos & Nikolopoulos 2000 · Angelopoulos & Bates 2021 (conformal prediction) ·
Papadopoulos, Gammerman & Vovk 2008 · Diebold & Mariano 1995 · Hyndman & Kostenko 2007.
