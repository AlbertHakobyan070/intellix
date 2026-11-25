---
name: stats.power
version: 1.2.0
description: State a finished analysis's power as the minimum detectable effect at the achieved n and alpha, never as observed or post-hoc power; size a planned test from the MDE the owner cares about.
provides:
  tables: [tables/mde_method.csv]
  checks: [checks/power.py]
  rubrics: [rubrics/power.v1.md]
  templates: [templates/mde_statement.md]
loads_for: [stats.hypothesis_test, stats.ab_test]
desk: analyst.statistics
---

# stats.power

Built with the first cookbook that needs it (`stats.hypothesis_test`), which needs only the first procedure. The sample-size
procedure is `stats.ab_test`'s `design` step; its formulas are in `stats.experiment_design`, and `stat.power_recomputed` recomputes the spec's n from them.

## 1. The MDE at the achieved n (a finished analysis)

The question a null or weak result must be read against is "what effect could this sample have seen?", not "how likely was
this result?". Answer it with the **minimum detectable effect**: the smallest true effect the achieved n detects with the
target power at the planned alpha (two-sided). The target power is the pre-registration's locked `target_power` (the
`target_power` param of `stats.hypothesis_test`, the `power` param of `stats.ab_test`); pass it as `power=` to the `mde_*`
function and write it as `mde.power`.

`tables/mde_method.csv` maps the chosen test (`method.test`, and for one row the selector's `method.rule_id`) to the function, its scale, whether it is an approximation and its inputs; the rows, in words:

| The test the table chose | Function (`checks/power.py`) | Scale of the MDE |
|---|---|---|
| `welch_t`, `student_t` | `mde_two_sample_t(n1, n2)` | pooled-SD units (Cohen's d); multiply by the pooled SD from the analysis for the raw scale |
| `paired_t` | `mde_paired_t(n_pairs)` | SD units of the within-pair differences |
| `brunner_munzel`, `mann_whitney_u`, `wilcoxon_signed_rank` | the t function with `rank_based=True` | SD units, an **approximation**: the t MDE over sqrt(3/pi), the Pitman efficiency under normality (Lehmann 1975); say so |
| `sign_test` under rule `ord2_paired` (first row) | none: write `mde.approximation: "not computed for sign_test"`; an SD-unit MDE of ordinal codes is the interval treatment (Agresti 2010) | - |
| `sign_test` otherwise | `mde_paired_t(n_pairs, rank_based=True)` and a sentence: the sign test is less efficient (2/pi), so the true MDE is larger | SD units, lower bound |
| `two_proportion_z`, `fisher_exact` | `mde_two_proportions(n1, n2, p0=...)` with the baseline rate from the plan's pre-registration (`mde_baseline_rate`; `stats.hypothesis_test` pins it to the pooled rate) | risk difference |
| `quasi_poisson_glm`, `poisson_exact_test` | `mde_rate_ratio(total1, total2)` with each arm's summed count | rate ratio; overdispersion widens it |
| anything else (k > 2 arms, paired binary, ordinal dominance) | do not invent one: write `mde.value: null` with `mde.approximation: "not computed for <test>"` and the reason; `stat.power_reported` accepts exactly that | - |

Write the result under `result.json["mde"]` as `{value, scale, alpha, power, n, approximation?}` and quote it in `report.md`
beside the interval: "The sample could detect an effect of 0.8 SD with 80 % power at alpha 0.05, so an effect smaller than that is
not excluded."

## 2. What never to write

- **Observed, achieved or post-hoc power.** It is a monotone function of the p-value, so a non-significant result always has
  low "observed power" and the number adds no information (Hoenig & Heisey 2001; Goodman & Berlin 1994). `stat.power_reported`
  also requires `mde.alpha` to equal the plan's alpha (divided by m, the length of `result.family`, when the result carries a
  family under Holm: the primary's threshold) and `mde.power` to equal the locked `target_power`, and fails a result carrying `observed_power`, `post_hoc_power`, `posthoc_power` or `achieved_power`.
- **"Adequately powered" without the effect it was powered for.** Power belongs to an effect size; state both.
- **An MDE computed from the estimate.** Use the pre-registered or the owner's smallest effect of interest where one exists,
  else the MDE at the target power; never the observed effect.

## 3. Interpretation language

- "The design could detect a difference of 0.9 SD at 80 % power. An interval that includes zero therefore does not exclude a
  difference smaller than that."
- Never "the study had low power" as an excuse for a result, and never "the study was powered" as a verdict on it.

## 4. References

Hoenig & Heisey 2001 (Am Stat 55:19) · Goodman & Berlin 1994 (Ann Intern Med 121:200) · Cohen 1988 *Statistical Power Analysis
for the Behavioral Sciences* 2nd ed. · Lehmann 1975 *Nonparametrics* (Pitman efficiency) · Hodges & Lehmann 1956 (Ann Math Stat
27:324) · Kohavi, Tang & Xu 2020 *Trustworthy Online Controlled Experiments* ch. 17.
