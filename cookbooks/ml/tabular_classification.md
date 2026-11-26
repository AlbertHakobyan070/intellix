---
id: ml.tabular_classification
version: 1.4.0
title: Tabular classification — split, baselines, tuned gradient boosting, calibration, explanation, model card
area: ml
status: draft
tier_min: T2
desk: analyst.ml
match:
  intents: [classify, predict_class, churn, default_risk, propensity]
  keywords: [classification, classifier, predict whether, churn, fraud, propensity, probability of, binary target]
  data_kinds: [tabular]
  question_kinds: [empirical]
params:
  target: {type: column_ref, required: true}
  positive_class: {type: string, default: null, description: "the class whose probability is reported; default = the rarest"}
  time_column: {type: column_ref, default: null, description: "observation time; forces forward-chaining validation"}
  group_column: {type: column_ref, default: null, description: "entity key with repeated rows (customer, device)"}
  label_time_column: {type: column_ref, default: null, description: "when the label became known; enables the feature look-ahead check"}
  metric: {type: enum, values: [pr_auc, roc_auc, log_loss, brier, f1, balanced_accuracy], default: pr_auc}
  calibrate: {type: bool, default: true}
  explain: {type: bool, default: true}
  tune: {type: bool, default: true}
  tune_budget_minutes: {type: int, default: 8, min: 1, max: 9}
  forecast_horizon: {type: duration, default: null, description: "label look-ahead; the embargo when time_column is set"}
  fairness_columns: {type: column_list, default: [], description: "protected attributes to slice the evaluation by"}
requires:
  - {name: dataset, kind: dataset.tabular, contract: tabular.v1}
produces:
  - {name: split_spec, kind: spec.json, schema: split_spec.v1}
  - {name: model, kind: model.sklearn, deliverable: true}
  - {name: metrics, kind: result.json, schema: classification_metrics.v1}
  - {name: model_card, kind: report.md, deliverable: true}
preregistration:
  confirmatory_when: "true"
  primary_metric: $params.metric
  cv_scheme: $steps.split.split_spec.scheme
  holdout_fingerprint: $steps.split.split_spec.holdout_fingerprint
  baselines: [dummy_most_frequent, dummy_stratified, logistic_regression_l2, gradient_boosting_default]
  threshold_policy: chosen_on_validation_folds_never_on_holdout
  outcome_blind_profile: false
skills: [ml.validation_design, ml.model_family, fe.engineering, ml.evaluation, ml.explainability]
steps:
  - id: profile
    kind: tool
    tool: profiler.profile
    args: {dataset: $inputs.dataset, target: $params.target, time_column: $params.time_column, group_column: $params.group_column}
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]
    acceptance:
      - {check: dq.rows_min, args: {min: 200}, on_fail: abort}
      - {check: dq.target_present, args: {target: $params.target, min_class_count: 20}, on_fail: abort}
      - {check: dq.target_categorical, args: {allowed: [binary, multiclass]}, on_fail: abort}
      - {check: leak.target_in_features, args: {target: $params.target}, on_fail: gate}
      - {check: leak.suspicious_correlation, args: {target: $params.target}, on_fail: gate}
    budget: {wall_s: 120, sandbox_cpu_s: 90}
    eta_prior: {p50_s: 45, p90_s: 120}
  - id: cv_select
    kind: tool
    tool: tables.evaluate
    depends_on: [profile]
    args:
      table: skills/ml.validation_design/tables/cv_scheme.csv
      inputs:
        profile: {time_index: $profile.time_index.present, groups_present: $profile.groups.present, class_min_share: $profile.target.class_min_share, n_rows: $profile.n_rows}
        task: {target_type: $profile.target.type}
    outputs: [{name: cv_choice, kind: method_choice.json, schema: method_choice.v1}]
  - id: split
    kind: agent_task
    agent: analyst
    desk: ml
    skills: [ml.validation_design]
    depends_on: [cv_select]
    inputs: [{name: dataset}, {name: profile, from: profile.profile}, {name: cv_choice, from: cv_select.cv_choice}]
    outputs: [{name: split_spec, kind: spec.json, schema: split_spec.v1}, {name: holdout_keys, kind: table.parquet}, {name: purged_keys, kind: table.parquet}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: schema.json, args: {output: split_spec, schema: split_spec.v1}, on_fail: retry}
      - {check: model.holdout_fingerprint_match, on_fail: retry}
      - {check: leak.temporal_split, args: {time_column: $params.time_column, embargo: $params.forecast_horizon}, on_fail: gate}
      - {check: leak.split_disjoint, args: {key: $params.group_column}, on_fail: gate}
      - {check: schema.scheme_matches_choice, args: {output: split_spec, choice: $steps.cv_select.cv_choice}, on_fail: gate}
      - {check: critic, rubric: skills/ml.validation_design/rubrics/validation.v1.md, min_score: 0.7, blocking: false}
    budget: {usd: 0.25, tokens: 100000, wall_s: 180, tool_calls: 15, sandbox_cpu_s: 120}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 90, p90_s: 240}
  - id: family_select
    kind: tool
    tool: tables.evaluate
    depends_on: [profile]
    args:
      table: skills/ml.model_family/tables/model_family.csv
      inputs:
        task: {target_type: $profile.target.type}
        profile: {n_rows: $profile.n_rows, n_features: $profile.n_features, high_cardinality_categoricals: $profile.categoricals.high_cardinality, class_min_share: $profile.target.class_min_share, text_columns: $profile.text.count}
    outputs: [{name: family_choice, kind: method_choice.json, schema: method_choice.v1}]
  - id: features
    kind: agent_task
    agent: analyst
    desk: ml
    skills: [fe.engineering]
    depends_on: [split]
    inputs: [{name: dataset}, {name: split_spec, from: split.split_spec}, {name: profile, from: profile.profile}, {name: holdout_keys, from: split.holdout_keys}, {name: purged_keys, from: split.purged_keys}]
    outputs: [{name: feature_pipeline, kind: model.sklearn_pipeline}, {name: feature_report, kind: result.json}]
    tools: [sandbox.exec, artifact.write, knowledge.ask]
    side_effect_max: L1
    acceptance:
      - {check: leak.preprocessing_in_pipeline, on_fail: gate}
      - {check: leak.feature_after_label, args: {label_time_column: $params.label_time_column}, on_fail: gate}
    budget: {usd: 0.30, tokens: 120000, wall_s: 290, tool_calls: 20, sandbox_cpu_s: 210}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 150, p90_s: 400}
  - id: baselines
    kind: agent_task
    agent: analyst
    desk: ml
    skills: [ml.model_family, ml.evaluation]
    depends_on: [features, family_select]
    inputs: [{name: dataset}, {name: split_spec, from: split.split_spec}, {name: feature_pipeline, from: features.feature_pipeline}, {name: family_choice, from: family_select.family_choice}, {name: holdout_keys, from: split.holdout_keys}, {name: purged_keys, from: split.purged_keys}]
    outputs: [{name: baseline_metrics, kind: result.json, schema: cv_metrics.v1}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: model.baselines_present, args: {required: [dummy_most_frequent, dummy_stratified, logistic_regression_l2, gradient_boosting_default]}, on_fail: retry}
      - {check: model.cv_fold_std_reported, on_fail: retry}
      - {check: model.implausible_score, on_fail: gate}
      - {check: repro.seeded, on_fail: warn}
    budget: {usd: 0.40, tokens: 120000, wall_s: 490, tool_calls: 20, sandbox_cpu_s: 600}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 240, p90_s: 700}
  - id: tune
    kind: agent_task
    when: "params.tune == true"
    agent: analyst
    desk: ml
    skills: [ml.model_family, ml.evaluation]
    depends_on: [baselines]
    inputs: [{name: dataset}, {name: split_spec, from: split.split_spec}, {name: feature_pipeline, from: features.feature_pipeline}, {name: baseline_metrics, from: baselines.baseline_metrics}, {name: holdout_keys, from: split.holdout_keys}, {name: purged_keys, from: split.purged_keys}]
    outputs: [{name: tuned_model, kind: model.sklearn}, {name: tuning_metrics, kind: result.json, schema: cv_metrics.v1}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: model.tuning_nested, on_fail: retry}
      - {check: model.beats_baseline_with_margin, args: {baseline: gradient_boosting_default, margin: corrected_se}, on_fail: warn}
    budget: {usd: 0.50, tokens: 120000, wall_s: $params.tune_budget_minutes * 60 + 300, tool_calls: 15, sandbox_cpu_s: $params.tune_budget_minutes * 120}
    retry: {max_attempts: 1, on: [transient], fresh_context: true}
    on_exhausted: degrade:use_best_baseline
    eta_prior: {p50_s: 600, p90_s: 1500}
  - id: finalize
    kind: agent_task
    agent: analyst
    desk: ml
    skills: [ml.evaluation]
    depends_on: [baselines, tune]
    inputs: [{name: dataset}, {name: split_spec, from: split.split_spec}, {name: holdout_keys, from: split.holdout_keys}, {name: purged_keys, from: split.purged_keys}, {name: tuned_model, from: tune.tuned_model, optional: true}, {name: baseline_metrics, from: baselines.baseline_metrics}]
    outputs: [{name: model, kind: model.sklearn}, {name: final_choice, kind: result.json, schema: final_choice.v1}, {name: train_keys, kind: table.parquet}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: model.calibration_reported, when: "params.calibrate == true", on_fail: retry}
      - {check: model.threshold_from_validation, on_fail: retry}
      - {check: model.train_test_gap, args: {max_relative_gap: 0.15}, on_fail: warn}
      - {check: critic, rubric: skills/ml.validation_design/rubrics/validation.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.20, tokens: 80000, wall_s: 170, tool_calls: 10, sandbox_cpu_s: 120}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 90, p90_s: 240}
  - id: score
    kind: agent_task
    agent: analyst
    desk: ml
    skills: [ml.evaluation]
    depends_on: [finalize]
    inputs: [{name: dataset}, {name: split_spec, from: split.split_spec}, {name: holdout_keys, from: split.holdout_keys}, {name: purged_keys, from: split.purged_keys}, {name: model, from: finalize.model}, {name: final_choice, from: finalize.final_choice}, {name: train_keys, from: finalize.train_keys}]
    outputs: [{name: metrics, kind: result.json, schema: classification_metrics.v1}, {name: scored_keys, kind: table.parquet}, {name: evaluation_figures, kind: figure.png}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: model.holdout_fingerprint_match, args: {expected: $prereg.holdout_fingerprint}, on_fail: abort}
      - {check: model.holdout_scored_once, on_fail: abort}
      - {check: model.slice_metrics, args: {columns: $params.fairness_columns}, on_fail: warn}
      - {check: critic, rubric: skills/ml.validation_design/rubrics/validation.v1.md, min_score: 0.7, blocking: false}
    budget: {usd: 0.15, tokens: 60000, wall_s: 180, tool_calls: 8, sandbox_cpu_s: 60}
    retry: {max_attempts: 1, on: [transient], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 60, p90_s: 180}
  - id: explain
    kind: agent_task
    when: "params.explain == true"
    agent: analyst
    desk: ml
    skills: [ml.explainability]
    depends_on: [finalize]
    inputs: [{name: dataset}, {name: split_spec, from: split.split_spec}, {name: holdout_keys, from: split.holdout_keys}, {name: purged_keys, from: split.purged_keys}, {name: final_choice, from: finalize.final_choice}, {name: model, from: finalize.model}]
    outputs: [{name: explanations, kind: result.json}, {name: explanation_figures, kind: figure.png}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: model.explanation_on_validation_data, on_fail: retry}
      - {check: model.correlated_features_caveat, on_fail: warn}
    budget: {usd: 0.25, tokens: 80000, wall_s: 250, tool_calls: 10, sandbox_cpu_s: 240}
    retry: {max_attempts: 1, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: skip
    eta_prior: {p50_s: 120, p90_s: 360}
  - id: model_card
    kind: agent_task
    agent: reporter
    depends_on: [score, explain]
    inputs: [{name: metrics, from: score.metrics}, {name: final_choice, from: finalize.final_choice}, {name: split_spec, from: split.split_spec}, {name: baseline_metrics, from: baselines.baseline_metrics}, {name: explanations, from: explain.explanations, optional: true}, {name: cv_choice, from: cv_select.cv_choice}, {name: family_choice, from: family_select.family_choice}]
    outputs: [{name: model_card, kind: report.md}]
    tools: [artifact.read, evidence.lookup, report.render]
    side_effect_max: L1
    acceptance:
      - {check: report.numbers_traced, on_fail: retry}
      - {check: report.citations_resolve, on_fail: retry}
      - {check: report.limitations_present, on_fail: retry}
      - {check: report.prereg_adherence, on_fail: gate}
    budget: {usd: 0.20, tokens: 60000, wall_s: 180, tool_calls: 6}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 90, p90_s: 240}
budgets:
  T2: {usd: 3.00, wall_s: 3600}
  T3: {usd: 6.00, wall_s: 10800}
eta_priors:
  profile: {p50_s: 45, p90_s: 120}
  split: {p50_s: 90, p90_s: 240}
  features: {p50_s: 150, p90_s: 400}
  baselines: {p50_s: 240, p90_s: 700}
  tune: {p50_s: 600, p90_s: 1500}
  finalize: {p50_s: 90, p90_s: 240}
  score: {p50_s: 60, p90_s: 180}
  explain: {p50_s: 120, p90_s: 360}
  model_card: {p50_s: 90, p90_s: 240}
knowledge:
  noetrix_queries: ["cross-validation scheme time series split group k-fold", "target encoding leakage nested", "precision recall AUC imbalanced classification", "probability calibration isotonic Platt", "SHAP values correlated features caveat"]
  argus: never
goldens: [goldens/tabular_known_signal.yaml]
changelog:
  - {version: 1.3.0, date: 2026-11-01, note: "table-driven CV and model-family choice, holdout fingerprint in the pre-registration, leakage checks as hard gates, critic rubric"}
  - {version: 1.3.1, date: 2026-11-12, note: "grant lines follow the M5 agent profiles (M5a W0c: tool names renamed or removed)"}
  - {version: 1.3.2, date: 2026-11-23, note: "validation floor (M5b section 7): split's leak.temporal_split and leak.split_disjoint gate and read the staged rows and holdout_keys, schema.scheme_matches_choice gates scheme drift, leak.feature_after_label stays on features only, leak.preprocessing_in_pipeline gates; split always writes purged_keys (zero rows when nothing is purged), and under the small row holdout_keys takes the fold form (key, fold), checked fold by fold"}
  - {version: 1.3.3, date: 2026-11-24, note: "budgets compile at T2: split, features, evaluate and explain author the sandbox_cpu_s their sandbox.exec grant needs (C008), and the step walls and CPU are resized to the T2 caps (V011: every wall at or above its eta prior, tune's CPU pays 2 CPUs of the small profile, tune_budget_minutes max 9 so the longest path fits 0.85 x 3600); back to draft: it never compiled and still does not (V009, V010: the ML-b skill packs, checks and schemas are absent), it has no goldens and its budgets are unmeasured - stable again after ML-b, the goldens and one measured live run (L-154)"}
  - {version: 1.4.0, date: 2026-11-26, note: "ML-b (M5b Revision 17 with 17.11): compiles at T2, and every front-matter number binds (T2 wall_s 3600; the profile step's sandbox_cpu_s 90); the profile step refuses a continuous target (dq.target_categorical, allowed binary and multiclass, abort), so a regression table never reaches family_select; split checks the holdout fingerprint recipe before the lock and hands schema.scheme_matches_choice the table record by reference (a bare name made it error on every run); evaluate becomes finalize (calibrator, threshold and gap on validation folds, retry-able) and score (the holdout once, ask_owner on any failure); features, baselines, tune, finalize and explain receive holdout_keys and purged_keys; explain refits the frozen pipeline per outer fold (finalize's model has seen every CV row); the fold form (cv_scheme's small row) is spelled out for fitting, finalize and score; model.implausible_score reads ROC AUC against the pack's constant (no args), model.beats_baseline_with_margin uses the corrected SE of paired fold differences, leak.suspicious_correlation's threshold lives in the pack; the card resolves its citations; scikit-learn 1.9.1 only (no LightGBM, CatBoost, Optuna or SHAP); one golden, the known-signal table (the four trap goldens listed before were never written: traps 5-9 and 21 are bench rows); still draft until one measured live T2 run (17.9)"}
---

# Tabular classification

## Purpose

Produce a classifier whose reported performance will hold on new data, and a
model card that says what it does, how well, for whom, and where it fails. The
cookbook's spine is **validation first**: the split and its fingerprint are
decided and locked before any model sees the outcome, and every later number is
measured against that lock.

## When to use, when not

A table with one row per unit and a categorical target. Use
`ml.imbalanced_classification` when the rare class is below 2 % (it adds
cost-sensitive thresholds and precision-at-k reporting), `ml.tabular_regression`
for a numeric target, `ts.forecast_ml` when the question is "what happens next
period" rather than "which class is this row".

## Procedure

Every estimator named here is scikit-learn 1.9.1's, the version the ds-py image
pins; the cookbook names no library the image lacks.

### `profile`

Schema, missingness, cardinalities, the target's class shares, time and entity
structure, and two leakage scans: a feature that equals or trivially encodes the
target, and a feature whose single-feature AUC or |Spearman ρ| with the target
reaches 0.98 (fe.leakage's constant, so no cookbook can weaken it; Kaufman et al.
2012). Either scan **gates**: the owner confirms whether the feature is
legitimate (an upstream decision that will exist at prediction time) or a leak
(post-outcome bookkeeping such as `churn_reason`).

### `cv_select` and `split`

`skills/ml.validation_design/tables/cv_scheme.csv` picks the scheme: forward
chaining with an embargo when there is a time index, grouped folds when entities
repeat, stratified folds when a class is rare, repeated folds when the table is
small, a single stratified holdout when it is huge. The analyst cuts the holdout
first, fingerprints its keys into the pre-registration, writes them as
`holdout_keys`, and assigns the folds. Under the `small` row there is no separate
holdout: `holdout_keys` takes the fold form instead, the key column (or `_row`)
and an integer `fold` column that puts every row in exactly one outer fold, and
the checks run once per fold. Under repeated folds, write the first repeat's
assignment (fold 0..K-1); the other repeats reuse the same splitter with other
seeds. The analyst always writes `purged_keys` as well:
the rows dropped before the holdout because their label window reaches into it,
in the one-column format under the same column as `holdout_keys`, and a table
with zero rows under that column when nothing is purged. The fingerprint is
ml.validation_design's recipe over `holdout_keys` and `purged_keys` (bare
64-hex, with its names-and-counts basis in `split_spec`), and
`model.holdout_fingerprint_match` recomputes both and retries the step on a
mismatch, so a wrong recipe is caught before the lock rather than aborting
`score`. The platform then runs `leak.temporal_split` and `leak.split_disjoint`
over the staged rows and those keys, and `schema.scheme_matches_choice` against
the table's choice. A failing leak or scheme check gates the run rather than
warning: there is no useful model on a leaky split. Those checks are paid from
split's own `sandbox_cpu_s`: leave at least 60 CPU-seconds of it unspent for
them.

### `family_select`

`skills/ml.model_family/tables/model_family.csv` turns the profile into two
candidate families and an encoding. For most tables they are
`HistGradientBoostingClassifier` (native missing values and native categorical
support) and L2 `LogisticRegression`, the interpretable check. A table under
1000 rows gets L2 logistic regression and a random forest; high-cardinality
categoricals go through a cross-fitted `TargetEncoder`; text columns get TF-IDF
with logistic regression. Deep learning is out of this cookbook's scope; a very
large table still uses HGB (Grinsztajn, Oyallon & Varoquaux 2022: tree ensembles
still win on typical tabular data). No resampling and no class weights while
`calibrate` is true: they distort the probabilities, and the threshold is chosen
on validation folds instead (van den Goorbergh et al. 2022).

### `features`

All preprocessing lives inside a scikit-learn `Pipeline` fitted per fold, and
the pipeline starts from the raw columns: imputation with missing indicators,
scaling for linear models, one-hot for low cardinality, `TargetEncoder` for high
cardinality, date decompositions, domain aggregates computed only from data
available before the row's observation time. `TargetEncoder` keeps the point of
ordered target statistics (a row's own label never encodes it) only because its
`fit_transform` cross-fits, so it must sit inside the `Pipeline`:
`fit(X).transform(X)` on training data is a leak (Micci-Barreca 2001;
Prokhorenkova et al. 2018). The step receives `holdout_keys` and `purged_keys`,
and every fit uses the CV rows only (all rows minus both sets). In the fold
form the CV rows are all rows and the outer folds are `holdout_keys`' `fold`
column; every fit and every inner search stays inside an outer training set.
The `feature_report` lists each stateful step and, for each scaler, the
`fold_stats` read from the fitted fold objects (for example
`cross_validate(..., return_estimator=True)`); `leak.preprocessing_in_pipeline`
recomputes them from the staged rows and fails a scaler, encoder or resampler
fitted outside the pipeline or on rows outside the training folds.

### `baselines`

Four baselines on the same folds of the CV rows (never the holdout or the
purge): `DummyClassifier` (most frequent and stratified), L2 logistic
regression, and `HistGradientBoostingClassifier` at defaults
(`gradient_boosting_default`). Report each fold's train and validation scores
for the primary metric, the secondary ones and `roc_auc`, and the fold mean ±
SD. `model.implausible_score` reads the cross-validated ROC AUC whatever the
primary metric is, and gates when any model's mean reaches 0.95 (Gini 0.90;
ml.evaluation's constant): a near-perfect score is treated as a leakage symptom
first (Kapoor & Narayanan 2023). In the fold form the folds are inner folds inside
each outer training set, as `features` says.

### `tune` (optional)

A nested `RandomizedSearchCV` **inside** the training folds of the CV rows
(Varma & Simon 2006). Random search beats grid search at the few dozen trials
this budget allows (Bergstra & Bengio 2012), and at twice the budget it is
competitive with Bayesian optimisation (Li et al. 2018). Fix `n_iter` from a
timed pilot fit **before** the search, so that its fits fit
`tune_budget_minutes * 60` seconds on the small profile (a larger profile
divides the cell time by its CPU count), and never raise it after seeing scores.
HGB's `early_stopping` on its internal `validation_fraction` is the inner split.
In the fold form the whole search runs inside each outer training set.
The tuned model must beat the default boosting baseline by more than one
corrected standard error of the paired fold differences (Nadeau & Bengio 2003)
to be preferred; otherwise the simpler model is kept (the check warns, the
analyst records the choice).

### `finalize`

Every choice that may be retried is fixed here, before anything reads a holdout
label. The chosen pipeline (the tuned model, or the best baseline when `tune` is
off or degraded) is refitted on the training rows, all rows minus `holdout_keys`
and `purged_keys`, and those rows are written as `train_keys`. When
`calibrate`, an isotonic or Platt calibrator is cross-fitted on validation folds
(Niculescu-Mizil & Caruana 2005): `CalibratedClassifierCV(estimator, cv=k)`, or
a calibrator fitted on out-of-fold predictions (`FrozenEstimator` takes the
place of the removed `cv="prefit"`). The operating threshold is chosen on
out-of-fold predictions for the stated cost ratio, and the train/validation gap
is computed. All of it goes into `final_choice` (final_choice.v1), which has no
holdout field. In the fold form `final_choice` fixes the procedure (family and
hyper-parameter search, calibration method, threshold rule and cost ratio), not
values read from outer-fold labels; `train_keys` has zero rows; `model` is that
procedure refitted on all rows, the deliverable, and it is never scored.

### `score`

The holdout is scored **once**, by the frozen `model` and `final_choice`, after
everything else is decided. `model.holdout_fingerprint_match` recomputes the
fingerprint from `holdout_keys` and `purged_keys` and aborts when it differs from
the pre-registered one, when the keys written as `scored_keys` are not the
holdout, or when `train_keys` meets the holdout or the purge. Report the primary
metric with a bootstrap CI, ROC and PR curves, a calibration curve with the
holdout Brier score, and slices by `fairness_columns` with their sizes. In the
fold form, apply the frozen procedure on each outer training set (calibrator and
threshold fitted inside it), predict its outer fold once, and write every row
once to `scored_keys`; report the outer-fold mean and its spread, not a
single-holdout CI. The step is never retried on its acceptance: any failure,
even a kernel crash, asks the owner, who decides whether a second look at the holdout happens (Hastie,
Tibshirani & Friedman 2009 §7.2; Dwork et al. 2015).

### `explain`

Refit the frozen pipeline (`final_choice`'s model and settings) on each outer
training fold of the CV rows (all rows minus `holdout_keys` and `purged_keys`,
every row in the fold form; `cross_validate(..., return_estimator=True,
return_indices=True)`), and compute permutation importance and partial
dependence with ICE curves (`kind="both"`; Goldstein et al. 2015) on each
fold's validation rows, averaged. `finalize`'s `model` has seen every CV row, so
it is never explained on them. Permutation importance splits importance
between correlated features and probes points that do not occur (Strobl et al. 2008; Hooker, Mentch & Zhou
2021), so cluster the features by |Spearman ρ| > 0.7 (`CAVEAT_RHO`) and permute
or report one per cluster (the scikit-learn multicollinear-features example).
`model.correlated_features_caveat` names every such pair the caveats leave out.
The step reads `final_choice` from `finalize` and runs alongside `score`.

### `model_card`

The reporter writes the card (Mitchell et al. 2019): intended use, data and
split (with the fingerprint), metrics with intervals and baselines (from
`score`), calibration and the threshold (from `final_choice`), slices,
limitations, the `MethodChoice` records for the split and the family, and the
retraining trigger. Every source it cites must resolve.

## Interpretation language

"PR-AUC 0.41 (95 % CI 0.37–0.45) on the untouched holdout, against 0.12 for the
stratified dummy and 0.38 for logistic regression. Across the CV folds the
paired gain over logistic regression is 0.03 with a corrected standard error of
0.012 (Nadeau & Bengio 2003), so the gain is likely real but small; the holdout
alone cannot separate the two (logistic regression's 0.38 is inside the
interval)." Say what the threshold trades: "at the chosen threshold, 1 in 3 flagged customers churns and we catch 55 % of churners."

## Pitfalls

Random splits on time data; entities in both splits; scaling or oversampling
before the split; a target encoder fitted outside its cross-fitting; tuning on
the reported folds; the holdout used twice; accuracy on a 3 % positive class;
importance on training data; a 0.99 AUC accepted without a leakage audit; a
model card that omits the slices where the model is worst.

## References

Kohavi 1995 · Varma & Simon 2006 · Cawley & Talbot 2010 · Roberts et al. 2017 ·
Bergmeir & Benítez 2012 · Kaufman et al. 2012 · Kapoor & Narayanan 2023 ·
Grinsztajn, Oyallon & Varoquaux 2022 · Niculescu-Mizil & Caruana 2005 · Saito &
Rehmsmeier 2015 · Micci-Barreca 2001 · Prokhorenkova et al. 2018 · Bergstra &
Bengio 2012 · Li, Jamieson, DeSalvo, Rostamizadeh & Talwalkar 2018 · Nadeau &
Bengio 2003 · Strobl et al. 2008 · Hooker, Mentch & Zhou 2021 · Goldstein et al.
2015 · Dwork et al. 2015 · van den Goorbergh et al. 2022 · Mitchell et al. 2019 ·
Hastie, Tibshirani & Friedman 2009 (§7.2, §7.10).
