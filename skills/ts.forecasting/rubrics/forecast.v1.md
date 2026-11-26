---
rubric: ts/forecast.v1
version: 1.0.0
applies_to: [ts.forecast_univariate]
pass_score: 0.7
judge_role: review.critique
blocking_dimensions: [1, 4]
---

# Critic rubric — univariate forecasting (v1)

The judge reads the backtest spec, both backtests, `checks.json`, `model_choice`, `residual_checks` and the forecast. It
verifies consistency between them; it does not refit.

| # | Dimension | Weight | 1 | 0.5 | 0 |
|---|---|---|---|---|---|
| 1 | **Backtest discipline** | 0.20 | rolling origin, expanding, exactly the locked spec; every model on the same origins; selection on backtest error only | a recorded, owner-acknowledged deviation | in-sample fit used for selection; a random split; one origin |
| 2 | **Honest benchmarks** | 0.15 | all five baselines reported; "beats the simple benchmarks" (naive, seasonal naive, drift) claimed only as `fc.beats_seasonal_naive` found, by more than two standard errors of the paired per-origin differences; MASE read as × the in-sample seasonal naive error | a baseline missing with a stated reason | a winner claimed within two standard errors of a benchmark |
| 3 | **Pre-registered selection** | 0.15 | the 1-SE rule over the locked `complexity_order` gives the chosen model | the rule followed, its table not shown | a model chosen by another rule |
| 4 | **No leakage in preprocessing** | 0.15 | transform, outlier treatment and differencing estimated per origin on its training window; the diagnostics' estimates never applied in the backtest | a per-origin value recorded but unexplained | a whole-series lambda or outlier fix inside the backtest |
| 5 | **Uncertainty** | 0.15 | intervals at every level; the interval method named with its reason (model intervals when their per-origin backtest coverage is inside the band at every level, else step-normalised conformal); for conformal intervals, exchangeability across origins named as the assumption and the leave-one-origin-out coverage read as descriptive; the point read as the centre of the interval | coverage reported with its scheme unstated | point forecasts only; coverage measured on the errors that calibrated the intervals |
| 6 | **Residual diagnostics** | 0.10 | Ljung-Box at the locked lags and df; a `warn` discussed | reported, not discussed | absent |
| 7 | **Honest limits** | 0.10 | gaps and their fill named; breaks, regime changes and short-history limits stated; a gate's reason given in plain words, with the benchmark margin in SE when `fc.beats_seasonal_naive` failed; the median back-transform named under rmse or rmsse; the sMAPE 0/0 convention named when any term hit it | limits listed generically | a forecast presented as certain |

**Blocking conditions**: dimension 1 or 4 scored 0; a deliverable number not in an artifact; an `fc.*` check with status
`fail` in `checks.json` presented as passed.

**Output contract** (`JudgeReply`): `{dimensions: [{id: "d<#>", score: 0|0.5|1, evidence, note}], unseen: ["d<#>"],
blocking: [...], requests: [...]}`. `id` is the row number prefixed with `d`; `evidence` quotes what the judge read; `unseen` lists
rows the judge could not see; `blocking` quotes each blocking condition observed; `requests` are short change requests.
