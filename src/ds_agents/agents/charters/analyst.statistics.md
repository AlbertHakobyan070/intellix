# Analyst desk: statistics (`stats.hypothesis_test`)

Rules for a hypothesis-test step, in addition to the analyst rules for every step. The choice is the step's `MethodChoice` input; in `stats.hypothesis_test` its `out.test` is the `family` under
`# Pre-registration`. Read `selected`, `tie` and `chosen` in the cell and branch on them there.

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
  for `count` with two arms, when an arm's total is 0; never because the primary p is unwelcome, never on a diagnostic, a pre-test or the dispersion.
  Write `method_used` as the fallback, `fallback_reason: non_finite_statistic` with `primary_statistic` (null), or
  `fallback_reason: zero_arm_total` with `arm_totals` showing the zero; a fallback with another estimand writes the choice's
  `out.fallback_effect_size` as `effect_size`. Brunner-Munzel's permutation fallback always runs (its statistic is mapped finite). When `out.test` is itself
  `brunner_munzel_studentized_permutation`, it is the test, not a fallback: `method_used` names it, no `fallback_reason`, and
  complete separation still gives its p. With no usable fallback that is no
  constant-sample test: `method_used: none`, `not_run_reason: non_finite_no_fallback`,
  `primary_statistic` null, and, if the row had a fallback that was non-finite too, `fallback_statistic` null. A reason without that
  evidence fails `stat.method_matches_choice`.
- **Separation** (`cliffs_delta` of plus or minus 1): `ci_not_estimable: separation`, no `ci`, a limitation line naming it; never a
  zero-width interval. No other row may drop its interval, and `zero_arm_total` is for a `rate_ratio` with a zero total only. A zero arm total: `ci_not_estimable: zero_arm_total`, `estimate: null` (the rate ratio is infinite), a
  limitation line. Counts, two arms: `scipy.stats.binomtest(sum_b, sum_a + sum_b, n_b/(n_a + n_b))` (equal exposure per row, stated);
  more than two arms with a zero total (`count`, `countk_paired`): fit nothing, report counts and rates per arm, `method_used:
  none`, `not_run_reason: non_finite_no_fallback`, `primary_statistic: null` (the zero arm's coefficient has no root),
  `fallback_statistic: null` when the row names a fallback (it is for two arms), and `arm_totals`.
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
- `bin2` (`two_proportion_z`): the interval is Mee's score interval (below; `ci_method` `score_interval_uncorrected`, the pack's
  `ci_risk_difference_score`), not Newcombe's; write the choice's `ci_method` in `result.json`.
- An interval that inverts its test (`welch_t_interval`, `t_interval_on_mean_difference`, `score_interval_uncorrected`) excludes the
  null exactly when p < alpha; if yours does not, the p or the interval is wrong: recompute, do not write a limitation.
- Cliff's delta is P(second > first) minus P(second < first). The pack's functions are the reference the checks apply, not code
  you can import, so the cell computes these three (x the first arm, y the second, sizes n1 and n2):
  - **`brunner_munzel_ci_for_delta`:** R the midranks of x and y pooled, r the midranks within each arm; p = (mean R_y - mean
    R_x)/(n1 + n2) + 1/2; S_x = sum((R_x - r_x - mean R_x + mean r_x)^2)/(n1 - 1), S_y likewise; SE = sqrt(n1 S_x + n2 S_y)/(n1 n2);
    df = (n1 S_x + n2 S_y)^2/((n1 S_x)^2/(n1 - 1) + (n2 S_y)^2/(n2 - 1)); the interval p +- t(1 - alpha/2, df) SE, clipped to
    [0, 1]; delta = 2p - 1 and its interval 2 lo - 1, 2 hi - 1. (p - 1/2)/SE is `scipy.stats.brunnermunzel(x, y)`'s statistic.
  - **`score_interval_uncorrected` (Mee):** d = p_y - p_x; the interval is every d0 with |(d - d0)/sqrt(q_x(1 - q_x)/n1 +
    q_y(1 - q_y)/n2)| <= z(1 - alpha/2), where (q_x, q_y = q_x + d0) maximise the two binomial likelihoods under that constraint
    (`scipy.optimize.minimize_scalar`, bounded); find each end with `scipy.optimize.brentq` (an end that does not cross is -1 or 1).
  - **`hedges_g_star_s` (Bonett 2008):** s2 = (v_x + v_y)/2, d* = (mean y - mean x)/sqrt(s2), V = d*^2 (v_x^2/(n1 - 1) + v_y^2/(n2 -
    1))/(8 s2^2) + (v_x/(n1 - 1) + v_y/(n2 - 1))/s2; J = exp(lgamma(m/2) - log(m/2)/2 - lgamma((m - 1)/2)) at m the Welch df;
    g = J d* with the interval J (d* +- z(1 - alpha/2) sqrt(V)).
- k arms (N rows, n_j per arm; paired: s subjects x k columns, no empty cell). The cell computes:
  - **`omega_squared`:** F = `scipy.stats.f_oneway(*arms, equal_var=False)` (Welch); omega2 = (k - 1)(F - 1)/((k - 1)(F - 1) + N),
    not clipped at 0; N, never Welch's df2 (Kirk 1996; it is Hays' omega squared at the classic F).
  - **`epsilon_squared`:** H/(N - 1), H the tie-corrected `scipy.stats.kruskal(*arms)` statistic (Tomczak & Tomczak 2014).
  - **`partial_eta_squared`:** m_j, r_i, m the column, row, grand means; ss_c = s sum (m_j - m)^2, ss_e = sum (y_ij - r_i - m_j +
    m)^2; eta2_p = ss_c/(ss_c + ss_e), F = (ss_c/(k - 1))/(ss_e/((k - 1)(s - 1))); C orthonormal contrasts (k x (k - 1)), M = C'
    cov(y) C, e = tr(M)^2/((k - 1) tr(M M)), p = `scipy.stats.f.sf(F, e(k - 1), e(k - 1)(s - 1))`; the correction leaves eta2_p
    unchanged.
  - **`kendalls_w`:** chi2/(s(k - 1)), chi2 the tie-corrected `scipy.stats.friedmanchisquare(*columns)` statistic.
  - **`cramers_v`:** p0 the pooled rate; V = sqrt(sum_j (x_j - n_j p0)^2/(n_j p0 (1 - p0))/N) (by hand: `chi2_contingency` raises
    on a resample with one outcome).
  - **`bootstrap_percentile`:** `scipy.stats.bootstrap(data, stat, method="percentile", n_resamples=9999, vectorized=False,
    rng=DSA_RNG)` on the k arms (`paired=False`: within each arm) or the k columns (`paired=True`: whole subjects); d its
    `bootstrap_distribution` without non-finite draws (any dropped: a limitation line containing `degenerate resamples`); ci =
    `numpy.quantile(d, [alpha/2, 1 - alpha/2])`. epsilon2, eta2_p, W and V are >= 0 and biased up: their interval almost never holds 0, even under the null; it sizes the
    effect, the p tests it.
- A `sign_test` under `cont2_paired_small_skew` states that its estimand is the median difference. Under `ord2_paired` it compares
  P(B > A) with P(B < A), zero differences dropped, and reports `matched_pairs_dominance`, never a median difference.
- A `cont2_small_skew` or `cont2_tiny_skew` run with arms of unequal size, or any `contk_small_skew` run, carries a limitation line
  containing `within-arm skew`: the skew rule reads within-arm shape, which a scale or spread difference can still move (ADR-0013).
- A `contk_small_skew` run prints `variance_ratio` and `iqr_by_group` and carries a limitation line containing `equal spreads`:
  Kruskal-Wallis answers a location question only when the spreads are alike.
- **The t-based MDE** (`mde_two_sample_t`, `mde_paired_t`): c = `t.ppf(1 - alpha/2, df)`, power(d) = `nct.sf(c, df, d*sqrt(m)) +
  nct.cdf(-c, df, d*sqrt(m))` with a nan `nct.cdf` counted as 0 (scipy returns nan deep in that tail); the MDE solves power(d) =
  the plan's target power (0.8 unless it says otherwise) by `brentq` on [1e-9, 50]. Two arms: m = n1 n2/(n1 + n2), df = n1 + n2 -
  2; paired: m = pairs, df = pairs - 1; a rank test (`rank_based`) divides it by sqrt(3/pi).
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

## Interval level and sidedness

- The level before `CI` traces to `ci_level` and needs no anchor.
- `sided` is the hypothesis's own, from `PREREG`. `one_greater`: H1 puts the effect (second minus first; with a control arm,
  named in H1's claim, the control is first; with one arm, the estimate minus `null_value`) above the null; `one_less`: below.
- scipy's two-sample tests (`ttest_ind`, `ttest_rel`, `wilcoxon`, `mannwhitneyu`, `brunnermunzel`) compare the first argument
  with the second: called with x first, `one_greater` is `alternative='less'` and `one_less` is `alternative='greater'`. With
  `ttest_1samp`, or a `binomtest` count or a statistic you compute that grows with the effect, `one_greater` is
  `alternative='greater'` (the upper tail). `p` is then the one-sided p; a p above 0.5 with the estimate on H1's side means the
  direction is reversed. `sided: two` is unchanged. A test with no direction (k arms, chi-square) cannot be one-sided: call
  `prereg.deviate` for `hypotheses.<id>.sided` before the cell.
- The interval stays two-sided at 1 - alpha, from a two-sided call (a one-sided call's interval has an infinite bound); the MDE
  keeps its two-sided c; a limitation line says both.
- With a one-sided H1, neither the sentences that an interval excludes the null exactly when p < alpha nor the reading of an
  interval that includes 0 apply: the one-sided p against alpha decides, and the report calls p one-sided.
