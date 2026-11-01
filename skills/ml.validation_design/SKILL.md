---
name: ml.validation_design
version: 1.0.0
description: Choose the cross-validation and holdout scheme from the data profile (time, entities, imbalance, size), fingerprint the holdout before training, nest tuning, and run the leakage checks before any model is fitted.
provides:
  tables: [tables/cv_scheme.csv]
  checks: [checks/no_temporal_leakage.py]
  rubrics: [rubrics/validation.v1.md]
  templates: [templates/split_spec.v1.schema.json]
loads_for: [ml.tabular_classification, ml.tabular_regression, ml.imbalanced_classification, ts.forecast_ml, nlp.text_classification, dl.train_finetune]
desk: analyst.ml
---

# ml.validation_design

A model's reported score is only as honest as its split. This pack decides the
split from the profile before the outcome is modelled, writes it into the
pre-registration (`cv_scheme`, `holdout_fingerprint`) and refuses to continue when
the split leaks.

## 1. Inputs the table reads

| Input path | Meaning | How the profiler computes it |
|---|---|---|
| `profile.time_index` | the rows carry a meaningful time order relevant to the prediction | a datetime column declared as the observation time, or the goal says "forecast", "next month", "future" |
| `profile.groups_present` | several rows per entity (customer, device, patient, store) | an id column whose values repeat; or a declared entity key |
| `task.target_type` | `binary`, `multiclass`, `regression` | from the target's dtype and cardinality |
| `profile.class_min_share` | the share of the rarest class | counts; `null` for regression |
| `profile.n_rows` | rows after cleaning | count |

`forecast_horizon` (used by the embargo) comes from the goal; when it is not
stated the planner asks before the lock.

## 2. Procedure

1. **Look up** `tables/cv_scheme.csv` → `MethodChoice` with `scheme`, `n_splits`,
   `repeats`, `embargo`, `tuning`, `holdout`, `fingerprint`. Time wins over
   everything: a time index always yields forward chaining with an embargo at
   least as long as the horizon (Bergmeir & Benítez 2012; López de Prado 2018).
2. **Cut the holdout first**, before any feature engineering that looks at the
   outcome. Compute the **holdout fingerprint**: `sha256` over the sorted holdout
   keys (row ids, entity ids or the time block boundaries) and write it into the
   pre-registration. Training never touches those keys; the grounding pass verifies
   the fingerprint of the rows the final metric was computed on.
3. **Run the leakage checks** (`checks/no_temporal_leakage.py`) on the proposed
   split and fail the step on any `fail`:
   - `check_no_temporal_leakage(train_times, test_times, embargo=horizon)`;
   - `check_split_disjoint(train_keys, test_keys, key_name=...)` for row keys and
     for entity keys;
   - `check_features_not_after_label(feature_times, label_times)` for every
     time-stamped feature.
4. **Nest the tuning.** Hyper-parameters are chosen inside the training folds
   (`tuning: nested`); the outer folds report. Reporting the score of the fold that
   picked the hyper-parameters is the commonest optimistic bias (Varma & Simon
   2006; Cawley & Talbot 2010).
5. **Fit preprocessing inside the pipeline.** Scalers, encoders, imputers, target
   encoders and resamplers are fitted on each training fold only (scikit-learn
   `Pipeline`); target encoding uses an inner split. Oversampling before the split
   is leakage.
6. **Emit `split_spec.v1`** (`templates/split_spec.v1.schema.json`): the scheme, the
   fold assignment digest, the holdout fingerprint, the embargo and the checks'
   results. Every later model step cites it.

## 3. What to report

Fold scores with their mean **and** standard deviation (the `model.cv_fold_std`
signal), the holdout score once, the gap between training and validation scores
(`model.train_test_gap`), and the baseline's score on the same folds. A model
that beats a dummy baseline by less than the fold standard deviation has not
beaten it.

## 4. Pitfalls this pack prevents

- **Random splits on time-indexed data** — the model sees the future.
- **An entity in both splits** — memorisation scored as generalisation (Roberts et
  al. 2017).
- **Duplicates across splits** — exact or near-duplicate rows (Kapoor & Narayanan
  2023 found this in a majority of leakage cases they reviewed).
- **Features computed with future information** — aggregates over a window that
  ends after the label time.
- **Choosing the scheme after seeing results** — the scheme is in the
  pre-registration lock.

## 5. References

Bergmeir & Benítez 2012 · Bergmeir, Hyndman & Koo 2018 · Hyndman & Athanasopoulos
2021 (FPP3 §5.10) · Tashman 2000 · López de Prado 2018 (ch. 7) · Roberts et al.
2017 · Kohavi 1995 · Varma & Simon 2006 · Cawley & Talbot 2010 · Hastie, Tibshirani
& Friedman 2009 (§7.10) · Saito & Rehmsmeier 2015 · Kaufman et al. 2012 · Kapoor &
Narayanan 2023.
