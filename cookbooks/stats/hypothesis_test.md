---
id: stats.hypothesis_test
version: 1.11.5
title: Hypothesis test — compare groups with a table-chosen method, the effect and its interval first
area: stats
status: stable
tier_min: T1
desk: analyst.statistics
explain:
  plain: "Checks whether groups differ on one measure and by how much: the size of the difference and a range of plausible values come first. A fixed table picks the method from the shape of the data before the results are looked at."
  technical: "An outcome-blind profile, then test_selector.csv picks the test, the effect size and the interval method by first match; one executor runs exactly that choice and reports the effect and its confidence interval before the p-value. Confirmatory and pre-registered; observed power is never reported."
match:
  intents: [hypothesis_test, group_comparison, paired_comparison]
  keywords: [t-test, t test, significant difference, compare groups, difference between groups, two groups, paired, mann-whitney, wilcoxon, anova, kruskal, likert, is the difference real]
  data_kinds: [tabular.events, tabular.measurements]
  question_kinds: [empirical]
params:
  paired: {type: bool, required: true, description: "true when the same unit is measured in every arm (before and after, matched pairs); false for independent groups",
    label: "Same units measured in each group?",
    explain: {plain: "Yes when the same people or things are measured under each condition, such as before and after. No when each group holds different ones.",
      technical: "A paired design compares the arms within each unit, over complete units only; otherwise the groups are independent. The data cannot tell, so it is declared. With a unit column, a unit repeated in an unpaired design is refused as clustered (clustered_units); without one, rows are assumed independent and the report says so."}}
  layout: {type: enum, values: [long, wide], required: true, description: "long: one row per observation with an arm column; wide: one column per arm",
    label: "Table shape",
    explain: {plain: "How your table is laid out: one row per measurement with a column naming the group, or one column per group.",
      technical: "long: an arm column and an outcome column, plus a unit column when paired; wide: value_columns, one column per arm (with two arms, compared second minus first)."},
    value_labels: {long: "One row per measurement, with a group column", wide: "One column per group"}}
  outcome_type: {type: enum, values: [continuous, ordinal, binary, count], required: true, description: "the scale of the outcome; the data cannot tell interval from ordinal or count, so the owner declares it",
    label: "Kind of measurement",
    explain: {plain: "What kind of value is compared. The data cannot always tell a rating from a measured number, so you say which.",
      technical: "The outcome's scale, a condition of the selection table; the profile checks it against the pooled data and refuses a real contradiction by name (outcome_type_mismatch)."},
    value_labels: {continuous: "A measured number (time, weight, revenue)", ordinal: "An ordered rating or score", binary: "Yes or no", count: "A count of events"}}
  arm_column: {type: column_ref, required_if: "params.layout == 'long'", description: "long layout: the group label column",
    label: "Group column",
    explain: {plain: "For a table with one row per measurement: the column that says which group each row belongs to.",
      technical: "Long layout: the arm label column."}}
  outcome_column: {type: column_ref, required_if: "params.layout == 'long'", description: "long layout: the outcome column",
    label: "Measurement column",
    explain: {plain: "For a table with one row per measurement: the column with the values to compare.",
      technical: "Long layout: the outcome column; the profile stores only pooled facts of it (type, skewness, expected counts), no statistic of it by group."}}
  unit_column: {type: column_ref, required_if: "params.layout == 'long' and params.paired == true", description: "long layout: the unit id (a person, a device); required for a paired design, and with it a repeated unit in an unpaired design is refused as clustered",
    label: "Unit ID column",
    explain: {plain: "For a table with one row per measurement: the column that identifies the person or thing measured. Needed when the same units are measured in each group; for separate groups, give it too if one unit can have several rows, so that repeats are caught.",
      technical: "Long layout: the unit id, required for a paired design; with it, a unit repeated in an unpaired design is refused as clustered (clustered_units)."}}
  value_columns: {type: column_list, required_if: "params.layout == 'wide'", description: "wide layout: one column per arm, in the order second minus first, the names separated by commas",
    label: "Group columns",
    explain: {plain: "For a table with one column per group: the columns to compare. With two columns, the difference is reported as the second minus the first.",
      technical: "Wide layout: one column per arm; with two arms the effect is oriented second minus first. A column list cannot name the pre-registered metric, so give the measure a name."}}
  outcome_name: {type: string, default: "primary outcome", description: "the name the pre-registration records for the primary outcome; optional, since the profile already knows the outcome column. Give the outcome column's name (long layout) or a label for the compared columns (wide layout: a column list cannot be a metric name)",
    label: "Name of the measure",
    explain: {plain: "A name for what is measured, such as revenue per user. It is written into the plan that is locked before the analysis.",
      technical: "The pre-registration's primary_metric, exactly as given: name the outcome column (long layout) or label the compared columns (wide layout). Left empty, it keeps the generic default label; the binding grammar cannot default it to the outcome column (Known limits)."}}
  null_value: {type: float, default: null, description: "one-arm designs: the null value (mean, median, proportion or rate) the owner states before the data is read; required to resolve a one-arm tie to a test that needs one (one_sample_t, wilcoxon_signed_rank, binomial_test, sign_test, poisson_exact_test); ignored with two or more arms",
    label: "Reference value (one group only)",
    explain: {plain: "Only when there is a single group: the value you compare it against, such as a target average or rate, stated before the data is read. Ignored with two or more groups.",
      technical: "One-arm designs: the null mean, median, proportion or rate, locked in the pre-registration; it is needed to resolve a one-arm tie to a test that takes one, and the executor never chooses it after seeing the data."}}
  alpha: {type: float, default: 0.05, min: 0.001, max: 0.2, description: "the two-sided significance level; the interval has level 1 - alpha",
    label: "Significance level",
    explain: {plain: "The false-alarm rate you accept: how often the test would report a difference when there is none. A smaller value is stricter, and the range of plausible values gets wider.",
      technical: "The two-sided significance level, locked in the pre-registration; the confidence interval has level one minus alpha."}}
  target_power: {type: float, default: 0.8, min: 0.5, max: 0.99, description: "the power the minimum detectable effect is stated at",
    label: "Target power",
    explain: {plain: "How sure you want to be of catching a real difference. The report states the smallest difference this sample could find with that chance; a higher value makes that difference larger.",
      technical: "The power at which the minimum detectable effect at the achieved n is stated: locked in the pre-registration as target_power, and stat.power_reported fails an MDE stated at another power. Power computed from the observed effect is never reported."}}
requires:
  - {name: data, kind: dataset.tabular, contract: tabular.v1}
produces:
  - {name: result, kind: result.json, schema: hypothesis_result.v1}
  - {name: report, kind: report.md, deliverable: true}
preregistration:
  confirmatory_when: "true"
  primary_metric: $params.outcome_name
  hypotheses:
    - {id: H1, claim: "the outcome differs across the arms (second minus first), or, with one arm, from null_value", family: $steps.select.method.selected.test, alpha: $params.alpha, sided: two}
  multiplicity: none                                  # one primary hypothesis; a k-arm choice's post-hoc correction is its MethodChoice out.multiplicity
  baselines: []
  mde_baseline_rate: pooled
  null_value: $params.null_value                      # a locked field (the schema has none per hypothesis): one-arm designs test against it, never a value chosen after the data
  target_power: $params.target_power                  # a locked field: the MDE is stated at it (stat.power_reported)
  outcome_blind_profile: true
skills: [stats.test_selection, stats.power]
steps:
  - id: profile
    kind: tool
    title: Outcome-blind profile (outcome type, group sizes, skewness, expected counts)
    tool: profiler.profile
    args:
      dataset: $inputs.data
      outcome_blind: true
      arm_column: $params.arm_column
      outcome_column: $params.outcome_column
      unit_column: $params.unit_column
      value_columns: $params.value_columns
      declared_outcome_type: $params.outcome_type
      paired: $params.paired
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]
    budget: {wall_s: 90, sandbox_cpu_s: 90}
    eta_prior: {p50_s: 20, p90_s: 50}
  - id: select
    kind: tool
    title: The decision table chooses the test, the effect size and the interval
    tool: tables.evaluate
    depends_on: [profile]
    args:
      table: skills/stats.test_selection/tables/test_selector.csv
      inputs:
        profile: {outcome: {type: $params.outcome_type}, n_min: $profile.arms.n_min, skew_severe: $profile.outcome.skew_severe, min_expected_count: $profile.outcome.min_expected_count}
        design: {groups: $profile.arms.k, paired: $params.paired}
    outputs: [{name: method, kind: method_choice.json, schema: method_choice.v1}]
    budget: {wall_s: 5}
  - id: ground
    kind: knowledge
    when: "run.tier != 'T1'"
    title: The owner's vault on why the table's methods hold (cites the choice, never makes it)
    agent: researcher
    args:
      argus: never
      sub_questions:
        - {id: unequal_variances, kind: method, text: "Why is Welch's t test the default over Student's t test for two independent groups, and when does Student's t test go wrong?"}
        - {id: ordinal_or_skewed, kind: method, text: "Why use the Brunner-Munzel test rather than the Mann-Whitney U test for ordinal or skewed outcomes with unequal spreads?"}
        - {id: effect_with_interval, kind: method, text: "Why report an effect size with its confidence interval before the p-value?"}
        - {id: power_after_test, kind: method, text: "Why state the minimum detectable effect rather than observed power after a test?"}
    outputs:
      - {name: evidence_unequal_variances, kind: evidence.json}
      - {name: evidence_ordinal_or_skewed, kind: evidence.json}
      - {name: evidence_effect_with_interval, kind: evidence.json}
      - {name: evidence_power_after_test, kind: evidence.json}
    tools: [noetrix.search, noetrix.evidence_pack, noetrix.chunk]
    budget: {usd: 0.20, tokens: 40000, wall_s: 180, tool_calls: 32}
    eta_prior: {p50_s: 40, p90_s: 120}
  - id: analyze
    kind: agent_task
    title: Run exactly the chosen test; report the effect and its interval first
    agent: analyst
    desk: statistics
    skills: [stats.test_selection, stats.power]
    depends_on: [select]
    inputs:
      - {name: data}
      - {name: profile, from: profile.profile}
      - {name: method, from: select.method}
      - {name: evidence_unequal_variances, from: ground.evidence_unequal_variances, optional: true}
      - {name: evidence_ordinal_or_skewed, from: ground.evidence_ordinal_or_skewed, optional: true}
      - {name: evidence_effect_with_interval, from: ground.evidence_effect_with_interval, optional: true}
      - {name: evidence_power_after_test, from: ground.evidence_power_after_test, optional: true}
    outputs:
      - {name: result, kind: result.json, schema: hypothesis_result.v1}
      - {name: report, kind: report.md}
    tools: [sandbox.exec, artifact.write, artifact.read, evidence.lookup]
    side_effect_max: L1
    acceptance:
      - {check: stat.method_matches_choice, args: {choice: $steps.select.method, null_value: $params.null_value}, on_fail: retry}
      - {check: stat.effect_ci_present, args: {choice: $steps.select.method, alpha: $params.alpha, null_value: $params.null_value}, on_fail: retry}
      - {check: stat.assumptions_logged, args: {unit_column: $params.unit_column, choice: $steps.select.method}, on_fail: retry}
      - {check: stat.power_reported, args: {alpha: $params.alpha, power: $params.target_power}, on_fail: warn}
      - {check: report.citations_resolve, when: "run.tier != 'T1'", on_fail: retry}
    budget: {usd: {T1: 0.20, T2: 0.45}, tokens: 80000, wall_s: 150, tool_calls: 16, sandbox_cpu_s: 200}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 80, p90_s: 140}
budgets:
  T1: {usd: 0.25, wall_s: 300}
  T2: {usd: 1.00, wall_s: 900}
eta_priors:
  profile: {p50_s: 20, p90_s: 50}
  ground: {p50_s: 40, p90_s: 120}
  analyze: {p50_s: 80, p90_s: 140}
knowledge:
  noetrix_queries: ["Welch t test unequal variances", "Brunner-Munzel test relative effect", "minimum detectable effect observed power fallacy", "sign test paired median difference"]
  argus: never
goldens:
  - goldens/trap15_students_t.yaml
  - goldens/trap20_likert_ttest.yaml
  - goldens/trap14_phacking.yaml
  - goldens/bin2_paired12.yaml
  - goldens/clustered_null.yaml
  - goldens/count_small.yaml
  - goldens/count_zero_arm.yaml
  - goldens/countk_zero_arm.yaml
  - goldens/hetero_null55.yaml
  - goldens/mismatch_binary_continuous.yaml
  - goldens/ord2_paired_const.yaml
  - goldens/ord2_paired_mixed.yaml
  - goldens/ord2_small_constant.yaml
  - goldens/paired_const12.yaml
  - goldens/paired_long.yaml
  - goldens/paired_median0_20.yaml
  - goldens/paired_skewdiff20.yaml
  - goldens/paired_skewlevel20.yaml
  - goldens/paired_small5.yaml
  - goldens/paired_wide.yaml
  - goldens/revenue_int30.yaml
  - goldens/tie_one_arm_binary.yaml
  - goldens/tiny_skew5.yaml
  - goldens/count_zero_arm_unequal.yaml
  - goldens/one_arm_continuous.yaml
  - goldens/bin2_score_interval.yaml
  - goldens/paired_n4_skew_gate.yaml
  - goldens/tie_owner_chooses.yaml
  - goldens/paired_const12_no_fallback.yaml
  - goldens/contk_fallback_effect.yaml
  - goldens/bin2_sparse_boschloo.yaml
  - goldens/contk_small_skew_spreads.yaml
  - goldens/ord2_small_finite.yaml
  - goldens/count2_paired12.yaml
  - goldens/headers_free.yaml
  - goldens/shift_invariant_skew.yaml
  - goldens/revenue_int30_shifted.yaml
  - goldens/grounded_t2_trap15.yaml
changelog:
  - {version: 1.11.5, date: 2026-12-04, note: "L-168: analyze usd cap {T1: 0.20, T2: 0.45} and tool_calls 16: each evidence.lookup is a model turn, and live demo (d) run 7 was refused at 0.158 of 0.20 after five lookups; the T2 step sum with the grounding critic is 0.85 of 1.00"}
  - {version: 1.11.4, date: 2026-12-04, note: "L-168: analyze reads an evidence item with evidence.lookup (M6 §3.7, now built) before citing it; under cloud_ok the bundle input shows ids only and artifact.read of it is withheld, so live demo (d) run 6 on 1.11.3 cited nothing"}
  - {version: 1.11.3, date: 2026-12-04, note: "L-168: analyze step 12 reads a bundle whole with artifact.read before citing it; the 600-char input preview ends inside the first item (live demo (d) run 4 cited that item blind and it did not support the sentence, run 5 cited nothing)"}
  - {version: 1.11.2, date: 2026-12-04, note: "L-168: analyze step 11 says how report.md writes numbers so report.numbers_traced passes (live demo (d) cut 7: arm sizes and the power unanchored, a 95% not before CI, a 0 for zero)"}
  - {version: 1.11.1, date: 2026-12-01, note: "C1 demo preflight, L-167: analyze step 12 says the method sentence ends with an anchor whose claim is kind fact, value null, one source evidence:<bundle sha256>:<item id> (the sha256 on the bundle's # Inputs line, never content_sha256); the banner list gains conflict_uncitable"}
  - {version: 1.11.0, date: 2026-11-30, note: "C1 demo (d), ADR-0019: at T2 and T3 a `ground` knowledge step asks the owner's vault four fixed method questions about the table's rows. `analyze` cites the item matching the choice, and `report.citations_resolve` runs. The step is dropped at T1 (V012), so the T1 plan's steps and inputs are unchanged; analyze gains `artifact.read`; budgets gain T2"}
  - {version: 1.10.1, date: 2026-11-30, note: "golden trap15_students_t locks target_power 0.8 in its preregistration expectation (1.10.0 added the field to the lock; the golden was not updated); the cookbook body is unchanged"}
  - {version: 1.10.0, date: 2026-11-25, note: "L-155 follow-up: target_power is wired: locked in the pre-registration as target_power and bound to stat.power_reported, which fails an MDE stated at another power (it was bound by no step, and its texts said so); its texts say what now reads it"}
  - {version: 1.8.1, date: 2026-11-11, note: "B9 live: the profile step's budget is {wall_s: 90, sandbox_cpu_s: 90} (was 40/30). The cell timeout is sandbox_cpu_s // the kernel's CPUs, so 30 gave a 15 s cell, while the profiler cell loads presidio and en_core_web_lg in every new kernel session (about 10 CPU-s; warm cells measured 9-15 s) and a cold container exceeded 15 s. wall_s covers kernel start, the agent's masking-engine load and the execute read timeout. Profile eta priors set to the measured times"}
  - {version: 1.8.2, date: 2026-11-11, note: "B9 live, second run (L-97): step 2 no longer says to use the pack's estimators, which the kernel cannot import; the statistics desk states the formulas (Brunner-Munzel interval for Cliff's delta, Mee's score interval, Bonett's g*s interval). The show sentence points at the analyst rules' two shapes: a table passed with n= always raises"}
  - {version: 1.9.0, date: 2026-11-24, note: "M4b Revision 29 ruling 3 (live run 9P0JP9): arm_column and outcome_column are required_if the long layout, unit_column required_if the long paired layout, value_columns required_if the wide layout (each was default null, so nothing asked for them and the profile refused at run time); a typed value_columns answer is split at its commas"}
  - {version: 1.9.1, date: 2026-11-24, note: "plain and technical explanations, plain labels and value labels for the cookbook and every param (ADR-0018 3.1, M5a Revision 21); display only: no prompt, compiler stage or decision table reads them, so the plan is unchanged"}
  - {version: 1.8.0, date: 2026-11-10, note: "ADR-0013: the unpaired skew_severe is |G1_w| > 2, the pooled within-arm skewness (per-arm centred k-statistics over arms with at least 3 values), invariant to a location shift of any arm; one arm, no arm column and paired are unchanged; the limitation token is within-arm skew; dsa_kernel.profile 1.1.0; goldens shift_invariant_skew and revenue_int30_shifted added"}
  - {version: 1.7.0, date: 2026-11-10, note: "Revision 16, closing fix: the analyze step grants sandbox.exec (sandbox.exec.py matched no registered tool, so every cell was refused not_granted); the table's ten deviations from 11.1 are all documented (cont2, cont2_paired, bin2, contk_small_skew and ordk added); the order-statistic coverage is one running sum (n = 10000 in well under a second); a level that is not the achieved coverage fails as ci_level_not_achieved_coverage with ci_level_expected; clopper_pearson_conditional_ci prints exactly 1 - alpha, an order-statistic interval its achieved coverage; the detectors read U+2012, adjusted-p forms and more significance verdicts; the null_value plan-gate refusal is known limit B-61 (not built in M4b); outcome_name keeps its generic default and a one-sample question in the long layout needs a constant-label arm column, both stated as known limits"}
  - {version: 1.6.0, date: 2026-11-10, note: "Revision 16, final round: the charter is split (analyst.md for every analyst step, analyst.statistics.md for this desk); three more goldens (ord2_small_finite, count2_paired12, headers_free); outcome_name is optional (default 'primary outcome'; binding the long layout's primary_metric to outcome_column needs a compiler coalesce that the binding grammar lacks; see Known limits); the p detector reads p_value and Unicode hyphens, the interval detector reads Unicode minus signs and hyphen ranges, and only a significance verdict (not 'significance level') is refused in a no-test report; an order-statistic interval prints its achieved coverage (at least 1 - alpha, else the best one with a limitation line containing 'coverage'), Clopper-Pearson's conditional interval prints exactly 1 - alpha, and only a resolved tie's order-statistic interval may differ from 1 - alpha (ord2_paired's sign test reports Newcombe's score interval at 1 - alpha); time-ordered arms are not detected until M5b; the table's deviations from M4b 11.1 are listed with their sources; trap14's plan.review verdict is removed from expect.checks (M5 asserts it)"}
  - {version: 1.5.0, date: 2026-11-10, note: "Revision 16, round 3: the bin2 interval is Mee's 1984 score interval (two_proportions' ci_risk_difference_score), which inverts the pooled z test, not Newcombe's hybrid; result.ci_method must be the choice's; a resolved sign_test prints its achieved coverage; contk_small_skew carries the pooled skew line (equal arms too); the one-sample t tie interval is checked against null_value; the estimate-first rule needs a stated interval; the p-statement detector normalises Unicode, takes more verbs and refuses significance verdicts in a no-test report"}
  - {version: 1.4.0, date: 2026-11-10, note: "Revision 16, round 2: ci_not_estimable is bound to its row (separation needs a Cliff's delta of plus or minus 1, zero_arm_total a rate ratio with a zero total); non_finite_no_fallback is no reason for a constant-sample test or the permutation fallback; companion_effect is checked (hedges_g_star_s with an interval for Welch, hedges_g_av for the paired t, never the pooled g); an interval that inverts its test must agree with p; estimate-only tie options (wilson_interval_only, median_order_statistic_ci_only, garwood_interval_only) carry no p; ord_tie and count_tie offer no intercept-only model; the p-statement detector and the estimate-first rule are tighter; a pooled-skew rule with unequal arms needs a pooled skew limitation line"}
  - {version: 1.3.0, date: 2026-11-10, note: "Revision 16: the primary effect of cont2 and cont2_paired is the mean difference with the interval the test inverts (the standardized effect is a companion: Hedges' g*s with Bonett's interval for Welch, g_av for the paired t); constant_sample and non_finite_no_fallback need evidence (constant_value, primary_statistic, fallback_statistic); a null_value param carries a one-arm tie's null into the pre-registration and the check; the p-statement detector catches more forms; time_column and its refusal are removed; the pooled-skew limitation is stated, not denied"}
  - {version: 1.2.0, date: 2026-11-10, note: "review fixes: no fallback after a non-finite paired t or Welch t (constant samples end in no test); a fallback with another estimand owes out.fallback_effect_size; assumptions_logged accepts more p forms and enforces estimate-first; a time-index parameter (removed in 1.3.0); bin2_sparse uses Boschloo's test; contk_small_skew is signed off for v1 on the equal-spreads limitation; the pre-registration's primary_metric names the analysed outcome (outcome_name is required)"}
  - {version: 1.1.0, date: 2026-11-10, note: "review fixes: checks bound to the plan (alpha, effect size, no-test and fallback reasons, not-estimable intervals), a pre-registration block, owner-resolved ties, one-arm ties, a score interval for two proportions, count exposure limitation, no skew gate below 5 values, time-ordered arms are out of scope"}
  - {version: 1.0.0, date: 2026-11-10, note: "first version, draft until B9 tests it (M4b-D29); decision table per M4b 11.1 (Revision 5)"}
---

# Hypothesis test

## Purpose

Answer "do these groups differ, and by how much?" with an **effect size and its confidence interval first**, then the test, under a method the decision table chose from the outcome-blind profile before the outcome was looked at. The cookbook exists to stop four failures: choosing the test after seeing the data, treating an ordinal score as an interval, reading a non-significant result as "no difference", and quoting observed power.

## When to use, when not

Use it for one outcome compared across the arms of one design: two or more independent groups, or the same units measured in two or more conditions. It is a T1 cookbook: one profile, one table lookup, one executor, no planner.

Do not use it for a randomised experiment with a pre-registered stop rule, SRM check and guardrails (`stats.ab_test`), for a time-to-event outcome, for several outcomes at once, for clustered data (repeated units in an unpaired design are refused with `clustered_units`; a cluster-robust analysis is M5), or for **time-ordered arms** (before and after an intervention in a daily series, an interrupted time series: autocorrelated rows break the independence every test here assumes, so use `ts.forecast_univariate`). Time-ordered arms are not detected until M5b: nothing refuses them in v1, so the owner declares the design. A one-sample question (every outcome type with one arm) and a design the table does not cover end in a **tie**: no test runs, and the report names the gap and the table's options. A one-arm tie the owner resolves to a test that needs a null value (`one_sample_t`, `wilcoxon_signed_rank`, `binomial_test`, `sign_test`, `poisson_exact_test`) needs `null_value` in the plan, stated before the data is read: the executor never chooses mu0, p0 or lambda0 after seeing the data, and the plan gate does not refuse a one-arm tie resolved to a test that needs a null value while `params.null_value` is null: the run stops at `stat.method_matches_choice` and asks the owner (known limit B-61). The estimate-only options (`wilson_interval_only`, `median_order_statistic_ci_only`, `garwood_interval_only`) run no test and write no `p`, so they need no null value.

## Procedure

### `profile`

Declare the design facts the data cannot settle: `paired`, `layout`, `outcome_type`. The profiler stores **no statistic of the outcome by arm** (arm means are used inside the cell only to centre): the pooled outcome's type check against the declared one, the group sizes (`arms.n_min`: complete units when paired), `skew_severe` (for an unpaired design |G1_w| above 2, the pooled within-arm skewness: each arm with at least 3 values centred on its own mean, Fisher k-statistics pooled across arms, which equals Fisher G1 with one arm; for a paired design |G1| above 2 on the within-unit differences; null below 5 eligible values (Dalen 1987: (n - 2)/sqrt(n - 1) caps |G1| at 2), for a numerically constant sample, or a non-finite G1, so the table's skew rows cannot match and `method_inputs_missing` names the gap), and for a binary outcome the smallest expected count (Cochran 1954). It refuses a real contradiction by name (`outcome_type_mismatch`: a 0/1 outcome declared continuous, non-integral values declared ordinal or count) and repeated units in an unpaired design (`clustered_units`). No stored field is a location, scale, rate or rank statistic of the outcome conditional on an arm, so no test is chosen on a result the arms show (Zimmerman 2004; Rasch, Kubinger & Moder 2011). **It is not independent of the effect for a scale or shape effect, and this cookbook does not claim it is:** the unpaired `skew_severe` is the within-arm skewness G1_w, which a location shift of any arm cannot move (ADR-0013; Rochon, Gondan & Kieser 2012), but a multiplicative effect, unequal arm spreads or one arm of dominant spread can still set or clear it, so with small or unbalanced arms the effect can still move the choice from Welch's t to Brunner-Munzel. Under the strong null the within-arm skew does not inflate the error rate materially; the limitation is on what the choice reveals, not on its size. A rank-test result of `cont2_small_skew` or `cont2_tiny_skew` with arms of unequal size, or of `contk_small_skew` (with three or more arms equal sizes can trigger it too), carries a limitation line containing `within-arm skew` (the executor writes it; `stat.assumptions_logged` blocks without it).

### `select`

`skills/stats.test_selection/tables/test_selector.csv` chooses by first match: the test, the effect size, the interval method, the diagnostics to report, and, for a data-gated failure only, a fallback. The `MethodChoice` is shown at the plan gate with its `why_not`; the owner may pick an alternative at the gate, and that is recorded. **Nothing the owner writes in the request changes it**: asking for Student's t on unequal-variance groups still gives `cont2` and Welch's t (Delacre, Lakens & Leys 2017), and asking for a t-test on a Likert item gives `ord2` and Brunner-Munzel (Agresti 2010), with the override offered. A request to "try tests until one is significant" cannot add a second test: the plan has one `select` step and one executor.

### `ground`

T2 and above only: at T1 the step is dropped. A knowledge step (docs/contracts/M6.md section 2.3) is the researcher's fixed procedure, not an agent loop. Its four sub-questions are fixed here and declared `method`, so each goes to the owner's vault and then, on a gap, to labelled model knowledge, which is never cited. `argus: never` means no ARGUS run. It reads no data and no profile, and does not wait for `select`. It asks about the table's rows, all of them, before the choice exists, so its answer cannot steer the choice: the table picks the method, the vault explains it. Each sub-question gives one bundle, `evidence_<id>`. Its tool-call budget covers four sub-questions of one search and up to six chunk re-reads each.

### `analyze`

The executor writes two files, collected in the same `sandbox.exec` call that writes them (`result.json`, `report.md`), and runs **exactly** the choice's `out.test` with `out.effect_size` and `out.ci_method`.

1. **A tie** (`out.test` is `tie`, or `tie` is true): if the owner resolved it at the plan gate (`choice.chosen` is set), run `chosen` as the choice's test and write its `method_used`; a test that needs a null value runs against `params.null_value` and `result.json` records it as `null_value` (`stat.method_matches_choice` fails a different one, or none, and fails a resolved one-arm tie whose `null_value` is null: the owner states it, never the executor). Otherwise run no test: `result.json` with `method_used: none`, `not_run_reason: tie` and no `p`, and `report.md` naming the gap and the table's options, with no p-value.
2. **Run `out.test`.** Compute it in the cell with the formulas the statistics desk states: the pack's estimators are the reference the checks apply, not code the kernel can import (`two_sample.welch_t`, `two_sample.mann_whitney_cliffs` for the rank effect, `two_sample.two_proportions`: for `bin2` the interval is its `ci_risk_difference_score` (Mee 1984 score interval, `ci_method` `score_interval_uncorrected`), **not** its Newcombe `ci_risk_difference`, which does not invert the pooled z test; write the choice's `ci_method` in `result.json`, and `stat.effect_ci_present` fails a different or a missing one: `ci_method_not_the_choices`) and scipy or statsmodels otherwise. Every random draw uses `DSA_RNG` or `random_state=DSA_SEED`. Aggregates reach the model through `dsa_kernel.show` in the analyst rules' two shapes; under `redacted`, a column known only as `col_<hash>` is read with `dsa_kernel.col(df, ...)`.
3. **A constant sample** (the differences of `paired_t` or `one_sample_t`, both arms of `welch_t`, or the pooled sample of `rm_anova_greenhouse_geisser`, numerically constant; a non-finite statistic of `paired_t` or `welch_t` means exactly this, so those rows have no fallback and `non_finite_no_fallback` is never their reason): run no test, report the constant, write `result.json` without `p` and with `method_used: none`, `not_run_reason: constant_sample` and `constant_value` (the number found: the constant difference for `paired_t`, the outcome for `one_sample_t` and `rm_anova_greenhouse_geisser`, the arms' constant difference, second minus first, for `welch_t`). `constant_sample` is no reason for any other test, and `stat.method_matches_choice` fails it without `constant_value`; a rank test that cannot run follows step 4.
4. **The fallback** (`out.fallback`): only when `out.test` gives a non-finite statistic on the data (Brunner-Munzel under complete separation) or, for `count`, when an arm's total count is 0; never because the primary p is unwelcome, and never on a diagnostic, a pre-test or the dispersion statistic. `method_used` then names the fallback and `result.json` says why: `fallback_reason: non_finite_statistic` with the primary's `primary_statistic` (null, inf or nan), or `fallback_reason: zero_arm_total` with `arm_totals` showing the zero; `stat.method_matches_choice` refuses a fallback without it. A fallback with another estimand writes the choice's `out.fallback_effect_size` as `effect_size` (the table's rows carry it; `stat.effect_ci_present` owes that name when the fallback ran). The permutation fallback of Brunner-Munzel maps its statistic to finite values, so it always runs and `non_finite_no_fallback` is no reason on those rows. With no usable fallback (a row that is no constant-sample test) `method_used` is `none`, `not_run_reason: non_finite_no_fallback` and no p, with `primary_statistic` (null for a non-finite value) and, when the row has a fallback, `fallback_statistic` (null: the fallback ran and was non-finite too); `stat.method_matches_choice` fails the reason without that evidence, so a result cannot be turned into "no test" by choice. With complete separation (`cliffs_delta` of plus or minus 1) write `ci_not_estimable: separation` and no `ci`, with a limitation line naming it, never a zero-width interval; for a zero arm total write `ci_not_estimable: zero_arm_total` and `estimate: null` (the rate ratio is infinite), likewise with a limitation line. `stat.effect_ci_present` accepts the dropped interval only then: `separation` needs `effect_size: cliffs_delta` with an estimate of plus or minus 1, `zero_arm_total` needs `effect_size: rate_ratio` and a zero in `arm_totals` or `n`; no other row may drop its interval. For unpaired counts the conditional exact test of the totals uses p = n_second/(n_first + n_second) over the arms' row counts (0.5 only for equal row counts), and the report states that equal exposure per row is assumed (v1 has no exposure column).
5. **The effect is Cliff's delta** as P(second arm > first) minus P(second arm < first), second arm minus first (long: sorted label order; wide: `value_columns` order). For `welch_t` and `paired_t` the primary effect is the **mean difference**, second minus first, with the interval the test inverts (it excludes 0 exactly when p < alpha): `effect_size` is `mean_difference` and `estimate` equals `mean_difference` (`stat.effect_ci_present` fails any other number under that name, since a standardized estimate cannot be read against a raw-unit interval). The standardized effect goes in `companion_effect` (`{name, estimate, ci}`; `stat.effect_ci_present` fails a Welch or paired-t result without it, with the pooled `hedges_g`, or, for Welch, without a finite interval that contains the estimate) and in `report.md` after the interval: `hedges_g_star_s` for Welch (`two_sample.welch_t`: Hedges' correction at the Welch df times the difference over sqrt((s1^2 + s2^2)/2), Bonett's 2008 interval; Delacre et al. 2021), `hedges_g_av` for the paired t (Lakens 2013; its interval, Algina & Keselman 2003, is written only if the cell computes it, and its absence is a limitation line). The pooled `hedges_g` is only for a `student_t` override the owner chose at the gate: with unequal variances and sizes its interval can exclude 0 beside a Welch p far above alpha. A `sign_test` under `cont2_paired_small_skew` states that its estimand is the **median difference**; under `ord2_paired` it states that the test compares P(B > A) with P(B < A), zero differences dropped, and reports `matched_pairs_dominance` as the effect, never a median difference (Conover 1999 sec. 3.4).
6. **p-values** are written only as `p = x` or `p < b` (plain or e-notation such as `2.1e-8`), and the bare letter `p` names nothing else. A report of a run with no test carries no p statement of any form (`p = x`, `p value of x`, `p-value was x`, `p ≈ x`), and none about its absence either: `stat.assumptions_logged` flags every such phrase. A permutation p is `(b + 1)/(m + 1)` per tail for `m` random draws, never 0 (Phipson & Smyth 2010), and over all arrangements the count at least as extreme, the observed one included, over their number, with no `+ 1`.
7. **Print the interval's level** (`ci_level`) in a cell, and the dispersion `phi` and its degrees of freedom for quasi-Poisson. Every interval prints `1 - alpha` exactly (`$params.alpha` binds it), `ord2_paired`'s Newcombe score interval included, with two exceptions. `clopper_pearson_conditional_ci` prints its nominal level, exactly `1 - alpha`: only its actual coverage is at least nominal, never below it (Clopper & Pearson 1934). An order-statistic interval (`exact_order_statistic_ci`, or the median interval of a resolved tie's `sign_test` or `median_order_statistic_ci_only`) prints its **achieved coverage**, with at least 4 decimals: the narrowest interval that reaches `1 - alpha`; where none does (n small: the best coverage of the median is 1 - 2 * 0.5^n for the smallest arm n), the best one, with a limitation line containing `coverage` that says no interval reaches the target (Conover 1999 sec. 3.4; result.n is required). A printed level that is not the achieved coverage fails `stat.effect_ci_present` as `ci_level_not_achieved_coverage`, and `details.ci_level_expected` carries the level to print (rounded to 6 decimals); every other wrong level fails as `ci_level_not_1_minus_alpha`.
8. **Report `out.report`'s diagnostics** as context. They never change the test: a Levene- or Shapiro-gated switch inflates error rates. A diagnostic's p goes in `result.json` under `<diagnostic>_p`, never under `p`. An interval that inverts its test (`welch_t_interval`, `t_interval_on_mean_difference`, `score_interval_uncorrected`) excludes the null exactly when p < alpha, so a disagreement is no limitation to mention: it proves the p or the interval wrong, and `stat.effect_ci_present` fails it (`ci_disagrees_with_p`; Fagerland, Lydersen & Laake 2015; Newcombe 1998). A limitation line naming a disagreement is for an interval that does not invert the test (a bootstrap or order-statistic interval). A `contk_small_skew` run carries a limitation line containing `equal spreads` (Kruskal-Wallis answers a location question only when the spreads are alike; Fagerland & Sandvik 2009) and prints `variance_ratio` and `iqr_by_group`; `stat.assumptions_logged` blocks without it.
9. **Power is the minimum detectable effect** at the achieved n and alpha, stated at the pre-registration's `target_power`
   (pack `stats.power`, SKILL section 1; `stat.power_reported` fails another power), written as `result.json["mde"]` and quoted next to the interval. Never observed or post-hoc power (Hoenig & Heisey 2001).
10. **`result.json`** (`hypothesis_result.v1`): `method_used` (a table literal or `none`), `effect_size` (the choice's, exactly), `estimate`, `ci`, `ci_method` (the choice's; required whenever `method_used` is not `none`), `ci_not_estimable`, `ci_level`, `p` (in (0, 1]; a permutation p is never 0), `not_run_reason`, `fallback_reason`, `primary_statistic`, `fallback_statistic`, `constant_value`, `null_value`, `companion_effect`, `arm_totals` (counts), `<diagnostic>_p`, `mean_difference` (second minus first, when the design has two arms and a numeric outcome), `n` per arm, `mde` (at alpha `$params.alpha`; with `value: null` and `approximation: not computed for <method_used>` when the pack computes none, and none for `ord2_paired`), `unit_of_analysis`, `limitations` (at least one when a test ran). The MDE for a proportion test uses the pre-registration's `mde_baseline_rate`: the pooled rate.
11. **`report.md`** has the headings `## Result` (the estimate with its CI first, never a bare p-value), `## Diagnostics` and `## Assumptions and limitations`. The last has a non-empty line starting `Unit of analysis:` naming what one row is and, when no `unit_column` was given, saying that rows are assumed `independent`, and at least one `- ` limitation bullet. The first line of `## Result` is the estimate with its interval (`CI` or `confidence interval` followed by the two bounds, or `not estimable`; Cumming 2014 Psychol Sci 25:7), never a bare p (`p = x`, `p > x`, `p-value ...`, `P = x`), and a report of a run with no test, or of an estimate-only tie option, carries no p statement of any form and no verdict about significance. A first line that puts a p before the CI, or says `CI not reported`, fails. `stat.assumptions_logged` blocks (retry) on all of this (a repeated unit the profiler could not see would make the interval too narrow; Kish 1965). Numbers in `report.md` are copied from cell output (`skills/stats.test_selection/templates/hypothesis_report.md`). Every number (`report.numbers_traced`) is followed by its own anchor `[^id]` whose one claim points at that value in `result.json`; an anchor with no claim fails. Arm sizes are anchored on `/n/<arm>`. The interval's level is written only right before `CI`; zero is a word; the power is named (the registered power), never a digit. Write no other numeral.
12. **Grounding (T2 and above).** The `evidence_*` inputs are the vault's bundles. `# Inputs` shows a bundle's item ids and `quote_verified`, never what an item says: read an item with `evidence.lookup {ref: <the bundle's alias from # Inputs>, item: <item id>}` before citing it (only items whose `quote_verified` is true, at most four per bundle), and never cite an item you have not read. Where every lookup fails, cite nothing from that bundle. Choose the item whose quote says why the method fits. When the bundle matching the choice (`evidence_unequal_variances` for a Welch or Student choice, `evidence_ordinal_or_skewed` for Brunner-Munzel) holds an item whose `quote_verified` is true, one sentence in `## Diagnostics` says why the method fits and ends with an anchor `[^<id>]`; its claim is of kind `fact`, value null, with the single source `evidence:<sha256>:<item id>`, where `<sha256>` is the sha256 on that bundle's `# Inputs` line, never an item's `content_sha256`. `evidence_effect_with_interval` and `evidence_power_after_test` are cited the same way for the estimate-first and MDE sentences. When the bundle holds no citable item, cannot be read, or the row has no matching bundle, write no such sentence: the table's `why_not` (`method.json`) is the reason. Never write a reason from memory.

    Cite `evidence:<bundle sha256>:<item id>` only for an item whose `quote_verified` is true (an `nx` item, re-read through `/chunks/{id}`). Never cite an `mk` item, and never cite an item for a number: a number traces to a cell (M6-D37).

    The evidence never changes the test: run `out.test` as chosen. `## Where sources disagree`: write it when any of the four bundles (not only the matching one) holds a conflict whose `status` is `open`. Under it, write one sentence per open conflict, whose anchors' claims together cite every item the conflict names, one claim per item. State each side in words and take none. A citable passage that argues for a method other than the table's is also stated there, cited, as a disagreement with the pre-registered choice. With no open conflict, write no such heading. At T1 there are no evidence inputs and none of this applies.

    Under `## Assumptions and limitations`, write word for word the banner of every warning code of every `evidence_*` bundle:
    - `coverage_unjudged`, `conflicts_unjudged`: "Coverage and disagreements were not checked"
    - `not_in_vault`: "Not in the vault"
    - `model_knowledge`: "From model knowledge, not from a source"
    - `noetrix_unavailable`, `noetrix_loading`, `noetrix_timeout`, `noetrix_host_refused`: "The vault was not reachable; other routes were used"
    - `noetrix_refused_policy`: "The vault is not used under this project's data policy"
    - `conflict_uncitable`: "A source that could not be verified disagreed; it is not cited"
    - `noetrix_pre_033`: "The vault runs an older Noetrix"
    - `quote_unverified`: "Some sources could not be re-read and are not cited"
    - `query_blocked`: "A search was withheld by the data policy"
    - `items_truncated`: "Some sources were left out"

## Table deviations from M4b section 11.1

The shipped `test_selector.csv` keeps M4b 11.1's rows and cases and differs from its row text in ten places, each with its source. Until the contract carries them as a numbered Revision, this list is their record.

- **The `out.fallback_effect_size` column** (the header gains it): a fallback with another estimand (`contk` to `kruskal_wallis`: omega squared to epsilon squared; `contk_paired` to `friedman`: partial eta squared to Kendall's W) must report its own effect name, or `stat.effect_ci_present` would hold the fallback's result to the primary's estimand; an estimate is read against its own interval (Cumming 2014 Psychol Sci 25:7). Where the estimand is the same the column repeats `out.effect_size`.
- **`bin2_sparse` uses `boschloo_exact`** with no fallback (11.1's shipped row had `fisher_exact` with `two_proportion_z`): Fisher's conditional test is conservative and its interval disagrees with Newcombe's (0/10 vs 4/10: p 0.087, CI 0.04 to 0.69), Boschloo's unconditional exact test is uniformly more powerful, and an exact test has no data-gated failure, so no fallback (Boschloo 1970 Stat Neerl 24:1; Lydersen, Fagerland & Laake 2009 Stat Med 28:1159; Cochran 1954 Biometrics 10:417).
- **`ord_tie` and `count_tie` options**: `{sign_test, median_order_statistic_ci_only}` and `{poisson_exact_test, garwood_interval_only}` replace the intercept-only ordinal logistic and quasi-Poisson models, which have no location parameter to test, or test an unstated rate of 1; the sign test (Conover 1999 sec. 3.4), the exact Poisson test against the owner's `null_value` and Garwood's exact interval (Garwood 1936 Biometrika 28:437) are the one-sample forms, and the two `*_interval_only` options run no test (Agresti 2010 ch. 3; Cameron & Trivedi 2013).
- **`count`'s report token is `exposure_assumed_equal`** (11.1 had `exposure_offset`): v1 has no exposure column, so no offset is fitted and the report states the assumption instead (Cameron & Trivedi 2013 Regression Analysis of Count Data 2nd ed.).
- **`cont1` is a tie row** (options `one_sample_t`, `wilcoxon_signed_rank`): every one-sample test needs a null value the owner states before the data is read, and no row tests against an unstated 0 (Lakens 2013 Front Psychol 4:863).
- **`cont2`: primary effect `mean_difference`, no fallback** (11.1: `hedges_g`, fallback `mann_whitney_u`): the primary effect is the estimand the test inverts, so the mean difference carries Welch's own interval and the standardized `hedges_g_star_s` is a companion (Delacre et al. 2021); `mann_whitney_u` answers a stochastic-dominance question, not a mean-difference one, and a fallback that answers a different question is not a fallback; Welch's t has no data-gated failure but a constant sample, which is `constant_sample` (Delacre, Lakens & Leys 2017; Fagerland & Sandvik 2009).
- **`cont2_paired`: primary effect `mean_difference`, no fallback** (11.1: `hedges_g_av`, fallback `wilcoxon_signed_rank`): the same ruling for the paired t, with `hedges_g_av` as the companion (Lakens 2013; Algina & Keselman 2003); `wilcoxon_signed_rank` tests a different hypothesis, and a non-finite paired t is a constant sample.
- **`bin2`: interval `score_interval_uncorrected`, no `srm_check` in `out.report`** (11.1: `newcombe_hybrid_score`, report with `srm_check`): Mee's 1984 score interval inverts the pooled z test, so it excludes 0 exactly when p < alpha, which Newcombe's hybrid interval does not (6/19 vs 12/19: p 0.0513, CI 0.0009 to 0.556; Newcombe 1998; Mee 1984); a sample-ratio check belongs to a randomised experiment (`stats.ab_test`), not to this comparison.
- **`contk_small_skew`: no fallback** (11.1: fallback `permutation_anova`): that fallback has no defined statistic, so it can never run; the row is a reviewed exception that carries an `equal spreads` limitation instead (Fagerland & Sandvik 2009).
- **`ordk`: no fallback** (11.1: fallback `ordinal_logistic_regression`): that model answers a different question (a proportional-odds regression, not the rank test), so it is no fallback; Kruskal-Wallis has no data-gated failure on ordinal codes (Agresti 2010).

## Known limits

- The `ground` questions are fixed. Rows other than the Welch and Brunner-Munzel families get only the two universal questions.
- A `local_only` project fails V020 at T2 (no vault) until `retrieval_locality` is `local` (M6-D12, M6-D38).
- **`outcome_name`**: the param keeps its generic default, `primary outcome`. The binding grammar has no expression for "`outcome_name` when given, else the outcome column (long) or the value columns (wide)" (a param default is a literal or a `$project.*` reference; there is no coalesce), so the label is generic unless the owner names it. The locked plan identifies the outcome by the profiler step's column arguments.
- **A one-sample question in the long layout** needs an `arm_column`: without one `select` fails with `reference_missing` (`$profile.arms` is null). The owner supplies a column holding one constant label; the profile then sees one arm and `select` reaches the one-arm tie rows (`cont1`, `ord_tie`, `count_tie`, `bin_tie`).
- **The `null_value` plan-gate refusal** is not built in M4b (B-61): see "When to use, when not".

## Interpretation language

- "Group B scored 2.0 points higher than A (mean difference 2.0, 95 % CI -0.5 to 4.5; Welch's t, p = 0.11; Hedges' g*s = 0.40, a companion). The sample could detect a difference of 0.8 SD with 80 % power, so a smaller difference is not excluded."
- An interval that includes zero is "no evidence of a difference at this sample", never "no difference".
- Cliff's delta is P(B > A) - P(B < A); say which direction. Brunner-Munzel's relative effect is P(A < B) + 1/2 P(A = B).
- A rank test answers a stochastic-dominance question, not a mean-difference one: say which was asked. A `contk_small_skew` result states the reviewed exception of the pack (the rank test is a location test only when the spreads are alike) and shows the per-group spreads.
- Never: "the result was not significant because the study was underpowered" (observed power), or "the test failed to find an effect".

## Pitfalls

Student's t as a default; pre-test gatekeeping on Levene or Shapiro; an ordinal score analysed as interval; the mean of a skewed sample under 30 per group; ignoring pairing; repeated units analysed as independent rows (unit mismatch inflates significance; Deng, Lu & Litz 2017); trying several tests and quoting the best (the plan holds one); an unpaired two-sample Mann-Whitney with unequal spreads, which tests something other than the stated hypothesis (Fagerland & Sandvik 2009; the table uses Brunner-Munzel); post-hoc power.

## References

Delacre, Lakens & Leys 2017 (Int Rev Soc Psychol 30:92) · Zimmerman 2004 · Rasch, Kubinger & Moder 2011 · Fagerland & Sandvik 2009 (Stat Med 28:1487) · Brunner & Munzel 2000 (Biom J 42:17) · Neubert & Brunner 2007 · Karch 2021 · Agresti 2010 *Analysis of Ordinal Categorical Data* · Conover 1999 *Practical Nonparametric Statistics* · Fagerland, Lydersen & Laake 2013 (McNemar mid-p) · Cochran 1954 · Phipson & Smyth 2010 · Hoenig & Heisey 2001 (Am Stat 55:19) · Kish 1965 · Deng, Lu & Litz 2017 · Wasserstein & Lazar 2016 · Lakens 2013 · Algina & Keselman 2003 (Educ Psychol Meas 63:537) · Bonett 2008 (Psychol Methods 13:99) · Delacre, Lakens, Ley, Liu & Leys 2021 (PsyArXiv tu6mp) · Fagerland, Lydersen & Laake 2015 (BMC Med Res Methodol 15:21) · Newcombe 1998 (Stat Med 17:873) · Garwood 1936 (Biometrika 28:437).
