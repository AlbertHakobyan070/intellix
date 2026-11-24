---
id: ml.tabular_classification
version: 2.0.0
title: Tabular classification with a locked pre-registration (compile fixture)
area: ml
status: stable
tier_min: T2
explain: {plain: "Knobs only.", technical: "Knobs only, for tests."}
desk: analyst.modelling
match:
  intents: [classify]
  keywords: [classifier, predict]
  data_kinds: [tabular]
  question_kinds: [predictive]
params:
  target: {type: column_ref, required: true, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  confirm: {type: bool, default: true, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  export: {type: bool, default: false, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  cv_folds: {type: int, min: 2, max: 10, default: 5, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  family: {type: enum, values: [linear, tree], default: linear, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
requires:
  - {name: events, kind: dataset.tabular, contract: tabular.v1}
produces:
  - {name: split_spec, kind: spec.json, schema: split_spec.v1}
  - {name: predictions, kind: table.parquet}
  - {name: ml_report, kind: report.md, deliverable: true}
preregistration:
  confirmatory_when: "params.confirm == true"
  primary_metric: $params.target
  holdout_fingerprint: $steps.split.split_spec.holdout_fingerprint
  cv_scheme: $steps.split.split_spec.cv_scheme
  baselines: [majority]
  guardrails: []
  cv_folds: $params.cv_folds
  calibration: isotonic
skills: [cmp.core]
steps:
  - id: profile
    kind: tool
    tool: profiler.profile
    args: {dataset: $inputs.events, outcome_blind: true, target: $params.target}
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]
    budget: {wall_s: 120}
  - id: split
    kind: agent_task
    agent: data_engineer
    desk: etl
    depends_on: [profile]
    inputs: [{name: events}, {name: profile, from: profile.profile}]
    outputs:
      - {name: split_spec, kind: spec.json, schema: split_spec.v1}
      - {name: train, kind: table.parquet}
    tools: [sandbox.exec, lake.write_table]
    budget: {usd: 0.15, tokens: 50000, wall_s: 300, tool_calls: 10, sandbox_cpu_s: 300}
    on_exhausted: ask_owner
  - id: baseline
    kind: agent_task
    agent: analyst
    depends_on: [split]
    inputs: [{name: split_spec, from: split.split_spec}]
    outputs: [{name: baseline_metrics, kind: result.json, schema: ml_metrics.v1}]
    tools: [sandbox.exec]
    budget: {usd: 0.10, tokens: 40000, wall_s: 200, tool_calls: 6, sandbox_cpu_s: 200}
  - id: tune
    kind: map
    agent: analyst
    over: train
    item: fold
    depends_on: [split]
    inputs: [{name: train, from: split.train}]
    outputs: [{name: tuned, kind: spec.json}]
    tools: [sandbox.exec]
    budget: {usd: 0.20, tokens: 60000, wall_s: 300, tool_calls: 10, sandbox_cpu_s: 600}
  - id: fit
    kind: agent_task
    agent: analyst
    requires_lock: true
    depends_on: [tune]
    inputs: [{name: tuned, from: tune.tuned}, {name: train, from: split.train}]
    outputs: [{name: predictions, kind: table.parquet}]
    tools: [sandbox.exec]
    budget: {usd: 0.30, tokens: 80000, wall_s: 400, tool_calls: 12, sandbox_cpu_s: 600}
  - id: evaluate
    kind: agent_task
    agent: analyst
    depends_on: [fit]
    inputs: [{name: predictions, from: fit.predictions}]
    outputs: [{name: metrics, kind: result.json, schema: ml_metrics.v1}]
    tools: [sandbox.exec]
    acceptance:
      - {check: cmp.ok, on_fail: retry}
    budget: {usd: 0.15, tokens: 50000, wall_s: 200, tool_calls: 8, sandbox_cpu_s: 200}
  - id: export
    kind: agent_task
    when: "params.export == true"
    agent: data_engineer
    depends_on: [fit]
    inputs: [{name: predictions, from: fit.predictions}]
    outputs: [{name: exported, kind: file.blob}]
    tools: [data.sql_write]
    side_effect_max: L3
    budget: {usd: 0.05, tokens: 20000, wall_s: 120, tool_calls: 4}
  - id: report
    kind: agent_task
    agent: reporter
    depends_on: [evaluate, export]
    inputs:
      - {name: metrics, from: evaluate.metrics}
      - {name: baseline_metrics, from: baseline.baseline_metrics}
      - {name: exported, from: export.exported, optional: true}
    outputs: [{name: ml_report, kind: report.md}]
    tools: [artifact.read, report.render]
    budget: {usd: 0.15, tokens: 40000, wall_s: 200, tool_calls: 5}
budgets:
  T2: {usd: 3.0, wall_s: 3000}
  T3: {usd: 6.0, wall_s: 6000}
eta_priors:
  split: {p50_s: 100, p90_s: 300}
  fit: {p50_s: 0, p90_s: 0}
knowledge:
  noetrix_queries: ["stratified splits"]
  argus: never
goldens: [goldens/ml_known.yaml]
changelog:
  - {version: 2.0.0, date: 2026-11-01, note: "the compile fixture"}
---

# Tabular classification

## Purpose

Fit and evaluate a classifier on a split fixed before any model is fit.

## Procedure

### `profile`

Profile the events without looking at the target.

### `split`

Build the split and record its fingerprint.

### `baseline`

Fit the majority baseline.

### `tune`

Tune over the folds.

### `fit`

Fit the locked model.

### `evaluate`

Evaluate on the holdout.

### `export`

Write the predictions to the owner's database.

### `report`

Write the report.
