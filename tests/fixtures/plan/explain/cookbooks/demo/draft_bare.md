---
id: demo.draft_bare
version: 1.0.0
title: Demo - a stable cookbook with every plain and technical explanation
area: demo
status: draft
tier_min: T1
desk: analyst.statistics
match:
  intents: [demo_explain]
params:
  alpha:
    type: float
    default: 0.05
    min: 0.001
    max: 0.2
    description: "the two-sided significance level"
  layout:
    type: enum
    values: [long, wide]
    required: true
    description: "long: one row per observation; wide: one column per arm"
requires: []
produces: []
preregistration: null
skills: []
steps:
  - id: approve
    kind: gate
    gate: {kind: approve, prompt: "Go ahead?", default: approve}
budgets:
  T1: {usd: 0.1, wall_s: 60}
eta_priors: {}
knowledge: {}
goldens: []
changelog:
  - {version: 1.0.0, date: 2026-11-24, note: "the explain lint's fixture"}
---

# Demo: labelled

## Procedure

### `approve`

Ask the owner.
