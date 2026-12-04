---
name: fe.leakage
version: 1.1.0
description: Screen the staged rows for a column that (almost) determines or tracks the target before any model is fitted, with the fixed leak.target_in_features and leak.suspicious_correlation rules.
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

## leak.suspicious_correlation (the ML cookbook's second screen)

`leak.suspicious_correlation` runs after `leak.target_in_features` on the same rows and the same target, also as a gate, and also
on the platform.
- It first runs `leak.target_in_features`. Its errors (`target_missing`, `target_constant`, ...) are this check's errors. The
  columns it flags are listed in `details.already_flagged` and are not screened again: they are reported there, not twice.
- Every other numeric, bool or datetime column is screened on the rows with a non-null target:
  - a categorical target (the rule above): the single-feature AUC, `max(AUC, 1 - AUC)`, the Mann-Whitney statistic over
    average ranks on the column's non-null rows. With more than two classes, each class against the rest (the largest counts).
    A side with fewer than 20 non-null rows is not computed;
  - a continuous target: |Spearman rho| on at least 20 pairwise non-null rows.
- A column at or above `MIN_ASSOC` = 0.98, a module constant no cookbook can weaken, gives `fail`.
- No screened column assessable (text columns, too few rows per class, a constant column under a continuous target) gives `warn`
  (`details.reason` `nothing_assessed`).
- The details give the largest association and its column (`max_assoc`, `max_assoc_column`), never a cell value.

## Residuals (state them; never write "no leakage")

- A non-monotone numeric leak that neither the bins nor the AUC separate passes both screens (the correlation screen measures
  rank association only).
- A post-outcome date as text in a non-ISO format (`03/15/2024`) with no nulls is not parsed: it is listed as not assessed.
- A coarsened copy of a continuous target (quantile bands, numeric or text) and a numeric copy stored as text (`$1,234.50`)
  against a continuous target pass.
- A near-separator with a few overlapping positives at low prevalence (AUC about 0.985) passes `leak.target_in_features`; a
  numeric one fails `leak.suspicious_correlation`. A near-separator under AUC 0.98 (a label echo with 3 % of its values flipped
  is 0.97) passes both.
- A leak written as a sentinel value in place of null (`-`) with many distinct values for one class passes; the column is listed
  as not assessed.
- A column with too many levels for its rows (more than one level per 20 rows: ids, free text) and no nulls is not assessed; it is
  listed in `details.not_assessed`.
- With a continuous target only copies, monotone copies and monotone associations (|rho| at least 0.98) are screened.
- Text columns are not screened for correlation.
- `leak.suspicious_correlation` compares a point estimate with 0.98. With 20 rows on the smaller side (the cookbook's class
  floor), a legitimate feature with true AUC 0.95 reaches 0.98 about 20 % of the time (0.97: about 44 %). With 60 positives
  against 140 negatives the rates are about 1 % and 19 %; with 600 against 1400 they are about 0. The gate asks the owner, so
  read a flag on a small class as weak evidence.
- A pass means "no column met the screen on these rows at this resolution", not that the features are free of leakage.
