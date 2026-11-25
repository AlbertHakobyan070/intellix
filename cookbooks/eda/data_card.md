---
id: eda.data_card
version: 1.0.0
title: "Data card: rows, columns, column types, gaps and personal-data flags of one table, computed by code"
area: eda
status: stable
tier_min: T1
desk: analyst.eda
explain:
  plain: "Counts what is in a table you sent without a request: rows, columns, what kind of values each column holds, which columns have gaps and which look like personal data. Code does it; no AI reads your data and nothing is spent. It runs no test and draws no conclusion."
  technical: "One outcome-blind profiler.profile step (data_profile.v1) that also writes the table preview: head and tail rows with the PII-flagged columns masked. The chat card's counts and flags are a pure function of the profile (render.data_card). No agent step and no model call; a kernel-seconds budget only. The PII scan covers a sample of rows per column plus the rows shown."
match:
  intents: []
  keywords: []
  data_kinds: []
  question_kinds: []
params: {}
requires:
  - {name: data, kind: dataset.tabular, contract: tabular.v1}
produces:
  - {name: profile, kind: profile.json, schema: data_profile.v1, deliverable: true}
  - {name: table_preview, kind: table_preview.json}
preregistration: null
skills: []
steps:
  - id: profile
    kind: tool
    tool: profiler.profile
    args: {dataset: $inputs.data, outcome_blind: true}
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}, {name: table_preview, kind: table_preview.json}]
    budget: {wall_s: 90, sandbox_cpu_s: 90}
    eta_prior: {p50_s: 30, p90_s: 90}
budgets:
  T1: {usd: 0, wall_s: 120}
eta_priors:
  profile: {p50_s: 30, p90_s: 90}
knowledge:
  noetrix_queries: []
  argus: never
goldens: [goldens/data_card.yaml]
changelog:
  - {version: 1.0.0, date: 2026-11-25, note: "first version (ADR-0018 2.1, M4b Revision 30 item 1): the data card run of a table sent without a request; one outcome-blind profiler.profile step writing the profile and the table preview, no agent step, no model call"}
---

# Data card

## Purpose

Show the owner what a table holds as soon as it arrives, before any request: how many rows and columns, what kind of
values each column holds, which columns have gaps, which look like personal data, and which hold one value only or a
different value in every row. The platform's profiler computes the profile (`data_profile.v1`) and the table preview; the
card's counts and flags are computed from the profile by fixed rules, so the chat and the console never disagree.

## When to use, when not

The ingest starts it for a CSV, TSV or Parquet file sent with no request; classification never picks it, and it has no
parameter. It is descriptive and outcome-blind: it runs no test, selects no method, fits no model and names no column in
the chat. For a written description of a table, with duplicates, time range and entity repeats, use `eda.profile`.

## Procedure

### `profile`

`profiler.profile` on the table with `outcome_blind: true` and no layout column (the `none` layout), so the profile has no
outcome or arms. The step declares a second output of kind `table_preview.json`, so the profiler's fixed cell also writes
the head and tail rows, with every column the scanner flagged in the profile sample or in the rows shown masked. The step
reads only the table and writes the two documents; no prompt reads either.

## Interpretation language

The chat card carries counts only: "sales.csv · 12,340 rows × 9 columns · 2 dates, 4 numbers, 3 text · 3 columns have gaps
(worst 12 %) · 1 column looks like personal data (masked)". A flag that could not be computed for this file reads "not
checked for this file", never "no".

## Pitfalls

- Reading "looks like personal data" as a guarantee: the scanner covers a sample of rows per column plus the rows shown.
- Reading "every value is different" as an identifier: it may be free text or a continuous amount.
- Treating a gap share as a reason to drop a column: it is a display convention, not a test.

## References

- Regulation (EU) 2016/679 (GDPR), Art. 4(1).
