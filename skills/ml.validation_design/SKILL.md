---
name: ml.validation_design
version: 1.1.2
description: Choose the cross-validation and holdout scheme from the data profile (time, entities, imbalance, size), fingerprint the holdout before training, nest tuning, and run the leakage checks before any model is fitted.
provides:
  tables: [tables/cv_scheme.csv]
  checks: [checks/no_temporal_leakage.py, checks/fingerprint.py]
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
| `task.target_type` | `binary`, `multiclass`, `continuous` | from the target's dtype and cardinality |
| `profile.class_min_share` | the share of the rarest class | counts; `null` for a continuous target |
| `profile.n_rows` | rows after cleaning | count |

`forecast_horizon` (used by the embargo) comes from the goal; when it is not
stated the planner asks before the lock.

## 2. Procedure

1. **Look up** `tables/cv_scheme.csv` → `MethodChoice` with `scheme`, `n_splits`,
   `repeats`, `embargo`, `tuning`, `holdout`, `fingerprint`. Time wins over
   everything: a time index always yields forward chaining with an embargo at
   least as long as the horizon (Bergmeir & Benítez 2012; López de Prado 2018).
2. **Cut the holdout first**, before any feature engineering that looks at the
   outcome. Compute the **holdout fingerprint** (`checks/fingerprint.py`; M5b
   Revision 17 §17.4.1) over the `holdout_keys` and `purged_keys` tables of step 3
   and write it, bare lowercase hex, into `split_spec.holdout_fingerprint`; the
   lock at `features` copies it into the pre-registration. The **basis** is a JSON
   object:
   - one holdout: `{"v": 1, "form": "holdout", "key": <column or "_row">,
     "key_type": "int"|"str", "holdout": [...], "purged": [...]}`;
   - the fold form: `{"v": 1, "form": "outer_folds", "key": ..., "key_type": ...,
     "folds": [[<key>, <fold>], ...], "purged": [], "repeat": 0,
     "repeats": <split_spec.repeats>}`.

   In the basis every key is a string: an integer column (and `_row`) as its base-10 integer,
   a string column as itself. A float, bool, datetime or mixed key column, or a
   null key, is refused (re-key with `_row`). `holdout` and `purged` are sorted
   (integers numerically, strings by code point) and de-duplicated; a repeated
   holdout key is refused. In the fold form the rows are sorted by key and the
   folds relabelled 0, 1, ... by first appearance, so only the partition counts.
   The fingerprint is
   `hashlib.sha256(json.dumps(basis, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()`
   (RFC 8785 for these values). Write its names and counts beside it as
   `split_spec.holdout_fingerprint_basis`: `{v, form, key, key_type, n_holdout,
   n_purged, n_folds, repeat, repeats}` (`n_holdout` counts the fold table's rows
   in the fold form; the last three are null for one holdout), never a key value.
   `fold_assignment_digest` (the inner CV assignment of the training rows) is the
   same function with `form: "cv_folds"`; at M5 only its format is checked.
   `model.holdout_fingerprint_match` recomputes both at `split` (a mismatch
   retries the step) and, at `score`, compares the recomputation with the
   pre-registered fingerprint, requires the scored rows (`scored_keys`) to be the
   holdout (every row once in the fold form) and the training rows (`train_keys`,
   the same one-column format) to miss the holdout and the purge (zero rows in the
   fold form); any of these aborts the run. A purge changed after the lock changes
   the fingerprint.
3. **Write the holdout keys** as a one-column table (`holdout_keys`): the row-key
   column, or `_row` with 0-based row positions when the data has no key. The table keeps the key's own dtype: `_row` and an integer key column are integers
   (int64), never the basis's strings; a string `_row` is `holdout_keys_invalid`. Under the
   `small` row (`nested_outer_folds_only`) there is no separate holdout: write the
   fold form instead, two columns, the key (or `_row`) then an integer `fold`, with
   every row in exactly one outer fold; the checks then run once per fold, that
   fold against all other rows. Under repeated folds, write the first repeat's
   assignment (fold 0..K-1); the other repeats reuse the same splitter with other
   seeds. The floor checks that repeat only, and the holdout fingerprint (step 2,
   the fold form) is taken over this table: record it as the first repeat's.
   Always write `purged_keys` too: the rows you purged before the holdout (the
   embargo window), in the one-column format under `holdout_keys`' key column
   (`_row` only when `holdout_keys` uses `_row`), or a table with zero rows and that
   same column when nothing is purged; a purge under any other column is
   `purged_keys_invalid` (in the fold form it must have zero rows). A purged row at or after the
   holdout's first time is `purged_keys_invalid`: unscorable rows inside the
   holdout period belong to `holdout_keys` (the time block), not to `purged_keys`.
   The platform's leakage checks
   (`checks/no_temporal_leakage.py`) read the staged rows and these keys, never the
   split's own claims, and a `fail` gates the run:
   - `check_no_temporal_leakage(rows, holdout_keys, profile, time_column, embargo,
     purged_keys)`: the rest must end before the holdout starts, embargo included;
     the purged rows leave the rest. The embargo is a fixed-length duration
     (`7D`, `P7D`, `PT12H`); a month or a year is refused;
   - `check_split_disjoint(rows, holdout_keys, profile, cv_choice, key)`: no row
     content (duplicate rows) and no entity on both sides. Unique identifier
     columns (`id`, `*_id`, `*_key`) are left out of the row content whichever way
     the keys are written, so a copy under a new id is still a copy;
   - `check_features_not_after_label(feature_times, label_times)` for every
     time-stamped feature (on the feature step).
   Write the scheme you ran into `split_spec.scheme` (a concrete name:
   `stratified_kfold` or `kfold` for the default row, `repeated_stratified_kfold` or
   `repeated_kfold` for the small row); `schema.scheme_matches_choice` gates on drift
   from the table's choice.
4. **Nest the tuning.** Hyper-parameters are chosen inside the training folds
   (`tuning: nested`); the outer folds report. Reporting the score of the fold that
   picked the hyper-parameters is the commonest optimistic bias (Varma & Simon
   2006; Cawley & Talbot 2010).
5. **Fit preprocessing inside the pipeline.** Scalers, encoders, imputers, target
   encoders and resamplers are fitted on each training fold only (scikit-learn
   `Pipeline`); target encoding uses an inner split. Oversampling before the split
   is leakage.
6. **Emit `split_spec.v1`** (`templates/split_spec.v1.schema.json`): the scheme, the
   fold assignment digest, the holdout fingerprint and its basis (step 2), the
   embargo and the checks' results. Every later model step cites it. The template
   is not readable from a cell, so these are its fields; every one marked
   required must be present, and `schema.json` retries the step otherwise:
   - required: `schema_version` (the integer `1`); `method_choice` (the `cv_choice`
     input record, copied whole); `scheme` (step 3); `n_splits` and `repeats`
     (integers, at least 1); `tuning` (`nested`, `nested_forward_chaining` or
     `inner_validation_split`); `holdout` (a short string naming it, such as
     `stratified_20pct`, or `outer_folds` under the small row);
     `holdout_fingerprint` and `holdout_fingerprint_basis` (step 2, the basis with
     exactly its nine keys); `fold_assignment_digest` (64 lowercase hex); `seed`
     (the integer seed the splitters used); `checks` (a list, `[]` when you ran
     none, of `{"check_id": "leak.<name>", "status": "pass"|"warn"|"fail"|"error"}`
     for leakage checks you ran yourself; the platform runs its own after);
   - optional: `embargo` (a duration string, a number or `null`), `time_column`,
     `group_column`, `stratify_column` (a column name or `null`).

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
