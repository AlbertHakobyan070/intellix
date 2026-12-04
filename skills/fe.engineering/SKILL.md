---
name: fe.engineering
version: 1.0.0
description: Build every stateful preprocessing step inside a scikit-learn Pipeline fitted per training fold, from raw columns, and report the fitted fold statistics that leak.preprocessing_in_pipeline recomputes from the staged rows.
provides:
  checks: [checks/pipeline_checks.py]
loads_for: [ml.tabular_classification]
desk: analyst.ml
---

# fe.engineering

A scaler, imputer, encoder, resampler or selector fitted once on all rows lets the validation and holdout rows shape the
features the model is scored on. The scores then look better than they will be (Hastie, Tibshirani & Friedman 2009,
section 7.10.2; Kaufman et al. 2012). `leak.preprocessing_in_pipeline` is a floor check: it gates, it runs on the platform in the
features step's acceptance, and the agent does not run it and never re-implements it.

## The procedure (scikit-learn 1.9.1 in the image)

1. Start from the raw columns of the staged dataset. Do not overwrite a raw column in place before the pipeline.
2. Put every stateful step in one `Pipeline` (or `ColumnTransformer` inside it) and fit it per outer training fold, for
   example through `cross_validate(pipeline, ..., return_estimator=True)`. Never call `fit` on all rows before the CV loop.
   - Imputation with missing indicators, scaling for linear models, one-hot for low cardinality.
   - High cardinality: `TargetEncoder` keeps CatBoost's point (target statistics that do not leak the row's own label)
     only because its `fit_transform` cross-fits (Micci-Barreca 2001; Prokhorenkova et al. 2018). So it must sit inside the
     `Pipeline`, and `fit(X).transform(X)` on training data is a leak.
   - Date decompositions and domain aggregates use only data available before the row's observation time.
3. Write `feature_report` (`result.json`):

   ```json
   {"preprocessing": [{"name": "scaler", "kind": "scaler", "inside_pipeline": true, "fitted_on": "train_folds"}],
    "pipeline_input_columns": ["x1", "x2", "plan"],
    "fold_stats": [{"step": "scaler", "column": "x1", "fold": 0, "n": 1280, "mean": 0.0123456789012345}]}
   ```

   - `preprocessing` lists **every** stateful step: `kind` is one of `scaler`, `imputer`, `encoder`, `resampler`, `selector`,
     `other`; `fitted_on` is `train_folds` or `all_rows`.
   - `fold_stats`: for each `scaler` step, 1 to 5 numeric raw columns of `pipeline_input_columns`, finite with no null in the
     CV rows, that reach the step untransformed. Pick non-constant columns: a column with fewer than 2 distinct values in the CV
     rows carries no evidence and is refused. For each such column and each outer fold k = 0..K-1 of repeat 0 (K = `split_spec.n_splits`): `mean` is the
     fitted `StandardScaler.mean_[j]` of fold k's fitted pipeline, read from the fitted object (not recomputed), written as a
     full-precision float, and `n` is fold k's training-row count. An `imputer` step with the mean strategy may report
     `SimpleImputer.statistics_[j]` the same way.

## leak.preprocessing_in_pipeline (M5b Revision 17.5, as 17.11 Q3 rules it)

The binds: `report: $artifact.feature_report`, `rows: $dataset.dataset`, `split_spec: $artifact.split_spec`,
`holdout_keys: $dataset.holdout_keys`, `purged_keys: $dataset.purged_keys`.

- **The CV rows** (N): the staged rows minus the holdout and the purge (one-holdout form), or every row (fold form). Keys follow
  ml.validation_design's fingerprint rules (`_row` is the 0-based position, else the named key column).
- **`fail`** lists each failure in `details.failures`:
  - `outside_pipeline` (`inside_pipeline` false) and `fitted_on_all_rows`, for any kind;
  - `column_not_raw`: a `pipeline_input_columns` name the staged rows lack;
  - for each reported `(step, column)` with K >= 2, the recomputation:
    1. `one_fit_reused`: the fold means differ by at most `1e-12 x max(1, max |mean_k|)`: one fit reused for every fold;
    2. `not_train_fold_stats` (every scheme but the two forward-chaining ones and `stratified_holdout_80_10_10`):
       `sum_k n_k != (K-1) N`, or `|sum_k n_k mean_k - (K-1) S| > 1e-9 (K-1) sum |x| + 1e-9`, with S the sum of the column
       over the CV rows. Every CV row sits in exactly K-1 training folds of a partition, so these are identities for honest
       training-fold statistics; they break when holdout, purged or resampled rows entered the fits;
    3. forward-chaining schemes: test 1, and `not_train_fold_stats` when some fold's `n` is at least N.
- **K = 1** (`stratified_holdout_80_10_10`) runs no statistics test (`details.recomputed: false`). At n >= 100 000 a scaler fitted
  on all rows shifts the scale by only O(1/sqrt(n)).
- **`error`**: `feature_report_invalid` (a malformed report; a `fold_stats` column missing from the rows or from
  `pipeline_input_columns`, not numeric, with a null or a non-finite value in the CV rows, or with fewer than 2 distinct values
  there; folds other than exactly 0..K-1; a scaler step with no `fold_stats` or more than 5 columns),
  `holdout_keys_invalid`, `purged_keys_invalid`, `spec_invalid` (no int `n_splits` or string `scheme`).
- Messages and details carry step and column names, reasons and row counts, never a row value.

## Residuals (state them; never write "no leakage")

- Encoders, resamplers and selectors are claim-only. A selector fitted with the target on all rows is the harmful one (Ambroise
  & McLachlan 2002), and so is a target encoder fitted outside its cross-fitting; neither is recomputed.
- A resampler is caught only through the row counts. The image has no imbalanced-learn, so a resampler is hand-written.
- An analyst who fabricates consistent statistics passes. The check is a tripwire for honest mistakes, not a proof, the same
  limit as the holdout fingerprint's `train_keys`.
- A raw column overwritten in place keeps its raw name, so `column_not_raw` does not see it; the recomputation does, for the
  columns `fold_stats` reports.
