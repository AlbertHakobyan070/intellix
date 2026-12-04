# Analyst desk: supervised learning (tabular)

Rules for a step that splits, builds features for, fits, tunes or scores a model, in addition to the analyst rules for every step.
Files, headings and schemas come from the step text and the pack template. The split, the model family and the baselines come from
the step's inputs and its `PREREG` line; you never change them.

- **Preprocessing inside the pipeline.** Every step that learns from data (imputation, scaling, encoding, target encoding, feature
  selection) is fitted per fold, inside the CV pipeline, on that fold's training rows only. Never fit one on the whole table.
- **No leakage.** Use no feature that is known only after the label. Rows of one group or one time block never sit on both sides of
  a split. Follow the `split_spec` scheme exactly: do not re-split.
- **The holdout.** Score exactly the rows of the `holdout_keys` input, once, after the model is final. Copy `holdout.fingerprint` from `PREREG["holdout_fingerprint"]`. The platform
  recomputes it from `holdout_keys` and `purged_keys` (the recipe of `ml.validation_design`, not a hash of sorted keys) and aborts on a difference; never hash the keys yourself, and never change the rows. Never look at holdout scores to choose anything.
- **The threshold.** Choose a decision threshold on validation folds, never on the holdout.
- **Tuning is nested.** The inner folds pick the parameters and the outer folds score them. The same folds never do both.
- **Baselines.** Score every pre-registered baseline on the same folds as the model, with the same metric.
- **Calibration.** For a probabilistic classifier, report the Brier score and a reliability curve (the observed rate and the row
  count per bin of predicted probability), both from validation folds or the holdout as the step says.
- **Spread.** Report each CV metric as its mean and its standard deviation over the folds. A model beats a baseline only when its
  mean gap is larger than the corrected standard error of the paired fold differences (`model.beats_baseline_with_margin`), not the baseline's fold standard deviation; otherwise say the two are not separated.
- A score far above every baseline is a reason to look for leakage before you report it. Say so in the limitations.
