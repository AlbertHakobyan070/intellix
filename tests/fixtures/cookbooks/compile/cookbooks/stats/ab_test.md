---
id: stats.ab_test
version: 1.2.0
title: A/B test, design or confirmatory analysis (compile fixture modelled on the exemplar)
area: stats
status: stable
tier_min: T2
explain: {plain: "Knobs only.", technical: "Knobs only, for tests."}
desk: analyst.statistics
match:
  intents: [ab_test]
  keywords: [a/b, ab test]
  data_kinds: [tabular.events]
  question_kinds: [empirical]
params:
  mode: {type: enum, values: [design, analyze], required: true, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  metric: {type: column_ref, required_if: "params.mode == 'analyze'", label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  control_arm: {type: string, required_if: "params.mode == 'analyze'", label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  alpha: {type: float, default: 0.05, min: 0.001, max: 0.2, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  sided: {type: enum, values: [two, one_greater, one_less], default: two, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  planned_ratios: {type: "list[float]", default: null, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  guardrails: {type: column_list, default: [], label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  stop_rule: {type: enum, values: [fixed_horizon, sequential_msprt], default: fixed_horizon, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  horizon: {type: int, min: 1, default: 7, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
requires:
  - {name: events, kind: dataset.tabular, contract: tabular.v1, when: "params.mode == 'analyze'"}
produces:
  - {name: design_spec, kind: spec.json, schema: ab_design.v1, deliverable: true, when: "params.mode == 'design'"}
  - {name: analysis, kind: result.json, schema: ab_result.v1, when: "params.mode == 'analyze'"}
  - {name: decision_memo, kind: report.md, deliverable: true}
preregistration:
  confirmatory_when: "params.mode == 'analyze'"
  primary_metric: $params.metric
  hypotheses:
    - {id: H1, claim: "the arms differ from $params.control_arm on $params.metric", family: $steps.select.method.selected.test, alpha: $params.alpha, sided: $params.sided}
  multiplicity: holm
  guardrails: $params.guardrails
  stop_rule: $params.stop_rule
  baselines: [naive_difference]
  outcome_blind_profile: true
  analysis_window: $params.horizon
  estimator: "difference in means"
skills: [cmp.core]
steps:
  - id: ask
    kind: gate
    when: "params.mode == 'analyze'"
    gate:
      kind: question
      prompt: "Which arm is the control?"
      fields: [control_arm]
      default: {control_arm: control}
      timeout_s: 3600
  - id: design
    kind: agent_task
    when: "params.mode == 'design'"
    agent: analyst
    desk: statistics
    outputs: [{name: design_spec, kind: spec.json, schema: ab_design.v1}]
    tools: [sandbox.exec, artifact.write]
    acceptance:
      - {check: cmp.plain, on_fail: retry}
    budget: {usd: 0.15, tokens: 60000, wall_s: 300, tool_calls: 10, sandbox_cpu_s: 300}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 60, p90_s: 150}
  - id: profile
    kind: tool
    when: "params.mode == 'analyze'"
    tool: profiler.profile
    args: {dataset: $inputs.events, outcome_blind: true, metric: $params.metric}
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]
    acceptance:
      - {check: cmp.plain, args: {min: 100}, on_fail: abort}
    budget: {wall_s: 120}
  - id: srm
    kind: agent_task
    when: "params.mode == 'analyze'"
    agent: analyst
    desk: statistics
    depends_on: [profile]
    inputs: [{name: events}, {name: profile, from: profile.profile}]
    outputs: [{name: srm, kind: result.json, schema: srm.v1}]
    tools: [sandbox.exec, artifact.write]
    acceptance:
      - {check: cmp.ok, args: {alpha: 0.001, planned: $params.planned_ratios}}
    budget: {usd: 0.10, tokens: 40000, wall_s: 180, tool_calls: 8, sandbox_cpu_s: 300}
    retry: {max_attempts: 2, on: [transient], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 45, p90_s: 120}
  - id: select
    kind: tool
    when: "params.mode == 'analyze'"
    tool: tables.evaluate
    depends_on: [profile]
    args:
      table: skills/cmp.core/tables/select.csv
      inputs:
        profile: {arms: {n_min: $profile.arms.n_min}}
        design: {groups: $profile.arms.k, paired: false}
    outputs: [{name: method, kind: method_choice.json, schema: method_choice.v1}]
  - id: analyze
    kind: agent_task
    when: "params.mode == 'analyze'"
    agent: analyst
    desk: statistics
    skills: [cmp.core, {id: cmp.extra, when: "params.alpha > 0.1"}]
    depends_on: [srm, select]
    inputs: [{name: events}, {name: profile, from: profile.profile}, {name: method, from: select.method}, {name: srm, from: srm.srm}]
    outputs:
      - {name: analysis, kind: result.json, schema: ab_result.v1}
      - {name: effect_plot, kind: figure.png}
    tools: [sandbox.exec, artifact.write]
    acceptance:
      - {check: cmp.plain, args: {choice: $steps.select.method, rule: $params.stop_rule}, on_fail: retry}
      - {check: cmp.soft, on_fail: gate}
      - {check: cmp.soft, args: {strict: true}, on_fail: gate, blocking: false, when: "params.alpha < 0.1"}
      - {check: critic, rubric: skills/cmp.core/rubrics/r.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.40, tokens: 150000, wall_s: $params.horizon * 60 + 300, tool_calls: 20, sandbox_cpu_s: $params.horizon * 60}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 180, p90_s: 480}
  - id: memo
    kind: agent_task
    agent: reporter
    depends_on: [analyze, design]
    inputs:
      - {name: analysis, from: analyze.analysis, optional: true}
      - {name: design_spec, from: design.design_spec, optional: true}
    outputs: [{name: decision_memo, kind: report.md}]
    tools: [artifact.read, evidence.lookup, report.render]
    acceptance:
      - {check: cmp.plain, on_fail: retry}
    budget: {usd: 0.20, tokens: 60000, wall_s: 240, tool_calls: 6}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
budgets:
  T2: {usd: 1.5, wall_s: 2400}
  T3: {usd: 3.0, wall_s: 4800}
eta_priors:
  profile: {p50_s: 30, p90_s: 90}
  memo: {p50_s: 60, p90_s: 150}
knowledge:
  noetrix_queries: ["sample ratio mismatch"]
  argus: never
goldens: [goldens/ab_known_lift.yaml]
changelog:
  - {version: 1.2.0, date: 2026-11-01, note: "the compile fixture"}
---

# A/B test

## Purpose

Design a test, or analyse a finished one under a plan fixed before the outcomes were seen.

## Procedure

### `ask`

Ask which arm is the control.

### `design`

Fix the metric, the effect and the sample.

### `profile`

Profile the events without looking at the outcome.

### `srm`

Check the sample ratio.

### `select`

Look up the test in `skills/cmp.core/tables/select.csv`.

### `analyze`

Run the chosen test.

### `memo`

Write the decision memo.
