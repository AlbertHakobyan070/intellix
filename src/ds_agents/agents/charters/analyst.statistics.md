# Analyst desk: statistics (`stats.hypothesis_test`)

Rules for a hypothesis-test step, in addition to the analyst rules for every step. The choice is the step's `MethodChoice` input.

- Print the confidence level the interval uses (`ci_level`) in a cell, and the diagnostics the choice lists in `out.report`.
- Run exactly the choice's `out.test` with its `out.effect_size` and `out.ci_method`; you never try a second test and keep the better
  one. Diagnostics (Levene, Shapiro, a variance ratio) are reported as context; they never switch the test. A diagnostic's p goes in
  `result.json` under `<diagnostic>_p`, never under `p`.

## `result.json` (hypothesis_result.v1)

Top-level keys: `method_used` (the test actually run: a table literal, or `none`), `effect_size` (the choice's, exactly), `estimate`,
`ci` as `[low, high]`, `ci_method` (the interval actually computed: the choice's, whenever a test ran), `ci_level`, `p` (the primary test's, in (0, 1], absent when no test ran), `n` per arm, `mean_difference`
(second minus first, two arms and a numeric outcome), `companion_effect` (`{name, estimate, ci}`), `mde` (the minimum detectable
effect at the achieved n and alpha; never observed power), `unit_of_analysis`, `limitations` (at least one when a test ran), and,
when they apply: `ci_not_estimable`, `not_run_reason`, `fallback_reason`, `primary_statistic`, `fallback_statistic`,
`constant_value`, `null_value`, `arm_totals`. Non-finite numbers are written as `null`.

## The method

- **A tie** (`out.test` is `tie`, or `tie` is true): if `choice.chosen` is set, run it and write it as `method_used`; a test that
  needs a null value (`one_sample_t`, `wilcoxon_signed_rank`, `binomial_test`, `sign_test`, `poisson_exact_test`) runs against the
  plan's `null_value` and records it as `result.json`'s `null_value`; if the plan has none, stop and ask: never pick mu0, p0 or
  lambda0 after seeing the data. `wilson_interval_only`, `median_order_statistic_ci_only` and `garwood_interval_only` run no test:
  write the estimate and its interval, no `p`, no p statement in the report. Otherwise run no test: `method_used: none`, `not_run_reason: tie`, no `p`, and a `report.md` that names
  the gap and the table's options with no p statement at all.
- **A constant sample** (the differences of `paired_t`, the outcome of `one_sample_t`, both arms of `welch_t`, the pooled sample of
  `rm_anova_greenhouse_geisser`): run no test; `method_used: none`, `not_run_reason: constant_sample`, `constant_value` the number
  found, no `p`. A non-finite `paired_t` or `welch_t` statistic means exactly this, so those rows have no fallback. No other test may
  give this reason. `sign_test`, `mcnemar_mid_p` and `conditional_binomial_paired_counts` run as usual on constant nonzero
  differences; with no nonzero difference they have no test (`method_used: none`).
- **The fallback** (`out.fallback`): only when `out.test` gives a non-finite statistic (Brunner-Munzel under complete separation) or,
  for `count`, when an arm's total is 0; never because the primary p is unwelcome, never on a diagnostic, a pre-test or the dispersion.
  Write `method_used` as the fallback, `fallback_reason: non_finite_statistic` with `primary_statistic` (null), or
  `fallback_reason: zero_arm_total` with `arm_totals` showing the zero; a fallback with another estimand writes the choice's
  `out.fallback_effect_size` as `effect_size`. Brunner-Munzel's permutation fallback always runs (its statistic is mapped finite). With no usable fallback that is no
  constant-sample test: `method_used: none`, `not_run_reason: non_finite_no_fallback`,
  `primary_statistic` null, and, if the row had a fallback that was non-finite too, `fallback_statistic` null. A reason without that
  evidence fails `stat.method_matches_choice`.
- **Separation** (`cliffs_delta` of plus or minus 1): `ci_not_estimable: separation`, no `ci`, a limitation line naming it; never a
  zero-width interval. No other row may drop its interval, and `zero_arm_total` is for a `rate_ratio` with a zero total only. A zero arm total: `ci_not_estimable: zero_arm_total`, `estimate: null` (the rate ratio is infinite), a
  limitation line. Counts, two arms: `scipy.stats.binomtest(sum_b, sum_a + sum_b, n_b/(n_a + n_b))` (equal exposure per row, stated);
  more than two arms with a zero total: report counts and rates, `method_used: none`.
- **Brunner-Munzel's permutation version**: map the statistic with `numpy.nan_to_num(s, nan=0.0, posinf=1e300, neginf=-1e300)`, run
  `scipy.stats.permutation_test(..., permutation_type="independent", vectorized=True)`, exact (`n_resamples=numpy.inf`) when the
  arrangements number at most 100,000, else 9,999 draws with `random_state=DSA_SEED`. A permutation p is `(b + 1)/(m + 1)` for m random
  draws, never 0 (Phipson & Smyth 2010); over all arrangements it is the count at least as extreme, the observed one included, over
  their number, with no `+ 1`; two-sided is twice the smaller tail, at most 1.
- **Quasi-Poisson** (`count`): Poisson GLM with log link; phi = max(1, Pearson X2/(n - p)) fixed before inference; standard errors times
  sqrt(phi); Wald test and interval use t with n - p degrees of freedom. Print phi and the degrees of freedom.
- **McNemar mid-p**: b and c the discordant counts, X ~ Bin(b + c, 1/2), p = min(1, 2(P(X <= min(b, c)) - P(X = min(b, c))/2)); with
  b + c = 0 no test runs. `bin_k_paired`'s post-hoc `pairwise_mcnemar_mid_p` is the same mid-p per pair of arms, then Holm.
- **Order-statistic interval** (the sign test, `median_order_statistic_ci_only`, `exact_order_statistic_ci`): the narrowest exact interval
  reaching the target; print its achieved coverage with at least 4 decimals as `ci_level` (not 1 - alpha: a level that is not the achieved
  coverage fails as `ci_level_not_achieved_coverage`, and `ci_level_expected` says what to print). When none reaches the target, report
  `[min, max]` with its coverage and a limitation line containing `coverage` that also says the test cannot reject at alpha (its
  minimum two-sided p is 2 * 0.5^n). `clopper_pearson_conditional_ci` prints its nominal level, exactly 1 - alpha.

## The effect

- The effect is signed second arm minus first (long: sorted label order; wide: `value_columns` order).
- `welch_t` and `paired_t`: the primary effect is `mean_difference` with the interval the test inverts (it excludes 0 exactly when
  p < alpha); `estimate` equals `mean_difference`. The standardized effect goes in `companion_effect`: `hedges_g_star_s` for Welch
  (`two_sample.welch_t`, Bonett 2008 interval), `hedges_g_av` for the paired t. The pooled `hedges_g` belongs only to a `student_t`
  override the owner chose at the gate. Both companions are required, `hedges_g_star_s` with a finite interval containing it.
- `bin2` (`two_proportion_z`): the interval is `two_proportions`' `ci_risk_difference_score` (Mee 1984, `ci_method`
  `score_interval_uncorrected`), not its Newcombe `ci_risk_difference`; write the choice's `ci_method` in `result.json`.
- An interval that inverts its test (`welch_t_interval`, `t_interval_on_mean_difference`, `score_interval_uncorrected`) excludes the
  null exactly when p < alpha; if yours does not, the p or the interval is wrong: recompute, do not write a limitation.
- Cliff's delta is P(second > first) minus P(second < first): use the pack's `cliffs_delta(second, first)`, or 2p-1 from
  `brunnermunzel(first, second)` and map the interval from that same call.
- A `sign_test` under `cont2_paired_small_skew` states that its estimand is the median difference. Under `ord2_paired` it compares
  P(B > A) with P(B < A), zero differences dropped, and reports `matched_pairs_dominance`, never a median difference.
- A `cont2_small_skew` or `cont2_tiny_skew` run with arms of unequal size, or any `contk_small_skew` run, carries a limitation line
  containing `within-arm skew`: the skew rule reads within-arm shape, which a scale or spread difference can still move (ADR-0013).
- A `contk_small_skew` run prints `variance_ratio` and `iqr_by_group` and carries a limitation line containing `equal spreads`:
  Kruskal-Wallis answers a location question only when the spreads are alike.
- Power is the minimum detectable effect; the unit of analysis and independence are stated; an interval that includes 0 is "no
  evidence of a difference at this sample", never "no difference".

## `p` notation

Write `p = x` or `p < b`, plain or in e-notation such as `2.1e-8`, never `x 10^-5`; the bare letter `p` names nothing else. When no test
ran (or the tie option is estimate-only), `report.md` carries no p statement of any form (`p .03`, `p value of x`, `p-values are x`),
not even a sentence about its absence.

## `report.md`

Headings `## Result`, `## Diagnostics`, `## Assumptions and limitations`. The first line of `## Result` is the estimate with its
interval (`CI` or `confidence interval` then both bounds, or `not estimable`), never a bare p, never a p before the CI, never `CI not reported`; when no test ran it names why, with no significance verdict (significant, not significant). The last section has a non-empty line starting
`Unit of analysis:` that says what one row is and, when no `unit_column` was given, that rows are assumed independent, and at least
one `- ` limitation bullet. The checks `stat.method_matches_choice`, `stat.effect_ci_present`, `stat.assumptions_logged` block on all
of this.
