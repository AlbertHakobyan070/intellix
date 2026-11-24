---
id: demo.pick_method
version: 1.0.0
title: Demo - pick a method from a decision table, then write it up
area: demo
status: stable
tier_min: T1
explain: {plain: "Knobs only.", technical: "Knobs only, for tests."}
desk: analyst.statistics
match:
  intents: [demo_pick]
  keywords: [pick a method, which method]
  data_kinds: [tabular]
  question_kinds: [empirical]
params:
  mode: {type: enum, values: [fast, careful], required: true, description: "how much care to take", label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  label: {type: string, default: null, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  size: {type: int, min: 1, default: 10, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  alpha: {type: float, default: 0.05, min: 0.001, max: 0.2, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  flavour: {type: enum, values: [plain, spicy], default: $project.flavour, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  reviewer: {type: string, required_if: "params.mode == 'careful'", label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
requires:
  - {name: events, kind: dataset.tabular, contract: tabular.v1}
produces:
  - {name: choice, kind: method_choice.json, schema: method_choice.v1}
  - {name: analysis, kind: result.json, schema: pick_result.v1, when: "params.mode == 'careful'"}
  - {name: summary, kind: report.md, deliverable: true}
preregistration:
  confirmatory_when: "params.mode == 'careful'"
  primary_metric: $params.label
  hypotheses:
    - {id: H1, claim: "the method for size $params.size beats the baseline", family: $steps.pick.choice.selected, alpha: $params.alpha}
  baselines: [naive]
skills: [demo.picking]
steps:
  - id: ask
    title: "Ask for the label ($params.size rows)"
    kind: gate
    when: "params.label is null"
    gate:
      kind: question
      prompt: "Which label should the demo use?"
      fields: [label]
      default: {label: null}
      timeout_s: 3600
    eta_prior: {p50_s: 0, p90_s: 0}
  - id: profile
    kind: tool
    tool: profiler.profile
    args: {dataset: $inputs.events, outcome_blind: true, note: "label=$params.label"}
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]
    acceptance:
      - {check: dq.rows_min, args: {min: 10}, on_fail: abort}
    budget: {wall_s: 60}
  - id: pick
    kind: tool
    tool: tables.evaluate
    depends_on: [profile]
    args:
      table: skills/demo.picking/tables/pick.csv
      inputs:
        profile: {n_rows: $profile.n_rows}
        task: {mode: $params.mode}
    outputs: [{name: choice, kind: method_choice.json, schema: method_choice.v1}]
  - id: resolve
    kind: agent_task
    when: "$steps.pick.choice.tie == true"
    agent: planner
    skills: [demo.picking]
    depends_on: [pick]
    inputs: [{name: choice, from: pick.choice}]
    outputs: [{name: choice_final, kind: method_choice.json, schema: method_choice.v1}]
    tools: [method.choose]
    side_effect_max: L0
    acceptance:
      - {check: schema.method_choice_within_options, on_fail: retry}
    budget: {usd: 0.05, tokens: 20000, wall_s: 120, tool_calls: 3}
    retry: {max_attempts: 1, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 20, p90_s: 60}
  - id: analyse
    kind: agent_task
    when: "params.mode == 'careful'"
    agent: analyst
    desk: statistics
    skills: [demo.picking, {id: demo.extra, when: "params.size >= 20"}]
    depends_on: [pick]
    inputs: [{name: events}, {name: choice, from: pick.choice}]
    outputs: [{name: analysis, kind: result.json, schema: pick_result.v1}]
    tools: [sandbox.exec.py, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: demo.check_one, args: {horizon: $params.size, window: 3 * $params.size, choice: $steps.pick.choice}, on_fail: gate}
      - {check: critic, rubric: skills/demo.picking/rubrics/pick.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.20, tokens: 60000, wall_s: $params.size * 60 + 300, tool_calls: 10, sandbox_cpu_s: $params.size * 60}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 120, p90_s: 300}
  - id: report
    kind: agent_task
    agent: reporter
    depends_on: [analyse, resolve]
    inputs: [{name: choice, from: pick.choice}, {name: analysis, from: analyse.analysis, optional: true}]
    outputs: [{name: summary, kind: report.md}]
    tools: [artifact.read, report.render]
    side_effect_max: L1
    acceptance:
      - {check: report.numbers_traced, on_fail: retry}
    budget: {usd: 0.10, tokens: 30000, wall_s: 180, tool_calls: 5}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 30, p90_s: 90}
budgets:
  T1: {usd: 0.5, wall_s: 600}
  T2: {usd: 1.5, wall_s: 1800}
eta_priors:
  pick: {p50_s: 1, p90_s: 2}
  report: {p50_s: 30, p90_s: 90}
knowledge:
  noetrix_queries: ["picking a method from a decision table"]
  argus: never
goldens: [goldens/pick_known.yaml]
changelog:
  - {version: 1.0.0, date: 2026-11-01, note: "the loader's fixture"}
---

# Demo: pick a method

## Purpose

A small cookbook that the loader's tests copy and change. It is not content.

## Procedure

### `ask`

Ask for the label when none was given.

### `profile`

Profile the events without looking at the outcome.

### `pick`

Look up `skills/demo.picking/tables/pick.csv`, first match wins.

### `resolve`

On a tie the planner picks among the options.

#### Notes

A level-4 heading stays inside the step's section.

### `analyse`

Analyse in careful mode only.

### `report`

Write the summary.

## Pitfalls

None.
