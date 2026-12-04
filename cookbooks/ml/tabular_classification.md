---
id: ml.tabular_classification
version: 1.5.5
title: Tabular classification — split, baselines, tuned gradient boosting, calibration, explanation, model card
area: ml
status: stable
tier_min: T2
desk: analyst.ml
match:
  intents: [classify, predict_class, churn, default_risk, propensity]
  keywords: [classification, classifier, predict whether, churn, fraud, propensity, probability of, binary target]
  data_kinds: [tabular]
  question_kinds: [empirical]
explain:
  plain: "Builds a model that predicts which of a few classes a row belongs to (will this customer leave, will this loan default), and tells you honestly how well it will work on new data. The test rows are set aside and locked before any model is tried, and they are scored exactly once."
  technical: "Profile with leakage scans, then a table-chosen validation scheme and model family; the analyst cuts and fingerprints the holdout, fits preprocessing inside a per-fold pipeline, reports four baselines with fold spread, tunes by nested random search, fixes calibrator and threshold on validation folds, scores the holdout once, explains by per-fold permutation importance, and writes a model card. Confirmatory and pre-registered; a near-perfect cross-validated score gates as a leakage symptom."
params:
  target: {type: column_ref, required: true, description: "the column to predict",
    label: "Column to predict",
    explain: {plain: "The column holding the answer you want predicted, such as whether the customer left. It must have a small number of distinct values.",
      technical: "The categorical target (binary or multiclass); a continuous target is refused at the profile step."}}
  positive_class: {type: string, default: null, description: "the class whose probability is reported; default = the rarest",
    label: "Class to report",
    explain: {plain: "The outcome whose probability you want, such as churned. Leave it empty and the rarer outcome is used.",
      technical: "The class whose predicted probability is calibrated, thresholded and scored; empty means the class with the smallest share."}}
  time_column: {type: column_ref, default: null, description: "observation time; forces forward-chaining validation",
    label: "Date column",
    explain: {plain: "If rows are observed over time, the column with the date. The test rows are then always later than the training rows.",
      technical: "Observation time; the validation scheme becomes forward chaining with an embargo of the label look-ahead, and the holdout is the latest block."}}
  group_column: {type: column_ref, default: null, description: "entity key with repeated rows (customer, device)",
    label: "Repeated-entity column",
    explain: {plain: "If the same customer or device appears in several rows, the column that identifies it. All rows of one entity then stay on the same side of the split.",
      technical: "Entity key; grouped folds keep every row of an entity in one fold, and leak.split_disjoint checks the holdout against it."}}
  label_time_column: {type: column_ref, default: null, description: "when the label became known; enables the feature look-ahead check",
    label: "Outcome-known date column",
    explain: {plain: "If you know when each outcome became known, give that date column. A feature recorded after the outcome is then caught.",
      technical: "Label time; enables leak.feature_after_label, which flags features whose timestamps follow the label's."}}
  metric: {type: enum, values: [pr_auc, roc_auc, log_loss, brier, f1, balanced_accuracy], default: pr_auc, description: "pr_auc is scikit-learn's average_precision_score (the step-wise sum), never the trapezoid area under the PR curve",
    label: "Score to optimise",
    explain: {plain: "The single number the model is judged by. The default rewards finding the rare class without too many false alarms.",
      technical: "The primary metric, fixed in the pre-registration; the area under the precision-recall curve is scikit-learn's average precision, never the trapezoid area."},
    value_labels: {pr_auc: "Precision-recall area (rare classes)", roc_auc: "ROC area", log_loss: "Log loss (lower is better)", brier: "Brier score (lower is better)", f1: "F1 at the chosen cut-off", balanced_accuracy: "Balanced accuracy"}}
  threshold_rule: {type: enum, values: [f1_max, youden, cost], default: f1_max, description: "how the operating threshold is chosen on out-of-fold predictions; locked in the pre-registration",
    label: "How the cut-off is chosen",
    explain: {plain: "Where to draw the line between predicting yes and no. It is chosen on validation data and written down before the test rows are scored.",
      technical: "Operating-threshold rule on out-of-fold predictions: maximise F1, maximise Youden's J (sensitivity plus specificity minus one), or minimise expected cost at the cost ratio. Pre-registered; the finalize check compares the reported rule with it."},
    value_labels: {f1_max: "Best balance of precision and recall", youden: "Best balance of catching and not over-flagging (Youden)", cost: "Lowest cost, given the cost ratio"}}
  cost_ratio: {type: float, required_if: "params.threshold_rule == 'cost'", forbidden_if: "params.cost_ratio <= 0", description: "cost of a false negative over the cost of a false positive; needed only when threshold_rule is cost, and then above zero",
    label: "Cost of a miss versus a false alarm",
    explain: {plain: "Needed only when the cut-off is chosen by cost: how many times worse a missed case is than a false alarm.",
      technical: "Cost of a false negative divided by the cost of a false positive; the threshold minimises the expected cost on out-of-fold predictions. Pre-registered with the rule."}}
  calibrate: {type: bool, default: true, description: "fit a probability calibrator on validation folds",
    label: "Calibrate probabilities",
    explain: {plain: "Adjusts the model's probabilities so that a stated 30 percent really happens about 30 percent of the time.",
      technical: "A calibrator fitted on validation folds: one calibrator on the pooled out-of-fold predictions: sigmoid below a thousand of those rows, isotonic otherwise (pre-registered). Resampling and class weights are not used while this is on."}}
  explain: {type: bool, default: true, description: "compute permutation importance and partial dependence",
    label: "Explain the model",
    explain: {plain: "Adds which columns the model relies on and how each changes its predictions.",
      technical: "Permutation importance and partial dependence with ICE curves on each outer fold's validation rows, correlated features clustered."}}
  tune: {type: bool, default: true, description: "tune the boosting model by nested random search",
    label: "Tune the model",
    explain: {plain: "Searches for better model settings. Slower; the tuned model is kept only if it clearly beats the untuned one.",
      technical: "Nested RandomizedSearchCV inside the training folds with a pilot-timed number of iterations; kept only if it beats the default boosting baseline by more than one corrected standard error."}}
  tune_budget_minutes: {type: int, default: 8, min: 1, max: 9, description: "wall-clock budget of the tuning search",
    label: "Tuning time limit (minutes)",
    explain: {plain: "How long the search for better settings may run, at most.",
      technical: "Sizes the search's iteration count from a timed pilot fit; the step's wall and CPU budgets are derived from it."}}
  forecast_horizon: {type: duration, default: null, description: "label look-ahead; the embargo when time_column is set",
    label: "How far ahead the outcome looks",
    explain: {plain: "If the outcome is measured some time after the row (churn within three months), that period. Rows too close to the test block are dropped.",
      technical: "Label look-ahead; the embargo between training and holdout when a date column is set, and the purge of rows whose label window reaches into the holdout."}}
  fairness_columns: {type: column_list, default: [], description: "protected attributes to slice the evaluation by",
    label: "Groups to compare",
    explain: {plain: "Columns such as age band or region. The results are reported separately for each group so a weak spot is visible.",
      technical: "Protected or business attributes; the holdout scores are sliced by each level with its size, and model.slice_metrics warns on a missing slice."}}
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
  threshold_rule: $params.threshold_rule
  cost_ratio: $params.cost_ratio
  calibration_method_rule: sigmoid_if_pooled_oof_rows_below_1000_else_isotonic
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
      - {check: schema.json, args: {output: baseline_metrics, schema: cv_metrics.v1}, on_fail: retry}
      - {check: model.baselines_present, args: {required: [dummy_most_frequent, dummy_stratified, logistic_regression_l2, gradient_boosting_default]}, on_fail: retry}
      - {check: model.cv_fold_std_reported, on_fail: retry}
      - {check: model.implausible_score, on_fail: gate}
      - {check: repro.seeded, on_fail: warn}
    budget: {usd: 0.30, tokens: 120000, wall_s: 490, tool_calls: 20, sandbox_cpu_s: 600}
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
    budget: {usd: 0.30, tokens: 120000, wall_s: $params.tune_budget_minutes * 60 + 300, tool_calls: 15, sandbox_cpu_s: $params.tune_budget_minutes * 120}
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
      - {check: schema.json, args: {output: final_choice, schema: final_choice.v1}, on_fail: retry}
      - {check: model.calibration_reported, args: {rule: $prereg.calibration_method_rule}, when: "params.calibrate == true", on_fail: retry}
      - {check: model.threshold_from_validation, args: {rule: $prereg.threshold_rule, cost_ratio: $prereg.cost_ratio}, on_fail: retry}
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
      - {check: schema.json, args: {output: metrics, schema: classification_metrics.v1}, on_fail: gate}
      - {check: model.holdout_fingerprint_match, args: {expected: $prereg.holdout_fingerprint}, on_fail: abort}
      - {check: model.holdout_scored_once, on_fail: abort}
      - {check: model.slice_metrics, args: {columns: $params.fairness_columns}, on_fail: warn}
      - {check: critic, rubric: skills/ml.validation_design/rubrics/validation.v1.md, min_score: 0.7, blocking: false}
    budget: {usd: 0.25, tokens: 60000, wall_s: 180, tool_calls: 8, sandbox_cpu_s: 60}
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
    budget: {usd: 0.30, tokens: 80000, wall_s: 250, tool_calls: 10, sandbox_cpu_s: 240}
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
    budget: {usd: 0.45, tokens: 60000, wall_s: 180, tool_calls: 6}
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
goldens: [goldens/tabular_known_signal.yaml, goldens/tabular_trap_label_echo.yaml]
changelog:
  - {version: 1.3.0, date: 2026-11-01, note: "table-driven CV and model-family choice, holdout fingerprint in the pre-registration, leakage checks as hard gates, critic rubric"}
  - {version: 1.3.1, date: 2026-11-12, note: "grant lines follow the M5 agent profiles (M5a W0c: tool names renamed or removed)"}
  - {version: 1.3.2, date: 2026-11-23, note: "validation floor (M5b section 7): split's leak.temporal_split and leak.split_disjoint gate and read the staged rows and holdout_keys, schema.scheme_matches_choice gates scheme drift, leak.feature_after_label stays on features only, leak.preprocessing_in_pipeline gates; split always writes purged_keys (zero rows when nothing is purged), and under the small row holdout_keys takes the fold form (key, fold), checked fold by fold"}
  - {version: 1.3.3, date: 2026-11-24, note: "budgets compile at T2: split, features, evaluate and explain author the sandbox_cpu_s their sandbox.exec grant needs (C008), and the step walls and CPU are resized to the T2 caps (V011: every wall at or above its eta prior, tune's CPU pays 2 CPUs of the small profile, tune_budget_minutes max 9 so the longest path fits 0.85 x 3600); back to draft: it never compiled and still does not (V009, V010: the ML-b skill packs, checks and schemas are absent), it has no goldens and its budgets are unmeasured - stable again after ML-b, the goldens and one measured live run (L-154)"}
  - {version: 1.4.0, date: 2026-11-26, note: "ML-b (M5b Revision 17 with 17.11): compiles at T2, and every front-matter number binds (T2 wall_s 3600; the profile step's sandbox_cpu_s 90); the profile step refuses a continuous target (dq.target_categorical, allowed binary and multiclass, abort), so a regression table never reaches family_select; split checks the holdout fingerprint recipe before the lock and hands schema.scheme_matches_choice the table record by reference (a bare name made it error on every run); evaluate becomes finalize (calibrator, threshold and gap on validation folds, retry-able) and score (the holdout once, ask_owner on any failure); features, baselines, tune, finalize and explain receive holdout_keys and purged_keys; explain refits the frozen pipeline per outer fold (finalize's model has seen every CV row); the fold form (cv_scheme's small row) is spelled out for fitting, finalize and score; model.implausible_score reads ROC AUC against the pack's constant (no args), model.beats_baseline_with_margin uses the corrected SE of paired fold differences, leak.suspicious_correlation's threshold lives in the pack; the card resolves its citations; scikit-learn 1.9.1 only (no LightGBM, CatBoost, Optuna or SHAP); one golden, the known-signal table (the four trap goldens listed before were never written: traps 5-9 and 21 are bench rows); still draft until one measured live T2 run (17.9)"}
  - {version: 1.5.0, date: 2026-11-30, note: "promoted to stable for checkpoint C1's live demo job (c) (ADR-0019 item 2(c)), by the lead's ruling that the C1 live demo run is the measured live T2 run the 1.x changelog asked for; if that run fails its acceptance the cookbook returns to draft. The threshold rule (threshold_rule: f1_max, youden or cost, with cost_ratio required only for cost) and the calibration method rule (sigmoid under 1000 calibration rows, else isotonic) are locked in the pre-registration, and model.threshold_from_validation compares the reported rule with the pre-registered one; schema.json checks on baselines and finalize (retry) and on score (gate, never retried); pr_auc is average_precision_score; the features step drops id columns; a trap golden on trap 9's label echo and a truth block on the known-signal golden. Named limitation M1: the steps before score receive the full table including the holdout labels, and holdout exclusion rests on the analyst's recorded keys, not on a platform guard; the model card says so"}
  - {version: 1.5.1, date: 2026-11-30, note: "finalize can pass (live demo (c) run 5, L-167): final_choice.v1 takes the analyst charter's root `prereg` echo, which stat.prereg_followed needs on every confirmatory result.json (the template refused it, so no run could pass finalize); finalize hands the pre-registered calibration_method_rule to model.calibration_reported, which now fails a method the rule does not name for the reported pooled out-of-fold rows (`n_oof_rows`; run 5 fitted isotonic on 960 rows); ml.evaluation 1.0.2. Still stable: the C1 demo run stays the measured run"}
  - {version: 1.5.2, date: 2026-12-01, note: "live demo (c) preflight, L-167: wording only, no plan or check change. The analyst texts say how to write holdout.fingerprint (copy PREREG, never hash), the one-column typed train_keys and scored_keys, baselines and secondary as plain numbers, slices levels, the tuning scheme and inner_n_splits, the calibration rule read from PREREG locked, positive_class as the rarest class unless set, and the corrected standard error margin; ml.evaluation 1.0.3. Still stable"}
  - {version: 1.5.3, date: 2026-12-04, note: "L-168: the score step's usd cap is 0.25 (was 0.15): live demo (c) run 10 spent 0.108 on three calls and was refused the fourth call's 0.045 reservation; the steps now need 2.55, all the 2.55 V011 allows at T2"}
  - {version: 1.5.4, date: 2026-12-04, note: "L-168: usd caps follow live demo (c) run 11 (spent: tune 0.099, baselines 0.115, explain 0.210, model_card 0.154 and refused its fourth call): tune 0.30 (was 0.50), baselines 0.30 (was 0.40), explain 0.30 (was 0.25), model_card 0.45 (was 0.20); the T2 sum stays 2.55"}
  - {version: 1.5.5, date: 2026-12-04, note: "L-168: model_card says how the card writes numbers (live demo (c) run 12 failed report.numbers_traced twice on an Alpha 0.05 the pre-registration does not hold)"}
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
Prokhorenkova et al. 2018). The profile marks a column whose every value is
distinct (a string or integer key such as `customer_id`) with role `id`: the step
drops every role `id` column, and any identifier-like string or integer column with a
distinct share above 0.9 (a float feature is never dropped by that clause), from the features before the pipeline is built (a row key can only
memorise rows), and names the dropped columns in the `feature_report` and in the
model card. The step receives `holdout_keys` and `purged_keys`,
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
SD. The `pr_auc` of the primary metric, here and everywhere below, is scikit-learn's
`average_precision_score`, not the trapezoid area under the PR curve (which is
optimistic on a step-shaped curve; Saito & Rehmsmeier 2015). `model.implausible_score` reads the cross-validated ROC AUC whatever the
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
HGB's `early_stopping` holds out rows inside each inner fit and is not the inner CV: write `tuning.scheme` as `split_spec.tuning` and
`inner_n_splits` as the search's `cv` (at least 2).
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
the step says to calibrate, fit by the `calibration_method_rule` in `PREREG["locked"]`: ONE calibrator is fitted on the pooled out-of-fold predictions of the CV
(every CV row predicted once by a model that did not see it; Niculescu-Mizil &
Caruana 2005), never one calibrator per fold (`CalibratedClassifierCV`'s
ensemble of per-fold calibrators is not used). It is sigmoid (Platt) when those
pooled out-of-fold rows number fewer than 1000 (isotonic overfits a small
sample), isotonic otherwise; the pre-registered `calibration_method_rule`
(`sigmoid_if_pooled_oof_rows_below_1000_else_isotonic`) fixes this before any fit;
`final_choice` records those rows as `calibration.n_oof_rows`, and `model.calibration_reported` compares
the method with the rule.
The deliverable `model` is the refitted pipeline with that calibrator on top
(`FrozenEstimator` takes the place of the removed `cv="prefit"`). The
operating threshold is chosen on out-of-fold predictions by the pre-registered
`threshold_rule`: `f1_max` (the threshold with the highest F1), `youden` (the
highest sensitivity + specificity - 1) or `cost` (the lowest expected cost at
`cost_ratio`, the cost of a false negative over that of a false positive; the
param is required only for `cost`). `final_choice` records the rule as
`threshold.rule` and the ratio as `threshold.cost_ratio`, and
`model.threshold_from_validation` compares `threshold.rule` with
`$prereg.threshold_rule` and, for `cost`, `threshold.cost_ratio` with `$prereg.cost_ratio` (exact equality), retrying the step on a difference: the rule is never
picked after the scores are seen. The train/validation gap is computed. `positive_class` is the rarest class unless the owner set one, in `final_choice` and in `metrics` alike. All of it goes into `final_choice` (final_choice.v1), which has no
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
metric (`pr_auc` is `average_precision_score`, also on each bootstrap resample) with a bootstrap CI, ROC and PR curves, a calibration curve with the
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
retraining trigger. Every source it cites must resolve. Under its limitations
section the card states that the steps before `score` (`features`, `baselines`,
`tune`, `finalize`) receive the full table including the holdout labels, and that
holdout exclusion is asserted by the analyst's recorded keys (`holdout_keys` and
`purged_keys`, checked by fingerprint), not enforced by the platform.
Every number in the card (`report.numbers_traced`) comes from an input and is followed by its own anchor `[^id]`, one claim per anchor. Under `## Pre-registration` write only what the locked pre-registration holds: this cookbook registers no hypotheses, so the card states no alpha or significance level anywhere.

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
