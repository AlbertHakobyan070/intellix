---
id: db.select_engine
version: 1.0.0
title: Pick a database engine from a decision table, then write the ADR (compile fixture)
area: db
status: stable
tier_min: T1
explain: {plain: "Knobs only.", technical: "Knobs only, for tests."}
desk: analyst.statistics
match:
  intents: [db_select]
  keywords: [database, engine]
  data_kinds: [tabular]
  question_kinds: [design]
params:
  rows: {type: int, min: 0, required: true, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
  latency: {type: enum, values: [low, high], default: low, label: "Knob", explain: {plain: "A knob.", technical: "A test knob."}}
requires: []
produces:
  - {name: db_choice, kind: method_choice.json, schema: method_choice.v1}
  - {name: adr, kind: report.md, deliverable: true}
preregistration: null
skills: [cmp.core]
steps:
  - id: select
    kind: tool
    tool: tables.evaluate
    args:
      table: skills/cmp.core/tables/engine.csv
      inputs:
        task: {rows: $params.rows, latency: $params.latency}
    outputs: [{name: db_choice, kind: method_choice.json, schema: method_choice.v1}]
  - id: adr
    kind: agent_task
    agent: analyst
    desk: statistics
    depends_on: [select]
    inputs: [{name: choice, from: select.db_choice}]
    outputs: [{name: adr, kind: report.md}]
    tools: [artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: cmp.soft, args: {choice: $steps.select.db_choice}}
    budget: {usd: 0.05, tokens: 20000, wall_s: 120, tool_calls: 3}
    retry: {max_attempts: 1, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 20, p90_s: 60}
budgets:
  T1: {usd: 0.2, wall_s: 300}
  T2: {usd: 0.5, wall_s: 900}
  T3: {usd: 1.0, wall_s: 1800}
eta_priors:
  select: {p50_s: 1, p90_s: 2}
knowledge:
  noetrix_queries: ["choosing a database engine"]
  argus: never
goldens: [goldens/db_known.yaml]
changelog:
  - {version: 1.0.0, date: 2026-11-01, note: "the compile fixture"}
---

# Select a database engine

## Purpose

Pick an engine from the table, and record why.

## Procedure

### `select`

Look up `skills/cmp.core/tables/engine.csv`; first match wins. A tie stays a tie.

### `adr`

Write the decision record, resolving a tie with the owner's pick.
