---
name: ml.model_family
version: 1.0.0
description: Choose the candidate scikit-learn model families and the categorical and text encoding for a tabular classification task from the data profile, before any model is fitted.
provides:
  tables: [tables/model_family.csv]
loads_for: [ml.tabular_classification]
desk: analyst.ml
---

# ml.model_family

The families a classification run fits are chosen from the profile by a table,
not by taste, before any model sees the outcome. The kernel image carries
scikit-learn only, so every family here is a scikit-learn estimator (M5b
Revision 17 §17.6, §17.11 Q4): no LightGBM, CatBoost, Optuna, SHAP or deep
learning.

## 1. Inputs the table reads

The `family_select` step passes six inputs; all six always resolve, so
`missing_inputs` is empty on a complete profile.

| Input path | Meaning | How the profiler computes it |
|---|---|---|
| `task.target_type` | `binary`, `multiclass` or `continuous` | `profile.target.type`, from the target's dtype and cardinality |
| `profile.n_rows` | rows after cleaning | count |
| `profile.n_features` | feature columns | columns other than the target, time and group columns |
| `profile.high_cardinality_categoricals` | a categorical feature has more than 50 levels | `profile.categoricals.high_cardinality` |
| `profile.class_min_share` | the rarest class's share | `profile.target.class_min_share` |
| `profile.text_columns` | free-text feature columns | `profile.text.count` |

`n_features` and `class_min_share` are `*` in every row today. They stay as
columns so the six inputs resolve and a later row can use them.

## 2. The rows (first match wins)

| rule | when | primary | secondary | encoding |
|---|---|---|---|---|
| `text_high_card` | text and a high-cardinality categorical | `tfidf_logistic` | `hist_gradient_boosting` | `tfidf_and_target_encoder` |
| `text` | at least one text column | `tfidf_logistic` | `hist_gradient_boosting` | `tfidf_onehot` |
| `small_high_card` | fewer than 1000 rows and a high-cardinality categorical | `logistic_regression_l2` | `random_forest` | `target_encoder_cross_fitted` |
| `high_card` | a high-cardinality categorical | `hist_gradient_boosting` | `logistic_regression_l2` | `target_encoder_cross_fitted` |
| `small` | fewer than 1000 rows | `logistic_regression_l2` | `random_forest` | `onehot` |
| `large` | at least 100 000 rows | `hist_gradient_boosting` | `logistic_regression_l2` | `native_categorical_hgb_onehot_linear` |
| `default` | anything else; a continuous target is outside this cookbook (ml.tabular_regression), so default's families are not a recommendation for it | `hist_gradient_boosting` | `logistic_regression_l2` | `native_categorical_hgb_onehot_linear` |

The rows other than `default` apply to `binary` and `multiclass` targets only.
Each row's `why_not` and `source` say why the other families lose there.

## 3. What each token means

The scikit-learn 1.9.1 names below are the intended estimators. The builder
verifies each name and argument in the kernel image; they are not verified in
this pack.

- `hist_gradient_boosting`: `HistGradientBoostingClassifier`, scikit-learn's
  histogram gradient boosting (the LightGBM family), with native missing values
  and native categorical support (`categorical_features`).
- `logistic_regression_l2`: `LogisticRegression` with the L2 penalty, on
  scaled numeric features.
- `tfidf_logistic`: `TfidfVectorizer` on each text column, then L2
  `LogisticRegression`. Its secondary, `hist_gradient_boosting`, drops the text
  columns: HGB takes dense input.
- `random_forest`: `RandomForestClassifier`.
- Encodings:
  - `onehot`: `OneHotEncoder` for every categorical;
  - `native_categorical_hgb_onehot_linear`: HGB reads the categoricals natively,
    the linear model reads them one-hot;
  - `target_encoder_cross_fitted`: `TargetEncoder` for the high-cardinality
    columns, one-hot for the rest;
  - `tfidf_onehot` and `tfidf_and_target_encoder`: TF-IDF for text, with one-hot
    or the cross-fitted target encoder for the categoricals.

## 4. Rules every family follows

1. **A target encoder sits inside the `Pipeline`.** `TargetEncoder` avoids
   leaking the row's own label only because its `fit_transform` cross-fits
   (Micci-Barreca 2001; the point of CatBoost's ordered target statistics,
   Prokhorenkova et al. 2018). Calling `fit(X).transform(X)` on training data
   is a leak. Fit it per training fold, inside the pipeline, like every other
   stateful step.
2. **No resampling and no class weights while `calibrate` is true.** They
   distort the probabilities. The threshold is chosen on validation folds
   instead (van den Goorbergh et al. 2022).
3. **Deep learning is out of this cookbook's scope**; a very large table still
   uses HGB. Tree ensembles still win on typical tabular data (Grinsztajn,
   Oyallon & Varoquaux 2022).
4. **Baselines are fitted whatever the row says**: `DummyClassifier` (most
   frequent and stratified), L2 logistic regression and
   `gradient_boosting_default` (HGB at defaults), so boosting is measured even
   under `small`.
5. **Tuning** is a nested `RandomizedSearchCV` inside the outer folds. Random
   search beats grid search (Bergstra & Bengio 2012), and at twice the budget
   it is competitive with Bayesian optimisation
   (Li, Jamieson, DeSalvo, Rostamizadeh & Talwalkar 2018). Fix `n_iter` from a timed pilot fit
   **before** the search, and never raise it after seeing scores. HGB's
   `early_stopping` on its internal `validation_fraction` stays as the inner
   split.
6. **Explanations** are computed on validation folds only. Permutation
   importance has the same correlated-feature problem as SHAP: it splits
   importance between correlated features and probes points that do not occur
   (Strobl et al. 2008; Hooker, Mentch & Zhou 2021). Cluster features by
   |Spearman ρ| > 0.7 (`CAVEAT_RHO`) and permute or report one per cluster (the
   scikit-learn multicollinear-features example). Use partial
   dependence with ICE curves (`kind="both"`; Goldstein et al. 2015).

## 5. Pitfalls this pack prevents

- **A family chosen after seeing scores**: the choice is a `MethodChoice`
  record made from the profile before any fit.
- **A tuned GBDT on a few hundred rows**: its variance swamps its gain.
- **One-hot or naive target means over hundreds of levels**: sparse and noisy,
  or a leak of the row's own label.
- **Rebalancing a model whose probabilities are reported**: miscalibrated
  probabilities and a threshold that is not the validation folds'.

## 6. References

Bergstra & Bengio 2012, JMLR 13:281 · Goldstein, Kapelner, Bleich & Pitkin 2015,
JCGS 24:44 · Grinsztajn, Oyallon & Varoquaux 2022, NeurIPS Datasets and
Benchmarks · Hastie, Tibshirani & Friedman 2009, The Elements of Statistical
Learning §7.3 · Hooker, Mentch & Zhou 2021, Statistics and Computing 31:82 ·
Li, Jamieson, DeSalvo, Rostamizadeh & Talwalkar 2018, JMLR 18(185) ·
Micci-Barreca 2001, SIGKDD Explorations 3(1):27 · Probst, Wright & Boulesteix
2019, WIREs DMKD 9:e1301 · Prokhorenkova et al. 2018, NeurIPS · Strobl et al.
2008, BMC Bioinformatics 9:307 · van den Goorbergh et al. 2022, JAMIA 29:1525 ·
Wang & Manning 2012, ACL.
