---
name: ml.explainability
version: 1.0.0
description: Explain a fitted tabular model on validation folds only, with permutation importance and partial dependence, and name every strongly correlated pair of explained features in a caveat.
provides:
  checks: [checks/explain_checks.py]
loads_for: [ml.tabular_classification]
desk: analyst.ml
---

# ml.explainability

An importance computed on the rows a model was fitted on measures memorisation, not what the model uses to generalise. And an
importance split between two correlated features says little about either. This pack fixes where explanations are computed and
makes the correlation caveat a checked part of the artifact. Its two checks run on the platform, in the explain step's
acceptance; the agent does not run them and never re-implements them.

## The procedure (scikit-learn 1.9.1 in the image; SHAP is not installed)

1. Compute every explanation on **validation folds**: out-of-fold permutation importance (`sklearn.inspection`'s
   `permutation_importance` on each fold's validation rows, averaged), never on training rows and never on the holdout. The
   holdout is read once, in the score step (M5b Revision 17.11, Q2 and finding 3).
2. Cluster the explained numeric or bool features by |Spearman rho| > 0.7 (`CAVEAT_RHO`). Permute or report one feature per cluster, as
   in the scikit-learn multicollinear-features example. Permutation importance, like SHAP, splits importance between correlated
   features and probes points that do not occur (Strobl et al. 2008; Hooker, Mentch & Zhou 2021).
3. Use partial dependence with ICE curves (`kind="both"`; Goldstein et al. 2015) in place of SHAP dependence plots, and only
   for features outside a correlated cluster.
4. Write `explanations` (`result.json`):

   ```json
   {"computed_on": "validation_folds", "method": "permutation_importance",
    "features": [{"name": "x1", "importance": 0.12, "sd": 0.01}],
    "caveats": [{"features": ["x1", "x2"], "text": "x1 and x2 are correlated; their importance is shared"}]}
   ```

   `features[].name` are the explained features (unique). Each caveat's `features` names one correlated cluster.

## The checks

- **`model.explanation_on_validation_data`** (retry): `pass` exactly when `computed_on` is `"validation_folds"`. Anything else,
  `"holdout"` included, is `fail`. A body that is not an object, or a `computed_on` that is not a string, is `error`
  `explanations_invalid`.
- **`model.correlated_features_caveat`** (warn): the check recomputes |Spearman rho| from the staged rows for every pair of
  explained features that are numeric or bool (as 0/1) columns of the rows with at least 2 distinct non-null values, over the
  pair's shared non-null rows (at least `MIN_PAIR_ROWS` = 20 of them). Every pair strictly above `CAVEAT_RHO` = 0.7, a module
  constant no cookbook can weaken, must have both names in one caveat's `features`; an uncovered pair is `fail`, named in the
  message and in `details.uncovered` with its rho. A malformed `features` or `caveats` list is `error` `explanations_invalid`.

## Residuals (state them)

- An explained feature that is not a column of the staged rows (an engineered or one-hot feature) or is not numeric is not
  assessed. It is listed in `details.not_assessed` (`not_in_rows`, `not_numeric`, or `constant` for a constant or all-null
  column) and counted in the message.
- A pair with fewer than `MIN_PAIR_ROWS` shared non-null rows (`too_few_rows`), or constant on them
  (`constant_on_shared_rows`), has no rho. It is listed in `details.pairs_not_assessed` and counted in the message.
- Rho is computed over all staged rows, not the validation folds alone. It is a property of the features, not of the fit.
- Only monotone (rank) association is screened. Non-monotone dependence between features passes.
- `computed_on` is the analyst's statement. The check cannot open the model or see which rows the importance was computed on.
