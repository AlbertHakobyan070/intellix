---
id: demo.value_labels_keys
version: 1.0.0
title: Demo - a stable cookbook with every plain and technical explanation
area: demo
status: stable
tier_min: T1
desk: analyst.statistics
explain:
  plain: "Checks whether two groups differ, and says how sure we can be."
  technical: "A table-chosen comparison of two arms with the effect and its interval reported first."
match:
  intents: [demo_explain]
params:
  alpha:
    type: float
    default: 0.05
    min: 0.001
    max: 0.2
    description: "the two-sided significance level"
    label: "Significance level"
    explain:
      plain: "How strong the evidence must be before we call a difference real. Smaller is stricter."
      technical: "The two-sided type I error rate; the interval has level one minus this value."
  layout:
    type: enum
    values: [long, wide]
    required: true
    description: "long: one row per observation; wide: one column per arm"
    label: "Table shape"
    explain:
      plain: "How your table is laid out."
      technical: "Whether arms are rows sharing an arm column or separate columns."
    value_labels: {long: "One row per measurement", tall: "One column per group"}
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
