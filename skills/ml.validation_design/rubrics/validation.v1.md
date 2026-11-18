---
rubric: ml/validation.v1
version: 1.0.0
applies_to: [ml.tabular_classification, ml.tabular_regression, ml.imbalanced_classification, nlp.text_classification]
pass_score: 0.7
judge_role: review.critique
blocking_dimensions: [2, 3]
---

# Critic rubric — validation design and model evaluation (v1)

The judge reads `split_spec`, `checks.json`, the metrics artifact and the model
card. It verifies consistency between them; it does not retrain.

| # | Dimension | Weight | 1 | 0.5 | 0 |
|---|---|---|---|---|---|
| 1 | **Scheme matches the profile** | 0.20 | the scheme equals the `MethodChoice` from `cv_scheme.csv`; time-indexed data uses forward chaining with an embargo ≥ horizon; entities are grouped | a defensible recorded deviation | random k-fold on time data; an entity in both splits |
| 2 | **Holdout discipline** | 0.20 | holdout fingerprint in the pre-registration equals the fingerprint of the rows the final metric used; the holdout was scored once | scored twice with the second score reported | fingerprint missing or mismatched; holdout used for selection |
| 3 | **Leakage checks** | 0.15 | all `leak.*` checks pass; no feature uses post-label information; preprocessing fitted inside folds | a `warn` discussed | any `leak.*` fail ignored; scaler/encoder/resampler fitted before the split |
| 4 | **Nested tuning** | 0.10 | hyper-parameters chosen inside training folds; the reported score comes from untouched folds | tuning folds reused with a caveat | the selecting fold's score reported |
| 5 | **Baselines and variance** | 0.15 | dummy and simple baselines on the same folds; fold mean ± SD; a difference smaller than the fold SD is not claimed | baselines present, SD missing | no baseline, or a claim inside the noise |
| 6 | **Metric fits the task** | 0.10 | PR-AUC / calibration for rare classes; MAE/RMSE with units and a naive reference for regression; thresholds chosen on validation data | accuracy reported alongside a suitable metric | accuracy alone on an imbalanced target |
| 7 | **Honest gaps** | 0.10 | train/validation gap reported; implausibly high scores investigated as leakage first | gap reported, not discussed | a near-perfect score accepted without a leakage audit |

**Blocking conditions**: dimension 2 or 3 scored 0; a headline metric computed on
training data; a `leak.*` check with status `fail` in `checks.json`.
