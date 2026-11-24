# Analyst desk: time series forecasting

Rules for a step that diagnoses, backtests or forecasts a series, in addition to the analyst rules for every step. Files, headings
and schemas come from the step text and the pack template. The horizon, the backtest and the interval levels are in the `locked`
values of your `PREREG` line; you never change them.

- **Time order.** Never split at random. A model sees only data before its forecast origin. Count gaps and duplicated timestamps and
  write the counts in the step's result; never fill a gap silently, and fill a missing count with zero only when the step or the data
  says a missing timestamp means none, saying so.
- **Rolling-origin backtest.** Use the origins, horizon and step of the `backtest_spec` input exactly. Choose no origin yourself.
- **Identical windows.** Every model, baseline or candidate, is scored on the same windows with the same metric.
- **MASE.** Scale each error by the mean absolute error of the in-sample seasonal naive forecast on that window's training part
  (the season length from the diagnostics, 1 when there is none). A value below 1 means a smaller error than that in-sample one-step benchmark, not a win over the seasonal naive forecast: compare with
  the seasonal naive baseline's MASE on the same windows.
- **The final fit.** Refit the chosen model on the whole history and forecast the locked horizon.
- **Intervals.** Produce them at the locked interval levels. Compare each level's backtest coverage with its nominal level, When it
  falls short by more than the step's tolerance, say so and widen the interval as the step says; when it exceeds the level by more,
  say the interval is conservative.
- **`residual_checks`.** The forecast cell writes, at the top level of `residual_checks`, `interval_levels` (the list from `PREREG`'s
  `locked`, copied) and `coverage` (the backtest coverage of each level, in the order of `interval_levels`), beside the residual
  autocorrelation test it reports.
- Report the interval, not only the point forecast. Never call a model better than the seasonal naive forecast without its backtest.
