---
id: math.derive_test
version: 1.0.0
title: Derive and verify (cookbook-test fixture with no dataset, no profiler step)
area: math
status: draft
tier_min: T1
desk: analyst.statistics
match:
  intents: [derive]
  keywords: [derivative]
  data_kinds: []
  question_kinds: [empirical]
params: {}
requires: []
produces:
  - {name: report, kind: report.md, deliverable: true}
preregistration: null
skills: [cli.pick]
steps:
  - id: derive
    kind: agent_task
    agent: analyst
    desk: statistics
    skills: [cli.pick]
    inputs: []
    outputs:
      - {name: report, kind: report.md}
    tools: [sandbox.exec.py, artifact.write]
    budget: {usd: 0.20, tokens: 60000, wall_s: 60, tool_calls: 10, sandbox_cpu_s: 300}
    retry: {max_attempts: 2, on: [transient], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 40, p90_s: 80}
budgets:
  T1: {usd: 0.5, wall_s: 300}
eta_priors:
  derive: {p50_s: 40, p90_s: 80}
knowledge:
  noetrix_queries: []
  argus: never
goldens: [goldens/derive.yaml]
changelog:
  - {version: 1.0.0, date: 2026-11-10, note: "the cookbook-test fixture"}
---

# Derive and verify

## Purpose

Derive a closed form and verify it.

## Procedure

### `derive`

Derive it.
