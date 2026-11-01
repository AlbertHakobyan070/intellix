---
name: stats.test_selection
version: 1.0.0
description: Choose and run the right two-sample or k-sample test from the data profile, with an effect size and a confidence interval every time; Welch by default, never Student; no pre-test gatekeeping.
provides:
  tables: [tables/test_selector.csv]
  checks: [checks/srm.py, checks/two_sample.py]
  rubrics: [rubrics/ab.v1.md]
  templates: [templates/ab_result.md]
loads_for: [stats.hypothesis_test, stats.ab_test, stats.descriptive_summary, causal.observational_ate, mkt.funnel_cohort]
desk: analyst.statistics
---

# stats.test_selection

This pack turns "which test?" from a judgement call into a table lookup, and
turns "is it significant?" into an estimate with an interval. Load it whenever a
step compares groups.

## 1. What the planner needs from the profile

The decision table `tables/test_selector.csv` reads these inputs. The profiler
computes them **outcome-blind** for confirmatory tasks (no outcome-by-arm
summaries before the pre-registration lock; CONSENSUS D7):

| Input path | Meaning | How it is computed |
|---|---|---|
| `profile.outcome.type` | `continuous`, `ordinal`, `binary`, `count`, `time_to_event` | dtype + cardinality + the goal's metric definition; the owner confirms when ambiguous (a 0–10 score is ordinal unless the owner declares it interval) |
| `design.groups` | number of groups compared (1 for a one-sample question) | from the pre-registration's grouping column |
| `design.paired` | repeated measures on the same unit | from the design: same unit id in every group |
| `profile.n_min` | the smallest group size | counts per group |
| `profile.skew_severe` | `true` when any group has Fisher skewness with absolute value above 2, or more than 5 % of values beyond 3 robust z-scores (median/MAD) | computed on the outcome within each group **after** the lock; before the lock it is computed on the pooled outcome |
| `profile.min_expected_count` | for binary outcomes, the smallest expected cell count of the k×2 table under the pooled rate | counts; `null` for non-binary outcomes |

A missing input never matches a specific row; the table falls through to the
next row whose cell is `*`, and the `MethodChoice` lists the gap under
`missing_inputs` so the planner can ask or compute it.

## 2. Procedure

1. **Look up** the table: `MethodChoice = evaluate(test_selector.csv, inputs)`. The
   record carries the winning `rule_id`, the selected test, effect size and CI
   method, the later-matching rows as `alternatives`, the `why_not` text and the
   `source`. It is written to the plan revision; the plan gate shows it.
2. **If `tie` is true** (the default row), the planner asks `method.select` among the
   listed options or, under the degradation `owner_choice_gate`, the owner. Nothing
   outside the options is allowed.
3. **Run the estimator** named by `out.test` with the pack's checks when one exists
   (`two_sample.welch_t`, `two_sample.two_proportions`, `two_sample.mann_whitney_cliffs`)
   or the standard library call otherwise (scipy, statsmodels, lifelines), always
   producing the triple *statistic, effect size with CI, p-value*.
4. **Report the diagnostics listed in `out.report`** (variance ratio, Q-Q plots,
   skewness, expected counts) as context. They never change the test after the
   fact: a Levene- or Shapiro-gated switch inflates error rates (Zimmerman 2004;
   Rasch, Kubinger & Moder 2011). The switch to a rank-based test is decided by
   the table from the profile, before the outcome is seen.
5. **Apply the multiplicity rule** in `out.multiplicity` to every family of
   comparisons declared in the pre-registration (Holm by default; Benjamini–Hochberg
   only when the pre-registration asks for FDR control).
6. **Write** `templates/ab_result.md` (or the step's own template) with every number
   taken from the artifact, never retyped.

## 3. Interpretation language

- Report the estimate first: "Conversion was 0.35 percentage points higher in B
  (risk difference +0.0035, 95 % CI −0.0007 to +0.0077)". Then the test.
- An interval that includes zero is "no evidence of a difference at this sample
  size", never "no difference"; quote the minimum detectable effect the design had.
- Effect sizes carry their scale: Hedges' g is in pooled-SD units; Cliff's δ is the
  probability difference P(X > Y) − P(X < Y); a risk difference is in percentage
  points; a rate ratio and a hazard ratio are multiplicative.
- Never report a bare p-value (Wasserstein & Lazar 2016, ASA statement).

## 4. Pitfalls this pack prevents

- **Student's t by default.** Welch costs nothing when variances are equal and
  protects when they are not (Delacre, Lakens & Leys 2017).
- **Pre-test gatekeeping.** See step 4.
- **Peeking.** A fixed-horizon test looked at repeatedly has an inflated false
  positive rate; the pre-registration's `stop_rule` decides (`fixed_horizon` or
  `sequential` with an always-valid method, Johari et al. 2022).
- **Confusing the question.** Mann–Whitney tests stochastic dominance, not a mean
  difference; say which question was answered.
- **SRM ignored.** `checks/srm.py` runs before any outcome comparison in an
  experiment; a failure gates to the owner (Fabijan et al. 2019).

## 5. References

Cochran 1954 · Newcombe 1998 (Stat Med 17:873 and 17:2635) · Agresti & Caffo 2000 ·
Welch 1947 · Delacre, Lakens & Leys 2017 · Delacre et al. 2019 (Welch ANOVA) ·
Zimmerman 2004 · Rasch, Kubinger & Moder 2011 · Fagerland & Sandvik 2009 ·
Hedges 1981 · Hedges & Olkin 1985 · Borenstein et al. 2009 · Lakens 2013 ·
Cliff 1993 · Mann & Whitney 1947 · Hodges & Lehmann 1963 · Holm 1979 ·
Games & Howell 1976 · Dunn 1964 · Cox 1972 · Grambsch & Therneau 1994 ·
Fabijan et al. 2019 · Kohavi, Tang & Xu 2020 · Johari, Koomen, Pekelis & Walsh 2022
(Operations Research 70:1806) · Wasserstein & Lazar 2016.
