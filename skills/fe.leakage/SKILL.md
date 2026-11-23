---
name: fe.leakage
version: 1.0.0
description: Screen the staged rows for a column that (almost) determines the target before any model is fitted, with the fixed leak.target_in_features rule.
provides:
  checks: [checks/leakage_checks.py]
loads_for: [eda.profile, ml.tabular_classification]
desk: analyst.eda
---

# fe.leakage

A column that determines the target on the rows in hand is a leak candidate: it is usually recorded after the outcome
(a churn reason, a refund amount, a status written at closure). `leak.target_in_features` screens for it on the staged
dataset. It runs on the platform, in the profile step's acceptance; the agent does not run it and never re-implements it.

## The rule

- Rows with a null target are left out; `details.n` is the count that remains.
- A categorical target (a text or bool target, always; a numeric one with at most 20 distinct values) runs three rules per
  column, in file order. With more than two classes each rule runs on the whole target and on every class against the rest
  (classes with at least 5 rows on both sides; separation still needs 20 per class), and the largest value counts. `presence`: for a column with
  at least 5 nulls and 5 non-nulls, whatever its cardinality, the Goodman-Kruskal lambda of the target given "is null" is at least
  0.95 (trap 4's definition: non-null only for one class; a text cancel date read from a CSV is caught here). `separation` (a
  two-class view): a numeric or datetime column with more than 20 distinct values, or an ISO-date string column, has an AUC (Mann-Whitney)
  of at least 0.99 on its non-null rows; a string column that matches the ISO pattern but holds a value that is not a date
  (`0000-00-00`, `2024-02-30`) is not a date column. `levels`: the lambda of the target given the column's levels,
  `(sum over levels of the largest class count - largest class total) / (n - largest class total)`, is at least 0.95. A flag gives
  `fail` (a gate: the owner decides whether the column is a feature). Levels with fewer than 5 rows are pooled before lambda.
- For `levels` a numeric or datetime column with more than 20 distinct values is cut into at most 10 quantile bins first (a value
  that fills a whole bin's share of the rows, such as the zeros of a zero-inflated amount, is its own level).
- With fewer than 20 rows per class on average nothing can be assessed: the status is `warn` (`details.reason` `too_few_rows`),
  never `pass`. With no flag and every feature column not assessed the status is `warn` (`details.reason` `nothing_assessed`).
- The message and details name columns, never a class label or a cell value.
- A continuous target (numeric with more than 20 distinct values): `copy` (a column equal to the target on at least 95 % of the rows) and
  `rank_copy` (a numeric column with |Spearman rho| of at least 0.999 on the non-null pairs).
- The constants are fixed in the function (`MIN_LAMBDA`, `MIN_AUC`, `MIN_RANK_COPY`, `MIN_LEVEL_ROWS`, `MIN_ROWS_PER_LEVEL`,
  `MAX_LEVELS`, `MAX_NUMERIC_BINS`); no cookbook argument can weaken them.

## Residuals (state them; never write "no leakage")

- A non-monotone numeric leak that neither the bins nor the AUC separate passes here; a correlation screen
  (`leak.suspicious_correlation`) is added with the ML cookbook.
- A post-outcome date as text in a non-ISO format (`03/15/2024`) with no nulls is not parsed: it is listed as not assessed.
- A coarsened copy of a continuous target (quantile bands, numeric or text) and a numeric copy stored as text (`$1,234.50`)
  against a continuous target pass.
- A near-separator with a few overlapping positives at low prevalence (AUC about 0.985) passes.
- A leak written as a sentinel value in place of null (`-`) with many distinct values for one class passes; the column is listed
  as not assessed.
- A column with too many levels for its rows (more than one level per 20 rows: ids, free text) and no nulls is not assessed; it is
  listed in `details.not_assessed`.
- With a continuous target only copies and monotone copies are screened.
- A pass means "no column met the screen on these rows at this resolution", not that the features are free of leakage.
