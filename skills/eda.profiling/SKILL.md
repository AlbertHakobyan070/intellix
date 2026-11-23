---
name: eda.profiling
version: 1.0.0
description: Describe a dataset from its platform-built profile without touching the outcome, and restate the profiler's PII flags as entity types.
provides:
  checks: [checks/profiling_checks.py]
  templates: [templates/profile_report.md]
loads_for: [eda.profile]
desk: analyst.eda
---

# eda.profiling

The describe procedure of `eda.profile`. The step is descriptive only: no test, no p, no model, no claim about a population.
Every count is stated with the rows behind it ("12 of 60 rows").

## Procedure

1. Read the dataset and the `profile` input (schema, per-column null counts, cardinality, `pii`, `time_index`, `groups`,
   `target`).
2. Compute, over the rows:
   - exact duplicate rows over all columns, and again with an id column excluded (state which);
   - constant columns (one distinct value, nulls counted as a value);
   - per-column missing count and missing share.
3. When `time_index.present` is true, report the time range and the gaps (the largest gap and how many intervals are longer than
   the median interval). When `groups.present` is true, report the entity repeats (rows per entity: minimum, median, maximum).
4. Only when the step names a target, report the pooled target class shares (or, for a continuous target, the pooled
   distribution). Never split the target by any other column.
5. PII: restate the profiler's flags as entity types per column, never values. Name the sample limit: the profiler scans
   `sample_rows` rows per column, so a column that is not flagged may still hold PII outside the sample.
6. Write `summary` (`result.json`) holding every number the report states, then write the report from
   `templates/profile_report.md`, in its heading order. `report.numbers_traced` resolves numbers against `summary`; a number
   that only appears in a notebook cell is untraced.

## What not to write

- Never write "no leakage" or "no leakage found". The leakage screen is the `leak.target_in_features` check on the profile
  step; this step does not see its outcome and does not repeat it.
- No interpretation of why values are missing, and no recommendation of a method.

## Limitations section

`## Assumptions and limitations` is required (`report.limitations_present`). It states at least: the counts describe these rows
only; the PII scan covers `sample_rows` rows per column; the leakage screen is a separate check with its own residuals.
