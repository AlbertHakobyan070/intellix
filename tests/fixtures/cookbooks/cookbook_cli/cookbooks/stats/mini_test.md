---
id: stats.mini_test
version: 1.0.0
title: Two-group test with a table-chosen method (cookbook-test fixture modelled on stats.hypothesis_test)
area: stats
status: draft
tier_min: T1
explain: {plain: "Knobs only.", technical: "Knobs only, for tests."}
desk: analyst.statistics
match:
  intents: [hypothesis_test]
  keywords: [difference, groups]
  data_kinds: [tabular.events]
  question_kinds: [empirical]
params:
  paired: {type: bool, required: true, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  layout: {type: enum, values: [long, wide], required: true, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  outcome_type: {type: enum, values: [continuous, ordinal, binary, count], required: true, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  arm_column: {type: column_ref, default: null, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  outcome_column: {type: column_ref, default: null, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  unit_column: {type: column_ref, default: null, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  value_columns: {type: column_list, default: null, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
requires:
  - {name: data, kind: dataset.tabular, contract: tabular.v1}
produces:
  - {name: result, kind: result.json, schema: mini_result.v1}
  - {name: report, kind: report.md, deliverable: true}
preregistration: null
skills: [cli.pick]
steps:
  - id: profile
    kind: tool
    tool: profiler.profile
    args:
      dataset: $inputs.data
      outcome_blind: true
      arm_column: $params.arm_column
      outcome_column: $params.outcome_column
      unit_column: $params.unit_column
      value_columns: $params.value_columns
      declared_outcome_type: $params.outcome_type
      paired: $params.paired
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]
    budget: {wall_s: 40, sandbox_cpu_s: 30}
    eta_prior: {p50_s: 15, p90_s: 30}
  - id: select
    kind: tool
    tool: tables.evaluate
    depends_on: [profile]
    args:
      table: skills/cli.pick/tables/pick.csv
      inputs:
        profile: {outcome: {type: $profile.outcome.type, skew_severe: $profile.outcome.skew_severe}, n_min: $profile.arms.n_min}
        design: {groups: $profile.arms.k, paired: $params.paired}
    outputs: [{name: method, kind: method_choice.json, schema: method_choice.v1}]
  - id: analyze
    kind: agent_task
    agent: analyst
    desk: statistics
    skills: [cli.pick]
    depends_on: [select]
    inputs: [{name: data}, {name: profile, from: profile.profile}, {name: method, from: select.method}]
    outputs:
      - {name: result, kind: result.json, schema: mini_result.v1}
      - {name: report, kind: report.md}
    tools: [sandbox.exec, artifact.write]
    acceptance:
      - {check: cli.plain, args: {choice: $steps.select.method}, on_fail: retry}
    budget: {usd: 0.20, tokens: 60000, wall_s: 60, tool_calls: 10, sandbox_cpu_s: 300}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 40, p90_s: 80}
budgets:
  T1: {usd: 0.5, wall_s: 300}
eta_priors:
  profile: {p50_s: 15, p90_s: 30}
  analyze: {p50_s: 40, p90_s: 80}
knowledge:
  noetrix_queries: []
  argus: never
goldens: [goldens/trap_long.yaml, goldens/paired_wide.yaml, goldens/clustered.yaml]
changelog:
  - {version: 1.0.0, date: 2026-11-10, note: "the cookbook-test fixture"}
---

# Two-group test

## Purpose

Profile the data without the outcome, let the table pick the method, run it.

## Procedure

### `profile`

Profile the data.

### `select`

Look up the method in `skills/cli.pick/tables/pick.csv`.

### `analyze`

Run the chosen test.
