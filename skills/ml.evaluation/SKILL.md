---
name: ml.evaluation
version: 1.0.3
description: Report cross-validated baselines and the tuned model fold by fold, fix the calibrator, threshold and train/validation gap on validation folds, score the holdout once, and let the platform trace every number and gate an implausible score.
provides:
  checks: [checks/evaluation_checks.py]
  templates: [templates/cv_metrics.v1.schema.json, templates/classification_metrics.v1.schema.json, templates/final_choice.v1.schema.json]
loads_for: [ml.tabular_classification]
desk: analyst.ml
---

# ml.evaluation

A model's numbers are evidence only when they trace to the folds that produced them and the holdout was looked at once. This pack
fixes the three artifacts the ML steps write and the checks the platform runs on them. The checks run on the platform, in each
step's acceptance; the agent does not run them and never re-implements them. They read the JSON artifacts only: they cannot open
a model, so every number below is the analyst's statement, traced for internal consistency.

## 1. The artifacts

- **`cv_metrics.v1`** (`baseline_metrics` at baselines, `tuning_metrics` at tune). One entry per model with every fold of every
  repeat, each `(fold, repeat)` of `n_folds x repeats` exactly once: `{fold, repeat, train: {...}, validation: {...}}`, and a
  `summary` per metric of the validation scores (`mean`, sample `sd` with ddof 1, `n`).
  - Every fold's `train` and `validation` carry **`roc_auc`** in addition to the primary metric, whatever the primary metric is.
    Scores are in [0, 1] (`log_loss` in [0, inf)). For a multiclass target, roc_auc is the macro one-vs-rest AUC
    (`roc_auc_score(y, proba, multi_class="ovr", average="macro")`); chance is still 0.5 (Hand & Till 2001).
  - `greater_is_better` is false for `log_loss` and `brier`, true for the other four; any other pairing is `metrics_invalid`.
  - `tuning` is null for the baselines, and the nested search for the tuned model (`scheme` equal to `split_spec.tuning`).
- **`final_choice.v1`** (finalize). The calibrator, the threshold and the train/validation gap, all fixed on validation folds
  **before any holdout label is read**. It has no holdout field at any depth (`additionalProperties: false` on the body and on each block); its one optional root key besides the fields below is
  `prereg`, the charter's pre-registration echo. `calibration` is null when no calibrator was fitted.
- **`classification_metrics.v1`** (score). The one scoring of the holdout: its fingerprint, `n_scorings`, the primary metric
  with its bootstrap CI, the secondary metrics (the holdout Brier score among them), the baselines' holdout scores and the
  slices.

**The fields.** No cell can read a template, so these are their fields; every one is required unless marked optional, and
`schema.json` retries the step when one is missing or misnamed. `schema_version` is the integer `1` in all three;
`primary_metric` is one of `pr_auc`, `roc_auc`, `log_loss`, `brier`, `f1`, `balanced_accuracy`.

- `cv_metrics.v1`: `schema_version`, `primary_metric`, `greater_is_better`, `n_folds`, `repeats`, `seed` (integers),
  `models` (a non-empty list, never a key named after the artifact), `tuning` (`null` at baselines; at tune an object with
  `scheme`, `inner_n_splits`, `search`, `n_candidates`, `budget_s`). Each entry of `models`: `name` (`dummy_most_frequent`,
  ...), `family`, `params` (an object, `{}` when none), `folds` (each with `fold`, `repeat` (0-based integers), `train` and
  `validation`, both scores objects carrying `roc_auc` and the primary metric) and `summary` (`{<metric>: {mean, sd, n}}`).
- `final_choice.v1` (no other key at any level, but the root `prereg` echo): `schema_version`, `primary_metric`, `positive_class`; `model` with `name`
  and `family`; `calibration` with `method` (`isotonic` or `sigmoid`), `fitted_on` (`"validation_folds"`), `brier_before`,
  `brier_after`, `n_bins` and `n_oof_rows` (the pooled out-of-fold rows the calibrator was fitted on), or `null`; `threshold` with `value`, `chosen_on` (`"validation_folds"`), `cost_ratio` (a
  number or `null`) and `rule` (`f1_max`, `youden` or `cost`); `train_validation_gap` with `train`, `validation` and
  `relative_gap`.
- `classification_metrics.v1`: `schema_version`, `primary_metric`, `positive_class`; `model` with `name` and `family`;
  `holdout` with `fingerprint` (the 64-hex holdout fingerprint), `n_rows`, `n_scorings`, `primary` (with `value`, `ci_low`,
  `ci_high`, `ci_method`, `n_boot`, `seed`), `secondary` (an object keyed by metric) and `baselines` (an object keyed by
  model name); `slices`, a list (`[]` when none) of objects with `column`, `level`, `n` and `primary`.
  - `baselines` maps a baseline name to its holdout primary score as a plain number: refit each pre-registered baseline on the
    `train_keys` rows to get it. Those predictions do not count in `n_scorings`, which counts the frozen `model` only.
  - `secondary` maps a metric to its holdout value as a plain number, never an object, a list or null; curves go only in
    `evaluation_figures` or in a root key of your own. `slices[].level` is a string, an integer, a boolean or null; `slices` is `[]` unless the step names fairness columns.
  - `train_keys` (finalize) and `scored_keys` (score) are Parquet tables with exactly one column, named and typed as
    `holdout_keys.columns[0]` (a `_row` column or integer keys stay int64, never strings), with no label, score, prediction or fold
    column. `scored_keys` lists each holdout key once; `train_keys` lists the rows the model was refitted on (zero rows in the fold form).

## 2. Procedure

1. **Baselines** (`dummy_most_frequent`, `dummy_stratified`, `logistic_regression_l2`, `gradient_boosting_default`) are
   cross-validated on the outer folds of `split_spec`, never on the holdout or purged rows. Write every fold's train and
   validation scores, then the summaries computed from them.
2. **Tune** inside the outer folds (`RandomizedSearchCV` in each outer training fold; `n_iter` fixed from a timed pilot fit before
   the search, never raised after seeing scores). Score the tuned pipeline on the same `(fold, repeat)` outer folds as the
   baselines, so the comparison is paired.
3. **Finalize**: refit the chosen pipeline on the training rows (all rows minus holdout and purge), cross-fit the calibrator
   on validation folds by the pre-registered `calibration_method_rule` (sigmoid under 1000 pooled out-of-fold rows, else
   isotonic; write the count as `n_oof_rows`), pick the threshold on out-of-fold predictions, and compute the train/validation gap.
   Never read a holdout label here.
4. **Score**: load the frozen model and `final_choice`, predict the holdout once, and write `n_scorings: 1`.

## 3. The checks

| id | step | rule (fail unless ...) |
|---|---|---|
| `model.baselines_present` | baselines | each `required` model is present with at least 2 folds of finite primary validation scores |
| `model.cv_fold_std_reported` | baselines | each model's `summary[primary]` mean, sample SD and n equal the recomputation from its folds (within `1e-9 x max(1, abs(x))`) |
| `model.implausible_score` | baselines (gate) | no model, dummies included, has a cross-validated mean validation **ROC AUC** of at least `IMPLAUSIBLE_AUC` = 0.95 (Gini 0.90) |
| `model.tuning_nested` | tune | the search scheme is `split_spec.tuning`, with at least 2 inner splits unless it is `inner_validation_split` |
| `model.beats_baseline_with_margin` | tune (warn) | the best tuned model beats the named baseline on paired folds by more than one corrected standard error |
| `model.calibration_reported` | finalize | `calibration` is isotonic or sigmoid, fitted on `validation_folds`, Brier scores in [0, 1], `n_bins` at least 2; under the pre-registered rule, `n_oof_rows` given and the method the rule names |
| `model.threshold_from_validation` | finalize | `threshold.chosen_on` is `validation_folds` |
| `model.train_test_gap` | finalize (warn) | the recomputed relative gap is at most `max_relative_gap` |
| `model.holdout_scored_once` | score (abort) | `holdout.n_scorings` is 1 |
| `model.slice_metrics` | score (warn) | each requested fairness column has slices with `n` and the primary metric; none requested is an explicit `pass` |

An input a check cannot read is `error` `metrics_invalid`.

### The implausible-score gate

The gate always reads cross-validated ROC AUC: it is threshold-free and prevalence-free, and a near-perfect log loss, Brier score
or PR-AUC implies a near-perfect AUC, so it loses no leak the primary metric would catch and has one false-alarm rate for all six
metrics. Chance is 0.5, so the normalised gain is `2 AUC - 1`, the Gini coefficient (Hand & Till 2001). 0.95 corresponds to a
best balanced accuracy of about 0.88 and a PR-AUC of about 0.90 at prevalence 0.30. The mean is recomputed over every fold of
every repeat; the analyst's summary is not used. The constant is fixed in the module; no cookbook argument can weaken it. A
legitimate near-separable domain (device fingerprints in fraud, a deterministic business rule) is confirmed by the owner at the
gate.

### The corrected paired comparison

Folds pair by `(fold, repeat)`. With d the per-fold differences in the metric's direction, J their count and K the outer
`n_folds`, the tuned model beats the baseline when `mean(d) > sd(d) x sqrt(1/J + 1/(K-1))`, the Nadeau-Bengio corrected
standard error (Nadeau & Bengio 2003; Bouckaert & Frank 2004); with `sd(d)` 0, when `mean(d) > 0`. An unpaired comparison of fold
spreads would call a model that wins every fold by 0.02 "not beaten".

## 4. Residuals (state them)

- Every number is the analyst's statement; the checks trace folds against summaries and the gap against its parts, but cannot
  prove the scores came from the model on the stated rows.
- The implausible-score gate runs at baselines only. A leak that only the tuned model exploits is not tested there; the default
  boosting baseline on the same features shows the common ones.
- `n_scorings` counts within one attempt. The finalize/score split (score has `max_attempts: 1` and asks the owner on any
  failure) is what keeps a platform retry from looking at the holdout twice; it does not stop a dishonest refit inside score.
