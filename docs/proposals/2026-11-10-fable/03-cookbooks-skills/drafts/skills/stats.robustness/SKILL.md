---
name: stats.robustness
version: 0.1.0
description: Pre-registered specification curves: lock the list of reasonable analysis variants before running any, run them all, report the whole curve with the primary unchanged; joint inference only where the design allows it.
provides:
  tables: [tables/robustness_family.csv]
  checks: [checks/robustness.py]
  rubrics: [rubrics/robustness.v1.md]
  templates: [templates/robustness_appendix.md]
loads_for: [stats.robustness_check, stats.ab_test, causal.observational_ate, causal.did_synth_control, ml.model_evaluation_report]
desk: analyst.statistics
---

# stats.robustness

**Status: DRAFT proposal (Fable review 2026-11-10). Not in `skills/`.**

A result is robust when the reasonable alternative ways of computing it agree.
The failure mode this pack prevents is the opposite move: trying variants until
one agrees with the story (the garden of forking paths, Gelman & Loken 2014).
Hence the one rule everything else follows from: **the list of specifications is
locked before any of them runs**, and the pre-registered primary stays the
headline whatever the curve shows.

## 1. Vocabulary

- **Specification**: one complete, resolved choice of estimator, sample rule,
  covariate set, outlier rule, window and standard-error method.
- **Specification curve** (Simonsohn, Simmons & Nelson 2020): every specification's
  estimate with its interval, sorted.
- **Descriptive summary**: the share of specifications with the primary's sign and
  the share whose interval excludes zero, plus the median estimate.
- **Joint inference**: a test of the whole curve against the null. Valid under
  randomisation by permuting the assignment (the null is known to hold); for a
  difference-in-differences by placebo tests in space and time. Not valid for an
  observational curve, where the specifications share the same unknown bias.

## 2. Inputs the table reads

`claim.type` (`mean_difference`, `proportion_difference`, `regression_coefficient`,
`causal_ate`, `forecast_accuracy`, `model_metric`, `correlation`), `claim.design`
(`randomised`, `observational`, `did`), `data.clustered`, `data.time_indexed`.

## 3. Procedure

1. Table lookup → the specification families to vary, the minimum count, the
   summary and inference kind, and what is forbidden.
2. Resolve the specifications; refuse duplicates (`robust.specs_non_redundant`);
   digest the list (RFC 8785-style canonical JSON); write `spec_list.json`. The
   step `requires_lock`: the digest enters the pre-registration.
3. Run every specification; a failure is recorded with its reason, never dropped
   (`robust.all_specs_run`). The run list's digest must equal the locked one
   (`robust.specs_preregistered`, gate on failure).
4. Summarise (`robust.sign_share_reported`); joint inference only where the table
   says so.
5. Appendix: the curve figure, the summary line, the primary's rank, and the
   sentence the table allows.

## 4. Allowed sentences

- `descriptive_only`: "Across N pre-registered specifications, k share the sign of
  the primary and j exclude zero (median x). The primary estimate is y."
- `joint_permutation_under_the_null`: the above, plus "the observed curve is more
  extreme than p of permuted curves".
- Never: "the robust specification shows", "after removing the outlier
  specification", or any re-ranking of the primary.

## 5. For the methodologist

1. Confirm that joint inference stays off for observational curves (the table
   does so) and the placebo rule for DiD.
2. The minimum specification counts per family (4–10) are conventions.
3. Winsorising and trimming variants change the estimand; the appendix must say so.
