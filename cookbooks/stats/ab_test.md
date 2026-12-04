---
id: stats.ab_test
version: 2.3.4
title: A/B test — design, or confirmatory analysis of a randomised experiment
area: stats
status: stable
tier_min: T1
desk: analyst.statistics
explain:
  plain: "Plans a randomised experiment (how many units, for how long), or analyses a finished one: whether the change made a difference, how big it is, and a range of plausible values. The analysis plan is fixed before the results are seen."
  technical: "Design: the control arm's sample size at alpha divided by one plus the number of guardrails (Holm's strictest step), equal arms, and a duration rounded up to whole weeks. Analysis: an outcome-blind profile with the row, unit-key, two-arm, SRM and stop-rule guards, then test_selector.csv picks the test; the effect and its interval come first, under a pre-registration locked before the outcomes are read."
match:
  intents: [ab_test, experiment_analysis, experiment_design, uplift]
  keywords: [a/b, ab test, variant, control, treatment, lift, conversion, experiment, mde, srm, holdout]
  data_kinds: [tabular.events, tabular.assignments]
  question_kinds: [empirical]
params:
  mode: {type: enum, values: [design, analyze], required: true, description: "design a test (sample size, MDE, duration) or analyse a finished one",
    label: "What to do",
    explain: {plain: "Plan a new experiment (how many units and how long), or analyse one that has finished.",
      technical: "design: the per-arm sample size from the baseline rate or standard deviation, the MDE, sidedness and power at alpha over one plus the number of guardrails, then a duration from the daily units, rounded up to whole weeks; analyze: the outcome-blind profile and guards, a table-chosen test, the effect and its interval."},
    value_labels: {design: "Plan a new experiment", analyze: "Analyse a finished experiment"}}
  unit_column: {type: column_ref, required_if: "params.mode == 'analyze'", description: "the randomisation unit (user, session, device); dq.unique_key gates when it repeats",
    label: "Randomised unit column",
    explain: {plain: "The column that identifies what was randomly assigned, such as a user or a device. Each one should appear once; if one repeats, the run stops and asks you.",
      technical: "The randomisation unit; dq.unique_key gates when a unit appears more than once (sessions analysed where users were randomised inflate significance)."}}
  arm_column: {type: column_ref, required_if: "params.mode == 'analyze'",
    label: "Group column",
    explain: {plain: "The column that says which version each unit saw, for example the control or the new version.",
      technical: "The arm label column; dq.arms_present requires exactly two arms, one of them the control arm."}}
  metric: {type: column_ref, required_if: "params.mode == 'analyze'", description: "the primary metric; binary or continuous per unit",
    label: "Main metric column",
    explain: {plain: "The column with the result you care about most, one value per unit: a yes or no, or a number.",
      technical: "The primary metric, binary or continuous per unit; it is the pre-registration's primary metric and the effect is computed on it, treatment minus control."}}
  control_arm: {type: string, required_if: "params.mode == 'analyze'",
    label: "Control group name",
    explain: {plain: "The value in the group column that marks the control: the version without the change.",
      technical: "The control arm's label; the effect is treatment minus control, and dq.arms_present stops the run when it is not one of the two arms."}}
  alpha: {type: float, default: 0.05, min: 0.001, max: 0.2,
    label: "Significance level",
    explain: {plain: "The false-alarm rate you accept: how often the test would report a difference when there is none. A smaller value is stricter and needs more data.",
      technical: "The type I error rate, locked in the pre-registration. With guardrails, the decision uses the primary's Holm-adjusted p over the family of the primary and the guardrails, and the design sizes the primary at Holm's strictest threshold, this level divided by one plus the number of guardrails."}}
  sided: {type: enum, values: [two, one_greater, one_less], default: two,
    label: "Which direction counts",
    explain: {plain: "Whether a change in either direction counts, or only an increase, or only a decrease. Decide before you see any results.",
      technical: "The alternative hypothesis on treatment minus control, locked in the pre-registration and used by the design's critical value; a one-sided test reports a one-sided p."},
    value_labels: {two: "Either direction", one_greater: "Only an increase", one_less: "Only a decrease"}}
  power: {type: float, default: 0.8, min: 0.5, max: 0.99,
    label: "Target power",
    explain: {plain: "How likely the experiment is to detect the smallest effect you care about, if it is real. A plan is sized for it, and higher needs more units; an analysis states the smallest effect its sample could detect with this chance.",
      technical: "The target power at the MDE: the design is sized for it and stat.power_recomputed checks it. In an analysis it is locked in the pre-registration as target_power, and stat.power_reported fails an MDE at the achieved n stated at another power; power computed from the observed effect is never reported."}}
  mde: {type: float, min: 0, required_if: "params.mode == 'design'", description: "absolute minimum detectable effect on the metric scale",
    label: "Smallest effect worth detecting",
    explain: {plain: "Design only: the smallest change in the metric that would matter to you, in the metric's own units (for a rate, as a difference of fractions). The plan sizes the experiment to detect it.",
      technical: "The absolute minimum detectable effect on the metric scale; the sample size grows roughly with one over its square (exactly so for a continuous metric)."}}
  metric_type: {type: enum, values: [binary, continuous], required_if: "params.mode == 'design'", description: "design mode: the primary metric's scale; binary uses baseline_rate, continuous uses sd",
    label: "Kind of metric",
    explain: {plain: "Design only: whether the metric is a yes-or-no outcome, like a purchase, or a number, like revenue.",
      technical: "The variance term of the design: binary uses the baseline rate, continuous uses the standard deviation."},
    value_labels: {binary: "Yes or no (a rate)", continuous: "A number (an average)"}}
  baseline_rate: {type: float, min: 0, max: 1, required_if: "params.mode == 'design' and params.metric_type == 'binary'",
    forbidden_if: "params.metric_type != 'binary'",
    label: "Current rate",
    explain: {plain: "Design only, yes-or-no metric: how often the outcome happens today, as a fraction between zero and one.",
      technical: "The control arm's proportion in the design's binomial variance; the treatment proportion is it plus or minus the MDE, by the sidedness."}}
  sd: {type: float, min: 0, required_if: "params.mode == 'design' and params.metric_type == 'continuous'",
    forbidden_if: "params.metric_type != 'continuous'", description: "design mode, continuous metric: the per-unit standard deviation the design assumes; it must be above 0 (sd 0 is refused at the check)",
    label: "Standard deviation",
    explain: {plain: "Design only, number metric: how much the metric varies from unit to unit, in its own units. It must be above zero.",
      technical: "The per-unit standard deviation the design assumes, in the variance term sd squared times one plus one over the ratio; a value of zero is refused at the check."}}
  daily_units: {type: int, min: 1, required_if: "params.mode == 'design'", description: "design mode: the new randomisation units that enter the experiment per day, all arms together; the duration is n_total over it, rounded up to whole weeks",
    label: "New units per day",
    explain: {plain: "Design only: how many new units, such as users, would enter the experiment each day, all groups together. A user who comes back counts once, so this is not your daily visits or daily active users. The plan turns the sample size into days with it, rounded up to whole weeks.",
      technical: "The arrival rate of new randomisation units over all arms; a returning unit counts once, on its first day. The duration is n_total over it, rounded up to whole weekly cycles, and stat.power_recomputed recomputes it."}}
  planned_ratios: {type: "list[float]", default: null, description: "planned allocation per arm; null = equal",
    label: "Planned split between groups (optional)",
    explain: {plain: "Leave it empty: the groups are planned and checked as an equal split. An unequal split is not supported yet.",
      technical: "The planned allocation per arm, checked by stat.srm's sample ratio mismatch test and by the design. v2 supports equal allocation only: unequal entries are refused in both modes (ratios_need_arm_names), because a list cannot name the arms."}}
  guardrails: {type: column_list, default: [],
    label: "Guardrail metric columns",
    explain: {plain: "Other metrics that must not get worse, such as refunds or page load time. Each one makes the main test a little stricter.",
      technical: "Secondary metrics tested as guardrails; Holm's step-down correction runs over the primary and the guardrails, and the design sizes the primary at alpha divided by one plus their number, so the sample size grows with them."}}
  stop_rule: {type: enum, values: [fixed_horizon], default: fixed_horizon,
    label: "When the experiment stops",
    explain: {plain: "The experiment runs for its planned length and is analysed once at the end. Stopping early at a good-looking result is not allowed.",
      technical: "Fixed-horizon stopping, locked in the pre-registration; stat.stop_rule_respected gates when the planned days were not run. No sequential design is offered."},
    value_labels: {fixed_horizon: "Run the planned days, then analyse once"}}
  time_column: {type: column_ref, default: null, description: "the column that holds the day (an integer day index or a date) of each row; stat.stop_rule_respected reads it",
    label: "Day column (optional)",
    explain: {plain: "The column that says on which day each row happened, as a day number or a date. It lets the run check that the experiment ran for the planned days.",
      technical: "Read by stat.stop_rule_respected to count the days run against planned_days; empty leaves the horizon unverified."}}
  planned_days: {type: int, default: null, min: 1, max: 365, description: "the planned length of a fixed-horizon test in days; null leaves the horizon unverified (a warning)",
    label: "Planned length in days (optional)",
    explain: {plain: "How many days the experiment was planned to run. Leave it empty and the run cannot confirm that it ran its full length, and it warns you.",
      technical: "The fixed horizon in days; with the day column, stat.stop_rule_respected gates an experiment that stopped early. Empty leaves the horizon unverified, a warning."}}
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
  target_power: $params.power                         # a locked field: the analysis states its MDE at it (stat.power_reported)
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
      - {check: stat.power_recomputed, args: {tolerance: 0.02, guardrails: $params.guardrails, metric_type: $params.metric_type, alpha: $params.alpha, power: $params.power, sided: $params.sided, mde: $params.mde, baseline_rate: $params.baseline_rate, sd: $params.sd, planned_ratios: $params.planned_ratios, daily_units: $params.daily_units}, on_fail: retry}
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
      - {check: stat.power_reported, args: {alpha: $params.alpha, power: $params.power}, on_fail: warn}
      - {check: repro.seeded, on_fail: warn}
      - {check: report.numbers_traced, on_fail: retry}
      - {check: report.citations_resolve, on_fail: retry}
      - {check: report.limitations_present, on_fail: retry}
      - {check: report.prereg_adherence, on_fail: gate}
      - {check: critic, rubric: skills/stats.test_selection/rubrics/ab.v1.md, min_score: 0.7, blocking: true}
    # T1 0.21: the most V011 allows under the 0.25 T1 ceiling; T2 0.60: one attempt cost 0.19 live, plus a fix round (L-168)
    budget: {usd: {T1: 0.21, T2: 0.60}, tokens: 80000, wall_s: 150, tool_calls: 12, sandbox_cpu_s: 200}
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
  - {version: 2.1.1, date: 2026-11-24, note: "plain and technical explanations, plain labels and value labels for the cookbook and every param (ADR-0018 3.1, M5a Revision 21); display only: no prompt, compiler stage or decision table reads them, so the plan is unchanged"}
  - {version: 2.2.0, date: 2026-11-25, note: "L-155 follow-up: the analysis's power is wired: locked in the pre-registration as target_power and bound to stat.power_reported, which fails an MDE stated at another power (it was bound by no step, and its texts said so); a design declares daily_units (required_if design), the new units a day over all arms, and stat.power_recomputed recomputes duration_days as 7 ceil(n_total / (7 daily_units)) (the design converted n into days from a traffic no param held); the design spec records daily_units (ab_design.v1) and the duration is the required n_total's; a spec that disagrees with the params is told their registered values (the design step is shown no params); the daily_units plain text says it is not daily visits or daily active users; the power texts say what now reads it"}
  - {version: 2.3.0, date: 2026-11-26, note: "M5b Revision 16's open root fix and its addendum A (wave 25b): the design step is shown its registered design, the args stat.power_recomputed is bound to, in the contract's # Design params section (the runtime adds it; under redacted a guardrail shows its column alias, which the check maps back), and the design procedure tells the executor to read it there; stat.power_recomputed binds the metric_type param, which picks its formula (it derived continuous from sd set), so a binary design with sd set, or a continuous one with baseline_rate set, is spec_invalid (reason metric_type); step 1 names the metric type and its baseline"}
  - {version: 2.3.1, date: 2026-11-26, note: "the lead's forbidden_if ruling (M3a 2.4 note of 2026-11-26): baseline_rate declares forbidden_if metric_type != 'binary' and sd forbidden_if metric_type != 'continuous', so the compiler refuses a baseline the metric type does not use (C003, naming the param) where stat.power_recomputed's spec_invalid (reason metric_type) was the only guard; the check stays the backstop"}
  - {version: 2.3.2, date: 2026-12-01, note: "C1 demo preflight, L-167: analyze step 2 names the family member shape {metric, p, p_adjusted}, the metric names from PREREG and what family[0] repeats; step 3 says p0 is the pooled rate (no mde_baseline_rate is locked); step 5 requires a ## Pre-registration section in the memo"}
  - {version: 2.3.3, date: 2026-12-03, note: "L-168: the analyze step's usd cap is 0.21 (was 0.20), the most V011 allows under the 0.25 T1 ceiling: live demo (b) spent 0.15 on two analyst turns and was refused the third, it needed 0.2022 for that turn; a per-tier step cap (T2 has 1.20) is a contract change left for after C1"}
  - {version: 2.3.4, date: 2026-12-04, note: "L-168: the analyze step's usd cap is per tier (M3a Revision 2), {T1: 0.21, T2: 0.60}: live demo (b) run 2 on 2.3.3 spent 0.1875 on one attempt (4 calls, a recreated kernel) and had no room for its fix round; T1 keeps the most V011 allows under the 0.25 ceiling. Analyze step 2 says family[0] carries estimate and method_used (stat.multiplicity_applied failed a row without estimate), and new step 6 says how the memo writes numbers so report.numbers_traced passes (the adjusted p as Holm-adjusted <value>, never p = <value>: p_adjusted is not a p key; one claim per anchor; no bare numerals)"}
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

1. Read the registered design in your contract's `# Design params` section, the values `stat.power_recomputed` is bound to: the
   `metric_type` and its baseline (`baseline_rate` for a binary metric, `sd` for a continuous one), the absolute `mde`, `alpha`,
   `sided`, `power`, `guardrails` and `daily_units`. The spec repeats them, and `stat.power_recomputed` fails a spec that disagrees; under `redacted` a guardrail is shown, and written in the spec, as its `col_` alias. The control arm's n is
   `(z(1 - alpha/(s m)) + z(power))^2 * V / mde^2` with s = 2 for a two-sided test and m = 1 + the number of guardrails: alpha / m
   is the primary's Holm threshold (Holm 1979), so the spec lists its `guardrails`; for a binary metric
   `V = p1 (1 - p1) + p2 (1 - p2) / ratio` with `p2 = baseline - mde` for `one_less` and `baseline + mde` otherwise, for a continuous metric `V = sd^2 (1 + 1/ratio)`
   (Kohavi, Tang & Xu 2020, ch. 17). v2 sizes an equal allocation: the spec's `ratio` is 1, and `planned_ratios` with unequal
   entries is `error` (`ratios_need_arm_names`, as `stat.srm`; unequal allocation is M5b §13 item 9).
   `stat.power_recomputed` recomputes the control arm's n and fails a spec more than 2 % away.
2. Convert the total n into days at `daily_units` new units a day, all arms together (a returning unit counts once), rounded
   **up to whole weekly cycles** so weekday effects are balanced: `duration_days = 7 ceil(n_total / (7 daily_units))`, which
   `stat.power_recomputed` recomputes from the spec's `n_total`.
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
   lists every member as `{metric, p, p_adjusted}`, the primary first, each metric once; `metric` is the column name as `PREREG`
   gives it (`primary_metric` first, then each of `guardrails` in order). `family[0]` also carries `estimate` and
   `method_used`: it is `{metric, p, p_adjusted, estimate, method_used}` with `p`, `estimate` (when numeric) and `method_used`
   equal to `result.p`, `result.estimate` and `result.method_used` (`stat.multiplicity_applied` compares each and fails a
   primary row without `estimate`). The decision rests on the primary's
   Holm-adjusted p, not its raw p. When no test ran on the primary (`method_used: none`), its row carries `p` and `p_adjusted`
   null and the guardrails are Holm-adjusted with the primary's p taken as 1.
3. Report the MDE the achieved sample had at the primary's Holm threshold alpha / m (m = 1 + the number of guardrails, the
   length of `result.family`) and the pre-registered `target_power` (`stat.power_reported` fails another power), so a null
   result is read against it. For a binary metric `p0` is the two arms' pooled rate; this plan locks no `mde_baseline_rate`.
4. Exploratory cuts (segments, secondary metrics) go in a separate, labelled block without corrections and without decisions
   resting on them.
5. Seed every resampling step. Write `result` with every number, the `MethodChoice`, the `prereg` echo and the artifact
   references, then the memo from `skills/stats.test_selection/templates/ab_result.md`: the first sentence is the decision, the
   second the effect with its interval on the business scale. The memo has a `## Pre-registration` section, written from
   `PREREG`, naming the primary metric, H1's alpha and sidedness, `holm`, and the stop rule (`report.prereg_adherence` gates
   on it). The memo states what the design could detect, what was not tested
   and the limitations (novelty or primacy effects, seasonality in the window, segment heterogeneity).
6. Numbers in the memo (`report.numbers_traced`): every number comes from `result` and is followed by its own anchor `[^id]`,
   with one claim per anchor whose source points at that value; an anchor with no claim fails. A count or rate you want to
   print (each arm's rate, `n`) goes into `result` first. Write the Holm-adjusted p as `Holm-adjusted <value> [^id]` on
   `/family/0/p_adjusted`, never `p = <value>`: a number after `p =` traces only to a key `p`, `p_value`, `pvalue` or one
   ending in `_p`, and `p_adjusted` is none of them; the raw p is `p = <value> [^id]` on `/p`. Alpha and power are digits
   only in `## Pre-registration`; elsewhere name them (the Holm threshold, the registered power). Write no other numeral:
   the interval's level only right before `CI`, zero as a word, and no diagnostic (an expected count) unless it is in
   `result` with a claim.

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
