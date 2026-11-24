---
id: ml.tabular_classification
version: 1.3.3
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
      - {check: leak.target_in_features, args: {target: $params.target}, on_fail: gate}
      - {check: leak.suspicious_correlation, args: {target: $params.target, threshold: 0.98}, on_fail: gate}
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
      - {check: leak.temporal_split, args: {time_column: $params.time_column, embargo: $params.forecast_horizon}, on_fail: gate}
      - {check: leak.split_disjoint, args: {key: $params.group_column}, on_fail: gate}
      - {check: schema.scheme_matches_choice, args: {output: split_spec, choice: cv_choice}, on_fail: gate}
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
    inputs: [{name: dataset}, {name: split_spec, from: split.split_spec}, {name: profile, from: profile.profile}]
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
    inputs: [{name: dataset}, {name: split_spec, from: split.split_spec}, {name: feature_pipeline, from: features.feature_pipeline}, {name: family_choice, from: family_select.family_choice}]
    outputs: [{name: baseline_metrics, kind: result.json, schema: cv_metrics.v1}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: model.baselines_present, args: {required: [dummy_most_frequent, dummy_stratified, logistic_regression_l2, gradient_boosting_default]}, on_fail: retry}
      - {check: model.cv_fold_std_reported, on_fail: retry}
      - {check: model.implausible_score, args: {metric: $params.metric, max_vs_dummy_gain: 0.6}, on_fail: gate}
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
    inputs: [{name: dataset}, {name: split_spec, from: split.split_spec}, {name: feature_pipeline, from: features.feature_pipeline}, {name: baseline_metrics, from: baselines.baseline_metrics}]
    outputs: [{name: tuned_model, kind: model.sklearn}, {name: tuning_metrics, kind: result.json, schema: cv_metrics.v1}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: model.tuning_nested, on_fail: retry}
      - {check: model.beats_baseline_with_margin, args: {baseline: gradient_boosting_default, margin: fold_std}, on_fail: warn}
    budget: {usd: 0.50, tokens: 120000, wall_s: $params.tune_budget_minutes * 60 + 300, tool_calls: 15, sandbox_cpu_s: $params.tune_budget_minutes * 120}
    retry: {max_attempts: 1, on: [transient], fresh_context: true}
    on_exhausted: degrade:use_best_baseline
    eta_prior: {p50_s: 600, p90_s: 1500}
  - id: evaluate
    kind: agent_task
    agent: analyst
    desk: ml
    skills: [ml.evaluation]
    depends_on: [baselines, tune]
    inputs: [{name: dataset}, {name: split_spec, from: split.split_spec}, {name: holdout_keys, from: split.holdout_keys}, {name: tuned_model, from: tune.tuned_model, optional: true}, {name: baseline_metrics, from: baselines.baseline_metrics}]
    outputs: [{name: model, kind: model.sklearn}, {name: metrics, kind: result.json, schema: classification_metrics.v1}, {name: evaluation_figures, kind: figure.png}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: model.holdout_fingerprint_match, args: {expected: $prereg.holdout_fingerprint}, on_fail: abort}
      - {check: model.holdout_scored_once, on_fail: abort}
      - {check: model.calibration_reported, when: "params.calibrate == true", on_fail: retry}
      - {check: model.threshold_from_validation, on_fail: retry}
      - {check: model.train_test_gap, args: {max_relative_gap: 0.15}, on_fail: warn}
      - {check: model.slice_metrics, args: {columns: $params.fairness_columns}, on_fail: warn}
      - {check: critic, rubric: skills/ml.validation_design/rubrics/validation.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.30, tokens: 100000, wall_s: 290, tool_calls: 15, sandbox_cpu_s: 180}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 150, p90_s: 400}
  - id: explain
    kind: agent_task
    when: "params.explain == true"
    agent: analyst
    desk: ml
    skills: [ml.explainability]
    depends_on: [evaluate]
    inputs: [{name: model, from: evaluate.model}, {name: dataset}, {name: split_spec, from: split.split_spec}]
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
    depends_on: [evaluate, explain]
    inputs: [{name: metrics, from: evaluate.metrics}, {name: split_spec, from: split.split_spec}, {name: baseline_metrics, from: baselines.baseline_metrics}, {name: explanations, from: explain.explanations, optional: true}, {name: cv_choice, from: cv_select.cv_choice}, {name: family_choice, from: family_select.family_choice}]
    outputs: [{name: model_card, kind: report.md}]
    tools: [artifact.read, evidence.lookup, report.render]
    side_effect_max: L1
    acceptance:
      - {check: report.numbers_traced, on_fail: retry}
      - {check: report.limitations_present, on_fail: retry}
      - {check: report.prereg_adherence, on_fail: gate}
    budget: {usd: 0.20, tokens: 60000, wall_s: 180, tool_calls: 6}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 90, p90_s: 240}
budgets:
  T2: {usd: 3.00, wall_s: 5400}
  T3: {usd: 6.00, wall_s: 10800}
eta_priors:
  profile: {p50_s: 45, p90_s: 120}
  split: {p50_s: 90, p90_s: 240}
  features: {p50_s: 150, p90_s: 400}
  baselines: {p50_s: 240, p90_s: 700}
  tune: {p50_s: 600, p90_s: 1500}
  evaluate: {p50_s: 150, p90_s: 400}
  explain: {p50_s: 120, p90_s: 360}
  model_card: {p50_s: 90, p90_s: 240}
knowledge:
  noetrix_queries: ["cross-validation scheme time series split group k-fold", "target encoding leakage nested", "precision recall AUC imbalanced classification", "probability calibration isotonic Platt", "SHAP values correlated features caveat"]
  argus: never
goldens: [goldens/tabular_known_signal.yaml, goldens/tabular_leaky_feature_trap.yaml, goldens/tabular_temporal_trap.yaml, goldens/tabular_duplicates_across_splits_trap.yaml, goldens/tabular_imbalanced.yaml]
changelog:
  - {version: 1.3.0, date: 2026-11-01, note: "table-driven CV and model-family choice, holdout fingerprint in the pre-registration, leakage checks as hard gates, critic rubric"}
  - {version: 1.3.1, date: 2026-11-12, note: "grant lines follow the M5 agent profiles (M5a W0c: tool names renamed or removed)"}
  - {version: 1.3.2, date: 2026-11-23, note: "validation floor (M5b section 7): split's leak.temporal_split and leak.split_disjoint gate and read the staged rows and holdout_keys, schema.scheme_matches_choice gates scheme drift, leak.feature_after_label stays on features only, leak.preprocessing_in_pipeline gates; split always writes purged_keys (zero rows when nothing is purged), and under the small row holdout_keys takes the fold form (key, fold), checked fold by fold"}
  - {version: 1.3.3, date: 2026-11-24, note: "budgets compile at T2: split, features, evaluate and explain author the sandbox_cpu_s their sandbox.exec grant needs (C008), and the step walls and CPU are resized to the T2 caps (V011: every wall at or above its eta prior, tune's CPU pays 2 CPUs of the small profile, tune_budget_minutes max 9 so the longest path fits 0.85 x 3600); back to draft: it never compiled and still does not (V009, V010: the ML-b skill packs, checks and schemas are absent), it has no goldens and its budgets are unmeasured - stable again after ML-b, the goldens and one measured live run (L-154)"}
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

### `profile`

Schema, missingness, cardinalities, the target's class shares, time and entity
structure, and two leakage scans: a feature that equals or trivially encodes the
target, and a feature whose single-feature AUC or |correlation| with the target
exceeds 0.98 (Kaufman et al. 2012). Either scan **gates**: the owner confirms
whether the feature is legitimate (an upstream decision that will exist at
prediction time) or a leak (post-outcome bookkeeping such as `churn_reason`).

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
with zero rows under that column when nothing is purged. The platform then runs
`leak.temporal_split` and `leak.split_disjoint` over the staged rows and those
keys, and `schema.scheme_matches_choice` against the table's choice. A failing
check gates the run rather than warning: there is no useful model on a leaky
split. Those checks are paid from split's own `sandbox_cpu_s`: leave at least
60 CPU-seconds of it unspent for them.

### `family_select`

`skills/ml.model_family/tables/model_family.csv` turns the profile into the
candidate families: for most tables, regularised logistic regression and
gradient boosting (LightGBM; CatBoost when high-cardinality categoricals
dominate); deep learning only when the table is large and the gate cookbook
`dl.when_deep_learning` says so (Grinsztajn, Oyallon & Varoquaux 2022: tree
ensembles still win on typical tabular data).

### `features`

All preprocessing lives inside a scikit-learn `Pipeline` fitted per fold:
imputation with missing indicators, scaling for linear models, one-hot for low
cardinality, target encoding with an inner split for high cardinality, date
decompositions, domain aggregates computed only from data available before the
row's observation time. `leak.preprocessing_in_pipeline` fails any scaler,
encoder or resampler fitted outside the pipeline.

### `baselines`

Four baselines on the same folds: `DummyClassifier` (most frequent and
stratified), L2 logistic regression, and the boosting family at defaults. Report
fold mean ± SD for the primary metric and for the secondary ones. The
`model.implausible_score` check gates when the gain over the dummy baseline is
implausibly large for the domain (default: more than 0.6 of the metric's range):
a near-perfect score is treated as a leakage symptom first (Kapoor & Narayanan
2023).

### `tune` (optional)

Optuna with a wall-clock budget, searching **inside** the training folds (nested;
Varma & Simon 2006). Early stopping on an inner validation split. The tuned
model must beat the default boosting baseline by more than one fold SD to be
preferred; otherwise the simpler model is kept (the check warns, the analyst
records the choice). Run the study on the small profile with Optuna
`timeout = tune_budget_minutes * 60`; a larger profile divides the cell time by
its CPU count.

### `evaluate`

The holdout is scored **once**, by the frozen pipeline, after everything else is
decided. `model.holdout_fingerprint_match` compares the keys that were scored
with the pre-registered fingerprint and aborts on a mismatch. Report: the
primary metric with a bootstrap CI, ROC and PR curves, a calibration curve with
the Brier score and, when `calibrate`, an isotonic or Platt calibrator fitted on
validation folds (Niculescu-Mizil & Caruana 2005); the operating threshold
chosen on validation folds for the stated cost ratio, never on the holdout;
slices by `fairness_columns` with their sizes; the train/validation gap.

### `explain`

Permutation importance on validation data, SHAP summary and dependence plots
(Lundberg & Lee 2017), with the caveat that attributions spread arbitrarily
across correlated features; partial dependence only where features are not
strongly correlated. Explanations are computed on validation data, not training
data.

### `model_card`

The reporter writes the card (Mitchell et al. 2019): intended use, data and
split (with the fingerprint), metrics with intervals and baselines, calibration,
slices, limitations, the `MethodChoice` records for the split and the family, and
the retraining trigger.

## Interpretation language

"PR-AUC 0.41 (95 % CI 0.37–0.45) on the untouched holdout, against 0.12 for the
stratified dummy and 0.38 for logistic regression; fold SD 0.02, so the gain over
logistic regression is real but small." Say what the threshold trades: "at the
chosen threshold, 1 in 3 flagged customers churns and we catch 55 % of churners."

## Pitfalls

Random splits on time data; entities in both splits; scaling or oversampling
before the split; tuning on the reported folds; the holdout used twice; accuracy
on a 3 % positive class; SHAP on training data; a 0.99 AUC accepted without a
leakage audit; a model card that omits the slices where the model is worst.

## References

Kohavi 1995 · Varma & Simon 2006 · Cawley & Talbot 2010 · Roberts et al. 2017 ·
Bergmeir & Benítez 2012 · Kaufman et al. 2012 · Kapoor & Narayanan 2023 ·
Grinsztajn, Oyallon & Varoquaux 2022 · Niculescu-Mizil & Caruana 2005 · Saito &
Rehmsmeier 2015 · Lundberg & Lee 2017 · Mitchell et al. 2019 · Hastie, Tibshirani
& Friedman 2009 (§7.10).
