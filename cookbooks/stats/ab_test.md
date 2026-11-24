---
id: stats.ab_test
version: 2.1.0
title: A/B test — design, or confirmatory analysis of a randomised experiment
area: stats
status: stable
tier_min: T1
desk: analyst.statistics
match:
  intents: [ab_test, experiment_analysis, experiment_design, uplift]
  keywords: [a/b, ab test, variant, control, treatment, lift, conversion, experiment, mde, srm, holdout]
  data_kinds: [tabular.events, tabular.assignments]
  question_kinds: [empirical]
params:
  mode: {type: enum, values: [design, analyze], required: true, description: "design a test (sample size, MDE, duration) or analyse a finished one"}
  unit_column: {type: column_ref, required_if: "params.mode == 'analyze'", description: "the randomisation unit (user, session, device); dq.unique_key gates when it repeats"}
  arm_column: {type: column_ref, required_if: "params.mode == 'analyze'"}
  metric: {type: column_ref, required_if: "params.mode == 'analyze'", description: "the primary metric; binary or continuous per unit"}
  control_arm: {type: string, required_if: "params.mode == 'analyze'"}
  alpha: {type: float, default: 0.05, min: 0.001, max: 0.2}
  sided: {type: enum, values: [two, one_greater, one_less], default: two}
  power: {type: float, default: 0.8, min: 0.5, max: 0.99}
  mde: {type: float, min: 0, required_if: "params.mode == 'design'", description: "absolute minimum detectable effect on the metric scale"}
  metric_type: {type: enum, values: [binary, continuous], required_if: "params.mode == 'design'", description: "design mode: the primary metric's scale; binary uses baseline_rate, continuous uses sd"}
  baseline_rate: {type: float, min: 0, max: 1, required_if: "params.mode == 'design' and params.metric_type == 'binary'"}
  sd: {type: float, min: 0, required_if: "params.mode == 'design' and params.metric_type == 'continuous'", description: "design mode, continuous metric: the per-unit standard deviation the design assumes; it must be above 0 (sd 0 is refused at the check)"}
  planned_ratios: {type: "list[float]", default: null, description: "planned allocation per arm; null = equal"}
  guardrails: {type: column_list, default: []}
  stop_rule: {type: enum, values: [fixed_horizon], default: fixed_horizon}
  time_column: {type: column_ref, default: null, description: "the column that holds the day (an integer day index or a date) of each row; stat.stop_rule_respected reads it"}
  planned_days: {type: int, default: null, min: 1, max: 365, description: "the planned length of a fixed-horizon test in days; null leaves the horizon unverified (a warning)"}
requires:
  - {name: events, kind: dataset.tabular, contract: tabular.v1, when: "params.mode == 'analyze'"}
produces:
  - {name: design_spec, kind: spec.json, schema: ab_design.v1, deliverable: true, when: "params.mode == 'design'"}
  - {name: result, kind: result.json, schema: ab_result.v1, when: "params.mode == 'analyze'"}
  - {name: decision_memo, kind: report.md, deliverable: true}
preregistration:
  confirmatory_when: "params.mode == 'analyze'"
  primary_metric: $params.metric
  hypotheses:
    - {id: H1, claim: "treatment minus $params.control_arm on $params.metric is not 0 (two) / greater than 0 (one_greater) / less than 0 (one_less)", family: $steps.select.method.selected.test, alpha: $params.alpha, sided: $params.sided}
  multiplicity: holm
  guardrails: $params.guardrails
  stop_rule: $params.stop_rule
  baselines: [naive_difference]
  outcome_blind_profile: true
skills: [stats.test_selection, stats.power, stats.experiment_design, eda.profiling]
steps:
  - id: profile
    kind: tool
    title: Outcome-blind profile and the experiment's guards (rows, unit key, arms, SRM, stop rule)
    when: "params.mode == 'analyze'"
    tool: profiler.profile
    args: {dataset: $inputs.events, outcome_blind: true, arm_column: $params.arm_column, outcome_column: $params.metric}
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]
    acceptance:
      - {check: dq.rows_min, args: {min: 100}, on_fail: abort}
      - {check: dq.unique_key, args: {key: $params.unit_column}, on_fail: gate}
      - {check: dq.arms_present, args: {min_arms: 2, max_arms: 2, control_arm: $params.control_arm}, on_fail: abort}
      - {check: stat.srm, args: {planned_ratios: $params.planned_ratios}, on_fail: gate}
      - {check: stat.stop_rule_respected, args: {rule: $params.stop_rule, time_column: $params.time_column, planned_days: $params.planned_days}, on_fail: gate}
    budget: {wall_s: 90, sandbox_cpu_s: 90}
    eta_prior: {p50_s: 30, p90_s: 90}
  - id: select
    kind: tool
    title: The decision table chooses the test, the effect size and the interval
    when: "params.mode == 'analyze'"
    tool: tables.evaluate
    depends_on: [profile]
    args:
      table: skills/stats.test_selection/tables/test_selector.csv
      inputs:
        profile: {outcome: {type: $profile.outcome.type}, n_min: $profile.arms.n_min, skew_severe: $profile.outcome.skew_severe, min_expected_count: $profile.outcome.min_expected_count}
        design: {groups: $profile.arms.k, paired: false}
    outputs: [{name: method, kind: method_choice.json, schema: method_choice.v1}]
    budget: {wall_s: 5}
  - id: design
    kind: agent_task
    title: Size the test and write the design spec and the memo
    when: "params.mode == 'design'"
    agent: analyst
    desk: statistics
    skills: [stats.power, stats.experiment_design]
    depends_on: [profile]
    outputs:
      - {name: design_spec, kind: spec.json, schema: ab_design.v1}
      - {name: decision_memo, kind: report.md}
    tools: [sandbox.exec, artifact.write, knowledge.ask]
    side_effect_max: L1
    acceptance:
      - {check: stat.power_recomputed, args: {tolerance: 0.02, guardrails: $params.guardrails, alpha: $params.alpha, power: $params.power, sided: $params.sided, mde: $params.mde, baseline_rate: $params.baseline_rate, sd: $params.sd, planned_ratios: $params.planned_ratios}, on_fail: retry}
      - {check: repro.seeded, on_fail: warn}
      - {check: report.numbers_traced, on_fail: retry}
      - {check: report.citations_resolve, on_fail: retry}
      - {check: report.limitations_present, on_fail: retry}
      - {check: report.prereg_adherence, on_fail: gate}
    budget: {usd: 0.20, tokens: 80000, wall_s: 200, tool_calls: 12, sandbox_cpu_s: 120}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 80, p90_s: 180}
  - id: analyze
    kind: agent_task
    title: Run exactly the chosen test, correct the family with Holm, write the result and the memo
    when: "params.mode == 'analyze'"
    agent: analyst
    desk: statistics
    skills: [stats.test_selection, stats.power, stats.experiment_design]
    depends_on: [select]
    inputs: [{name: events}, {name: profile, from: profile.profile}, {name: method, from: select.method}]
    outputs:
      - {name: result, kind: result.json, schema: ab_result.v1}
      - {name: decision_memo, kind: report.md}
    tools: [sandbox.exec, artifact.write, knowledge.ask]
    side_effect_max: L1
    acceptance:
      - {check: stat.method_matches_choice, args: {choice: $steps.select.method}, on_fail: retry}
      - {check: stat.effect_ci_present, args: {choice: $steps.select.method, alpha: $params.alpha, null_value: null, sided: $params.sided}, on_fail: retry}
      - {check: stat.effect_orientation, args: {arm_column: $params.arm_column, metric: $params.metric, control_arm: $params.control_arm}, on_fail: retry}
      - {check: stat.multiplicity_applied, args: {family: [$params.metric, $params.guardrails], method: holm}, on_fail: retry}
      - {check: stat.power_reported, args: {alpha: $params.alpha}, on_fail: warn}
      - {check: repro.seeded, on_fail: warn}
      - {check: report.numbers_traced, on_fail: retry}
      - {check: report.citations_resolve, on_fail: retry}
      - {check: report.limitations_present, on_fail: retry}
      - {check: report.prereg_adherence, on_fail: gate}
      - {check: critic, rubric: skills/stats.test_selection/rubrics/ab.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.20, tokens: 80000, wall_s: 150, tool_calls: 12, sandbox_cpu_s: 200}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 90, p90_s: 140}
budgets:
  T1: {usd: 0.25, wall_s: 300}
  T2: {usd: 1.20, wall_s: 1800}
eta_priors:
  profile: {p50_s: 30, p90_s: 90}
  design: {p50_s: 80, p90_s: 180}
  analyze: {p50_s: 90, p90_s: 140}
knowledge:
  noetrix_queries: ["sample ratio mismatch diagnosis", "two proportion confidence interval score method", "Holm step-down guardrail metrics", "minimum detectable effect power analysis proportions"]
  argus: never
goldens: [goldens/ab_known_lift.yaml, goldens/ab_no_effect.yaml, goldens/ab_srm_trap.yaml, goldens/ab_peeking_trap.yaml, goldens/ab_unit_mismatch.yaml, goldens/ab_design_known_n.yaml]
changelog:
  - {version: 1.2.0, date: 2026-11-01, note: "pre-registration block, outcome-blind profiling, table-driven method choice, CUPED and sequential options"}
  - {version: 1.2.1, date: 2026-11-12, note: "grant lines follow the M5 agent profiles (M5a W0c: tool names renamed or removed)"}
  - {version: 2.0.0, date: 2026-11-23, note: "M5-7 part 2: the hypothesis_test shape, one executor per mode (T1 allows exactly one: the srm and memo agent steps are gone; srm, the unit key, the arms and the stop rule are acceptance entries of the profile step, and the memo is an output of the executor); unit_column is required only to analyse and guards the randomisation unit (dq.unique_key); time_column and planned_days feed stat.stop_rule_respected; bayesian is dropped (its pack stats.bayesian_ab does not exist) and so is the effect_plot output; the family's p-values are Holm-adjusted in result.family; the pre-registered family is the selected test; every step has a sandbox_cpu_s budget; six goldens; sequential_msprt is dropped (no always-valid estimator row in test_selector.csv, so the option silenced the peeking guard while the analysis stayed fixed-horizon); covariate_for_cuped is dropped: a design has no data to estimate rho, and the analysis has no adjusted estimator (M5b Revision 13 C5); the effect is treatment minus control_arm; the primary decision rests on its Holm-adjusted p; power: p2 = baseline - mde for one_less; the design sizes the primary at its Holm threshold alpha / (1 + guardrails) and the MDE is stated there; family[0] must repeat result.p, estimate and method_used; dq.arms_present caps the arms at 2 (k-arm experiments are outside v2); stat.power_recomputed reads the registered design from the params (guardrails, alpha, power, sided, mde, baseline_rate, the new sd and planned_ratios) and fails a spec that disagrees (C4); a v2 design is an equal allocation: spec ratio 1, unequal planned_ratios is ratios_need_arm_names (addendum A3); stat.effect_orientation recomputes the estimate as treatment minus control_arm from the rows (C7); stat.effect_ci_present knows sided: a one-sided p with the two-sided 1 - alpha interval; with no test on the primary, family[0] carries p and p_adjusted null"}
  - {version: 2.1.0, date: 2026-11-24, note: "M4b Revision 29 ruling 3 (param audit): a design declares metric_type (binary or continuous, as ab_design.v1's metric_type); baseline_rate is required_if a binary design and is at most 1, sd is required_if a continuous design (it was default null, so a continuous metric was asked for a baseline_rate and got the binary formula)"}
---

# A/B test

## Purpose

Design a randomised experiment that can detect the effect the owner cares about, or analyse a finished one so that the decision
rests on an effect estimate with an interval, computed under a plan that was fixed before the outcomes were seen. The cookbook
exists to stop the three classic failures: analysing an experiment whose randomisation was broken (SRM), choosing the test after
seeing the data, and stopping at the first significant look.

## When to use, when not

Use it when units were **randomly assigned** to arms by the owner's system. Do not use it for observational comparisons
(`causal.observational_ate`), for experiments with interference between units (marketplaces, social graphs: needs cluster
designs, outside v1), or for more than one primary metric (pick one; the others are guardrails or exploratory).

## Procedure

### `design` (mode = design)

1. Fix the primary metric and its baseline (`baseline_rate`, or `sd` for a continuous metric), the absolute MDE, alpha, sidedness and
   power: the spec repeats these params and the guardrails, and `stat.power_recomputed` fails a spec that disagrees. The control arm's n is
   `(z(1 - alpha/(s m)) + z(power))^2 * V / mde^2` with s = 2 for a two-sided test and m = 1 + the number of guardrails: alpha / m
   is the primary's Holm threshold (Holm 1979), so the spec lists its `guardrails`; for a binary metric
   `V = p1 (1 - p1) + p2 (1 - p2) / ratio` with `p2 = baseline - mde` for `one_less` and `baseline + mde` otherwise, for a continuous metric `V = sd^2 (1 + 1/ratio)`
   (Kohavi, Tang & Xu 2020, ch. 17). v2 sizes an equal allocation: the spec's `ratio` is 1, and `planned_ratios` with unequal
   entries is `error` (`ratios_need_arm_names`, as `stat.srm`; unequal allocation is M5b §13 item 9).
   `stat.power_recomputed` recomputes the control arm's n and fails a spec more than 2 % away.
2. Convert n into a duration from the expected traffic, rounded **up to whole weekly cycles** so weekday effects are balanced.
3. Write `design_spec` (`ab_design.v1`) and the memo; the spec becomes the pre-registration when the analysis run starts.

### `profile` (mode = analyze, outcome-blind)

The profiler reads the events but computes **no outcome-by-arm summary**: arm sizes, and the outcome's type, skewness and expected
cell counts on the pooled data only. This is what makes the pre-registration lock meaningful (CONSENSUS D7). The step's
acceptance entries are the experiment's guards: at least 100 rows (`dq.rows_min`, abort); the randomisation unit appears once
(`dq.unique_key`, gate: sessions analysed where users were randomised inflate significance); exactly two arms and the control arm
is one of them (`dq.arms_present`, abort: k-arm experiments are outside v2); no sample ratio mismatch against `planned_ratios` at alpha = 0.001 (`stat.srm`, gate;
Fabijan et al. 2019); and, for a fixed-horizon test, the planned days were run (`stat.stop_rule_respected`, gate). A gate sends
the diagnosis to the owner and no outcome comparison is made.

### `select`

The test-selector table decides the test, the effect size and the interval from the outcome-blind profile
(`skills/stats.test_selection/tables/test_selector.csv`). For a conversion metric (`bin2`) this is the two-proportion z test with
the uncorrected score interval (`score_interval_uncorrected`); for a continuous metric Welch's t. The `MethodChoice` is shown at
the plan gate with its `why_not`; the owner may pick an alternative on a tie, which is recorded.

### `analyze`

1. Compute the primary effect as treatment minus `control_arm` (the arm that is not the control), whatever the profile's arm
   order, and give the test the alternative that matches `sided` in that orientation (`one_greater` means treatment greater than
   control). Name the direction in the memo with the arm names. For a one-sided test `p` is the one-sided p and `ci` stays the
   two-sided 1 - alpha interval (`stat.effect_ci_present`); `stat.effect_orientation` recomputes the estimate from the rows.
2. Guardrails: the same estimator per guardrail; Holm across the family {primary, guardrails} (Holm 1979). `result.family`
   lists every member with its `p` and `p_adjusted`, the primary first, each metric once. The decision rests on the primary's
   Holm-adjusted p, not its raw p. When no test ran on the primary (`method_used: none`), its row carries `p` and `p_adjusted`
   null and the guardrails are Holm-adjusted with the primary's p taken as 1.
3. Report the MDE the achieved sample had at the primary's Holm threshold alpha / m (m = 1 + the number of guardrails, the
   length of `result.family`) and the pre-registered power, so a null result is read against it.
4. Exploratory cuts (segments, secondary metrics) go in a separate, labelled block without corrections and without decisions
   resting on them.
5. Seed every resampling step. Write `result` with every number, the `MethodChoice`, the `prereg` echo and the artifact
   references, then the memo from `skills/stats.test_selection/templates/ab_result.md`: the first sentence is the decision, the
   second the effect with its interval on the business scale. The memo states what the design could detect, what was not tested
   and the limitations (novelty or primacy effects, seasonality in the window, segment heterogeneity).

## Interpretation language

- "B converted 0.35 pp more than A (95 % CI -0.07 to +0.77 pp; p = 0.10). The experiment could detect a lift of 0.6 pp with 80 %
  power, so an effect smaller than that is not excluded."
- Never "no difference"; say "no evidence of a difference at this sample".
- A guardrail that moves against the user is reported before the primary win.

## Pitfalls

Peeking at a fixed-horizon test; switching to a one-sided test after seeing the direction; headlining the best of several
metrics; mixing ramp-up days into the analysis window; analysing sessions when users were randomised (unit mismatch inflates
significance; Deng, Lu & Litz 2017); reading a non-significant interval as "no effect".

## References

Kohavi, Tang & Xu 2020 *Trustworthy Online Controlled Experiments* (ch. 17, 19, 21) · Fabijan et al. 2019 (SRM) · Johari, Koomen, Pekelis & Walsh 2022 (always-valid inference) · Holm 1979 · Delacre, Lakens & Leys 2017 ·
Deng, Lu & Litz 2017 · Wasserstein & Lazar 2016.
