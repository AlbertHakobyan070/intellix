---
id: ts.forecast_univariate
version: 1.0.0
title: Univariate forecast with a backtest (compile fixture)
area: ts
status: stable
tier_min: T2
explain: {plain: "Knobs only.", technical: "Knobs only, for tests."}
desk: analyst.forecasting
match:
  intents: [forecast]
  keywords: [forecast]
  data_kinds: [tabular.timeseries]
  question_kinds: [predictive]
params:
  horizon: {type: int, min: 1, default: 7, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  freq: {type: duration, default: $project.freq, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  lags: {type: int, min: 1, default: 2, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  use_argus: {type: bool, default: false, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  series_col: {type: column_ref, default: value, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
requires:
  - {name: series, kind: dataset.tabular, contract: tabular.v1}
produces:
  - {name: forecast, kind: table.parquet, deliverable: true}
  - {name: ts_report, kind: report.md, deliverable: true}
preregistration:
  confirmatory_when: "false"
  primary_metric: mase
skills: [cmp.core, cmp.extra]
steps:
  - id: profile
    kind: tool
    tool: profiler.profile
    args: {dataset: $inputs.series, outcome_blind: true, column: $params.series_col}
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]
  - id: diagnostics
    kind: agent_task
    agent: analyst
    depends_on: [profile]
    inputs: [{name: series}, {name: profile, from: profile.profile}]
    outputs: [{name: diagnostics, kind: result.json, schema: diagnostics.v1}]
    tools: [sandbox.exec]
    budget: {usd: 0.10, tokens: 40000, wall_s: 200, tool_calls: 6, sandbox_cpu_s: 200}
  - id: research
    kind: knowledge
    when: "params.use_argus == true"
    tools: [argus.research]
    side_effect_max: L2
    args: {sub_questions: [{id: refs, text: "how to backtest a forecast"}], argus: current_fact}
    outputs: [{name: evidence_refs, kind: evidence.json}]
    budget: {usd: 0.10, tokens: 30000, wall_s: 200, tool_calls: 6}
  - id: backtest
    kind: agent_task
    agent: analyst
    desk: forecasting
    depends_on: [diagnostics]
    inputs: [{name: series}]
    outputs: [{name: scores, kind: result.json, schema: ts_choice.v1}]
    tools: [sandbox.exec]
    acceptance:
      - {check: cmp.plain, args: {horizon: $params.horizon, window: $params.horizon * 2, freq: "every $params.freq"}}
    budget: {usd: 0.20, tokens: 60000, wall_s: $params.horizon * 30 + 120, tool_calls: 8, sandbox_cpu_s: $params.horizon * 20}
    eta_prior: {p50_s: 100, p90_s: 300}
  - id: pick
    kind: tool
    tool: tables.evaluate
    depends_on: [diagnostics]
    args:
      table: skills/cmp.extra/tables/other.csv
      inputs:
        season: {length: $profile.n_rows}
    outputs: [{name: choice, kind: method_choice.json, schema: method_choice.v1}]
  - id: seasonal_fit
    kind: agent_task
    when: "$steps.diagnostics.diagnostics.season_length > 1"
    agent: analyst
    depends_on: [pick]
    outputs: [{name: seasonal, kind: result.json}]
    tools: [sandbox.exec]
    budget: {usd: 0.10, tokens: 30000, wall_s: 150, tool_calls: 5, sandbox_cpu_s: 100}
  - id: forecast
    kind: agent_task
    agent: analyst
    depends_on: [backtest, pick, seasonal_fit]
    inputs:
      - {name: choice, from: pick.choice}
      - {name: seasonal, from: seasonal_fit.seasonal, optional: true}
    outputs: [{name: forecast, kind: table.parquet}]
    tools: [sandbox.exec, lake.write_table]
    budget: {usd: 0.15, tokens: 40000, wall_s: 200, tool_calls: 6, sandbox_cpu_s: 150}
  - id: report
    kind: agent_task
    agent: reporter
    depends_on: [forecast, research]
    inputs:
      - {name: forecast, from: forecast.forecast}
      - {name: refs, from: research.evidence_refs, optional: true}
    outputs: [{name: ts_report, kind: report.md}]
    tools: [artifact.read, report.render]
    budget: {usd: 0.15, tokens: 40000, wall_s: 200, tool_calls: 5}
budgets:
  T2: {usd: 2.0, wall_s: 2400}
  T3: {usd: 4.0, wall_s: 4800}
eta_priors:
  report: {p50_s: 30, p90_s: 90}
knowledge:
  noetrix_queries: ["backtesting a forecast"]
  argus: allowed_for_current_fact
goldens: [goldens/ts_known.yaml]
changelog:
  - {version: 1.0.0, date: 2026-11-01, note: "the compile fixture"}
---

# Univariate forecast

## Purpose

Forecast one series and say how well the method did on a backtest.

## Procedure

### `profile`

Profile the series.

### `diagnostics`

Find the season and the trend.

### `research`

Look up the current facts when the owner allows it.

### `backtest`

Backtest the candidate methods.

### `pick`

Look up `skills/cmp.extra/tables/other.csv`.

### `seasonal_fit`

Fit the seasonal model when the series has a season.

### `forecast`

Produce the forecast.

### `report`

Write the report.
