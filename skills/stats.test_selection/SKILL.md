---
name: stats.test_selection
version: 1.2.0
description: Choose and run the right two-sample or k-sample test from the data profile, with an effect size and a confidence interval every time; Welch by default, never Student; no pre-test gatekeeping.
provides:
  tables: [tables/test_selector.csv]
  checks: [checks/srm.py, checks/two_sample.py, checks/hypothesis_checks.py, checks/multiplicity.py, checks/orientation.py]
  rubrics: [rubrics/ab.v1.md]
  templates: [templates/ab_result.md, templates/ab_result.v1.schema.json, templates/hypothesis_report.md, templates/hypothesis_result.v1.schema.json]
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
| `profile.skew_severe` | before the lock: `true` when `\|G1\| > 2`: for an unpaired design G1 is the pooled within-arm skewness G1_w (each arm with at least 3 values is centred on its own mean first; Fisher's k3 and k2 are pooled over arms with weights n_i - 2 and n_i - 1; equal to Fisher's bias-adjusted G1 with one arm or no arm column; ADR-0013), for a paired two-arm design Fisher's G1 of the within-unit differences (second arm minus first) over complete units; `null` when fewer than 5 eligible values remain, every eligible arm (or the differences) is numerically constant, or G1 is not finite | the profiler, outcome-blind: invariant to an additive shift of any arm, not to arm-wise scale or shape (a multiplicative effect or one dominant-spread arm can still move it). The robust-z outlier share (more than 5 % of values beyond 3 robust z-scores, median/MAD) is computed **within groups after the lock**, in M5: on pooled values it fires on unequal variances, in 89.5 % of 4,000 seeds of N(0, 1) x 40 against N(0.5, 4) x 15 against 5.7 % for the pooled `\|G1\| > 2` rule (0.024 for G1_w; Fagerland & Sandvik 2009; Delacre, Lakens & Leys 2017). On the pooled values of a paired design G1 hides skewed differences: the sign test row needs the differences |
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

An experiment's `result.json` follows `templates/ab_result.v1.schema.json`: `hypothesis_result.v1` plus `family` (the primary
metric first, then the guardrails, each with `p` and the Holm-adjusted `p_adjusted`; `stat.multiplicity_applied` recomputes the
step-down; with no test on the primary its `p` and `p_adjusted` are null and Holm takes its p as 1), `multiplicity: holm`, and
the `prereg` echo. The estimate is treatment minus `control_arm`, whatever the profile's arm order (`stat.effect_orientation`
recomputes it from the rows); the memo names the direction with the arm names. For a one-sided test `p` is one-sided and `ci`
stays the two-sided 1 - alpha interval. A Cliff's delta of plus or minus 1 has no interval
(`ci: null`, `ci_not_estimable: separation`): a bootstrap interval collapses to a point there.

An experiment's `arms.counts` are rows with a non-null outcome, not assigned units: missing outcomes concentrated in one arm can
trip SRM when the loss is large; at alpha 0.001 a 4 % one-arm loss at 10,000 per arm does not, so the memo states the per-arm
count of rows with a missing metric next to the assigned counts. When `dq.unique_key` fails the rows are sessions.

## 3. Interpretation language

- Report the estimate first: "Conversion was 0.35 percentage points higher in B
  (risk difference +0.0035, 95 % CI −0.0007 to +0.0077)". Then the test.
- An interval that includes zero is "no evidence of a difference at this sample
  size", never "no difference"; quote the minimum detectable effect the design had.
- The primary effect of a mean comparison (`cont2`, `cont2_paired`) is the **mean difference** with the interval the test
  inverts, so the interval excludes 0 exactly when p < alpha. The standardized effect is a companion
  (`companion_effect`): Hedges' g*s for Welch's t (unpooled standardizer, Bonett 2008 interval; the pooled g's interval can
  exclude 0 beside a Welch p far above alpha when variances and sizes differ, Delacre et al. 2021) and g_av for the paired t.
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
  a sequential rule is not supported in v2 and needs an always-valid method, Johari et al. 2022).
- **Confusing the question.** A rank test does not test a mean difference; say which
  question was answered. Brunner–Munzel tests the relative effect P(X<Y) + ½P(X=Y)
  without assuming equal spreads, and Cliff's δ = 2·P(X<Y) + P(X=Y) − 1 mapped to
  that scale is its effect size (Brunner & Munzel 2000; Karch 2021). Mann–Whitney
  tests the same hypothesis only when the spreads are alike: its type I error was
  0.132 against Brunner–Munzel's 0.057 for N(0, 1) x 40 against N(0, 4) x 15
  (6,000 seeds, α 0.05; Fagerland & Sandvik 2009), so the table does not use it
  for a two-sample rank test.
- **Reviewed exception (M4b §13.13).** `contk_small_skew` still names
  Kruskal–Wallis: with small skewed groups the spreads usually differ, and then it
  answers a location question only under equal spreads. The report states that and
  shows the per-group spreads. A k-sample Brunner–Munzel or Welch ANOVA on ranks
  replaces it when M5 builds it; the methodologist's sign-off is pending.
- **Power after the fact.** Observed or post-hoc power is a function of the p-value
  and says nothing more (Hoenig & Heisey 2001). Report the minimum detectable effect
  at the achieved n, α and the pack `stats.power`'s target power instead.
- **SRM ignored.** `checks/srm.py` runs before any outcome comparison in an
  experiment; a failure gates to the owner (Fabijan et al. 2019).

## 5. References

Cochran 1954 · Newcombe 1998 (Stat Med 17:873 and 17:2635) · Agresti & Caffo 2000 ·
Welch 1947 · Delacre, Lakens & Leys 2017 · Delacre et al. 2019 (Welch ANOVA) ·
Zimmerman 2004 · Rasch, Kubinger & Moder 2011 · Fagerland & Sandvik 2009 ·
Hedges 1981 · Hedges & Olkin 1985 · Borenstein et al. 2009 · Lakens 2013 ·
Cliff 1993 · Mann & Whitney 1947 · Hodges & Lehmann 1963 · Holm 1979 ·
Games & Howell 1976 · Dunn 1964 · Cox 1972 · Grambsch & Therneau 1994 ·
Bonett 2008 (Psychol Methods 13:99) · Algina & Keselman 2003 · Fabijan et al. 2019 · Hoenig & Heisey 2001 · Karch 2021 · Brunner & Munzel 2000 · Kohavi, Tang & Xu 2020 · Johari, Koomen, Pekelis & Walsh 2022
(Operations Research 70:1806) · Wasserstein & Lazar 2016.
