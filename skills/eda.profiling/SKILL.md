---
name: eda.profiling
version: 1.3.0
description: Describe a dataset from its platform-built profile without touching the outcome, and restate the profiler's PII flags as entity types.
provides:
  checks: [checks/profiling_checks.py, checks/dq_checks.py]
  templates: [templates/profile_report.md]
loads_for: [eda.profile, stats.ab_test, ml.tabular_classification]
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

## Data-quality guards (experiments)

`stats.ab_test` runs three guards on its profile step: `dq.rows_min` (abort below the minimum row count), `dq.unique_key` (gate when
the randomisation unit repeats, so rows are not the unit of analysis; the message never prints a key value) and `dq.arms_present`
(abort with fewer than two arms, more than `max_arms` when set (stats.ab_test sets 2: k-arm experiments are outside it), an
empty arm or a control arm that is not an arm).

## Data-quality guards (classification)

`ml.tabular_classification` runs `dq.target_present` on its profile step (abort): rows with a null target are left out, and the
target needs at least 2 classes, each with at least `min_class_count` rows (the bound is inclusive). A target column that is
absent is the `target_missing` error. The message and details state counts only (classes, the smallest class, the classes under
the bound), never a class label.

It then runs `dq.target_categorical` (abort, `allowed: [binary, multiclass]`): the profiler's `target.type` must be one of
`allowed`, so a continuous target (a float with a fractional value, or a numeric column with more levels than the profiler's
multiclass bound) is refused before any table picks a classifier; the message names the type and points to
`ml.tabular_regression`. A null type is `target_missing`, an empty or non-string `allowed` is `spec_invalid`.
