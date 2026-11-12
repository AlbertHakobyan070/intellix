---
id: stats.ab_test
version: 1.2.1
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
  unit_column: {type: column_ref, required: true, description: "the randomisation unit (user, session, device)"}
  arm_column: {type: column_ref, required_if: "params.mode == 'analyze'"}
  metric: {type: column_ref, required_if: "params.mode == 'analyze'", description: "the primary metric; binary or continuous per unit"}
  control_arm: {type: string, required_if: "params.mode == 'analyze'"}
  alpha: {type: float, default: 0.05, min: 0.001, max: 0.2}
  sided: {type: enum, values: [two, one_greater, one_less], default: two}
  power: {type: float, default: 0.8, min: 0.5, max: 0.99}
  mde: {type: float, min: 0, required_if: "params.mode == 'design'", description: "absolute minimum detectable effect on the metric scale"}
  baseline_rate: {type: float, min: 0, required_if: "params.mode == 'design'"}
  planned_ratios: {type: "list[float]", default: null, description: "planned allocation per arm; null = equal"}
  guardrails: {type: column_list, default: []}
  covariate_for_cuped: {type: column_ref, default: null, description: "a pre-experiment covariate of the metric; enables CUPED"}
  stop_rule: {type: enum, values: [fixed_horizon, sequential_msprt], default: fixed_horizon}
  bayesian: {type: bool, default: false, description: "add a Beta-Binomial / Normal posterior and an expected-loss decision (stats.bayesian_ab)"}
requires:
  - {name: events, kind: dataset.tabular, contract: tabular.v1, when: "params.mode == 'analyze'"}
produces:
  - {name: design_spec, kind: spec.json, schema: ab_design.v1, deliverable: true, when: "params.mode == 'design'"}
  - {name: srm, kind: result.json, schema: srm.v1, when: "params.mode == 'analyze'"}
  - {name: analysis, kind: result.json, schema: ab_result.v1, when: "params.mode == 'analyze'"}
  - {name: decision_memo, kind: report.md, deliverable: true}
preregistration:
  confirmatory_when: "params.mode == 'analyze'"
  primary_metric: $params.metric
  hypotheses:
    - {id: H1, claim: "the treatment arms differ from $params.control_arm on $params.metric", family: $steps.select.method.test, alpha: $params.alpha, sided: $params.sided}
  multiplicity: holm
  guardrails: $params.guardrails
  stop_rule: $params.stop_rule
  baselines: [naive_difference]
  outcome_blind_profile: true
skills: [stats.test_selection, stats.power, stats.experiment_design]
steps:
  - id: profile
    kind: tool
    when: "params.mode == 'analyze'"
    tool: profiler.profile
    args: {dataset: $inputs.events, outcome_blind: true, arm_column: $params.arm_column, unit_column: $params.unit_column, outcome_column: $params.metric}
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]
    acceptance:
      - {check: dq.rows_min, args: {min: 100}, on_fail: abort}
      - {check: dq.unique_key, args: {key: $params.unit_column}, on_fail: gate}
      - {check: dq.arms_present, args: {arm_column: $params.arm_column, min_arms: 2}, on_fail: abort}
    budget: {wall_s: 120, sandbox_cpu_s: 30}
    eta_prior: {p50_s: 30, p90_s: 90}
  - id: design
    kind: agent_task
    when: "params.mode == 'design'"
    agent: analyst
    desk: statistics
    skills: [stats.power, stats.experiment_design]
    outputs: [{name: design_spec, kind: spec.json, schema: ab_design.v1}]
    tools: [sandbox.exec, artifact.write, knowledge.ask]
    side_effect_max: L1
    acceptance:
      - {check: stat.power_recomputed, args: {tolerance: 0.02}, on_fail: retry}
      - {check: repro.seeded, on_fail: warn}
    budget: {usd: 0.15, tokens: 60000, wall_s: 300, tool_calls: 10}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 60, p90_s: 150}
  - id: srm
    kind: agent_task
    when: "params.mode == 'analyze'"
    agent: analyst
    desk: statistics
    skills: [stats.test_selection]
    depends_on: [profile]
    inputs: [{name: events}, {name: profile, from: profile.profile}]
    outputs: [{name: srm, kind: result.json, schema: srm.v1}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: stat.srm, args: {alpha: 0.001, planned_ratios: $params.planned_ratios}, on_fail: gate}
    budget: {usd: 0.10, tokens: 40000, wall_s: 180, tool_calls: 8}
    retry: {max_attempts: 2, on: [transient], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 45, p90_s: 120}
  - id: select
    kind: tool
    when: "params.mode == 'analyze'"
    tool: tables.evaluate
    depends_on: [profile]
    args:
      table: skills/stats.test_selection/tables/test_selector.csv
      inputs:
        profile: {outcome: {type: $profile.outcome.type}, n_min: $profile.arms.n_min, skew_severe: $profile.outcome.skew_severe, min_expected_count: $profile.outcome.min_expected_count}
        design: {groups: $profile.arms.k, paired: false}
    outputs: [{name: method, kind: method_choice.json, schema: method_choice.v1}]
  - id: analyze
    kind: agent_task
    when: "params.mode == 'analyze'"
    agent: analyst
    desk: statistics
    skills: [stats.test_selection, {id: stats.bayesian_ab, when: "params.bayesian == true"}]
    depends_on: [srm, select]
    inputs: [{name: events}, {name: profile, from: profile.profile}, {name: method, from: select.method}, {name: srm, from: srm.srm}]
    outputs:
      - {name: analysis, kind: result.json, schema: ab_result.v1}
      - {name: effect_plot, kind: figure.png}
    tools: [sandbox.exec, artifact.write, knowledge.ask]
    side_effect_max: L1
    acceptance:
      - {check: stat.method_matches_choice, args: {choice: $steps.select.method}, on_fail: retry}
      - {check: stat.effect_ci_present, on_fail: retry}
      - {check: stat.multiplicity_applied, args: {family: [$params.metric, $params.guardrails], method: holm}, on_fail: retry}
      - {check: stat.power_reported, on_fail: warn}
      - {check: stat.stop_rule_respected, args: {rule: $params.stop_rule}, on_fail: gate}
      - {check: repro.seeded, on_fail: warn}
      - {check: critic, rubric: skills/stats.test_selection/rubrics/ab.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.40, tokens: 150000, wall_s: 600, tool_calls: 20}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 180, p90_s: 480}
  - id: memo
    kind: agent_task
    agent: reporter
    depends_on: [analyze, design]
    inputs:
      - {name: analysis, from: analyze.analysis, optional: true}
      - {name: srm, from: srm.srm, optional: true}
      - {name: method, from: select.method, optional: true}
      - {name: design_spec, from: design.design_spec, optional: true}
    outputs: [{name: decision_memo, kind: report.md}]
    tools: [artifact.read, evidence.lookup, report.render]
    side_effect_max: L1
    acceptance:
      - {check: report.numbers_traced, on_fail: retry}
      - {check: report.claims_cited, on_fail: retry}
      - {check: report.prereg_adherence, on_fail: gate}
      - {check: report.limitations_present, on_fail: retry}
    budget: {usd: 0.20, tokens: 60000, wall_s: 240, tool_calls: 6}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 60, p90_s: 150}
budgets:
  T1: {usd: 0.30, wall_s: 600}
  T2: {usd: 1.20, wall_s: 1800}
eta_priors:
  profile: {p50_s: 30, p90_s: 90}
  design: {p50_s: 60, p90_s: 150}
  srm: {p50_s: 45, p90_s: 120}
  analyze: {p50_s: 180, p90_s: 480}
  memo: {p50_s: 60, p90_s: 150}
knowledge:
  noetrix_queries: ["sample ratio mismatch diagnosis", "two proportion confidence interval Newcombe", "CUPED variance reduction", "always valid sequential test peeking", "minimum detectable effect power analysis proportions"]
  argus: never
goldens: [goldens/ab_known_lift.yaml, goldens/ab_no_effect.yaml, goldens/ab_srm_trap.yaml, goldens/ab_peeking_trap.yaml, goldens/ab_design_known_n.yaml]
changelog:
  - {version: 1.2.0, date: 2026-11-01, note: "pre-registration block, outcome-blind profiling, table-driven method choice, CUPED and sequential options"}
  - {version: 1.2.1, date: 2026-11-12, note: "grant lines follow the M5 agent profiles (M5a W0c: tool names renamed or removed)"}
---

# A/B test

## Purpose

Design a randomised experiment that can detect the effect the owner cares
about, or analyse a finished one so that the decision rests on an effect
estimate with an interval, computed under a plan that was fixed before the
outcomes were seen. The cookbook exists to stop the three classic failures:
analysing an experiment whose randomisation was broken (SRM), choosing the test
after seeing the data, and stopping at the first significant look.

## When to use, when not

Use it when units were **randomly assigned** to arms by the owner's system. Do
not use it for observational comparisons (`causal.observational_ate`), for
experiments with interference between units (marketplaces, social graphs —
needs cluster designs, outside v1), or for more than one primary metric (pick
one; the others are guardrails or exploratory).

## Procedure

### `design` (mode = design)

1. Fix the primary metric and its baseline (`baseline_rate`), the absolute MDE,
   α, sidedness and power. For a binary metric the sample per arm is
   n = (z₁₋α/₂ + z₁₋β)² · [p₁(1−p₁) + p₂(1−p₂)] / (p₂−p₁)²; for a continuous metric
   replace the bracket with 2σ² (Kohavi, Tang & Xu 2020, ch. 17). Compute with
   `statsmodels.stats.power` and **re-derive it independently** with the closed
   form (`stat.power_recomputed` compares the two within 2 %).
2. Convert n into a duration from the expected traffic, rounded **up to whole
   weekly cycles** so that weekday effects are balanced.
3. If `covariate_for_cuped` is available, report the variance reduction CUPED
   would bring (1−ρ²) and the shorter duration (Deng, Xu, Kohavi & Walker 2013).
4. If `stop_rule == sequential_msprt`, say so in the design: the test will use an
   always-valid p-value (mixture SPRT; Johari, Koomen, Pekelis & Walsh 2022) and
   may stop early, at the cost of a larger maximal sample.
5. Write `design_spec` (metric, arms, ratios, n per arm, duration, α, power, MDE,
   stop rule, guardrails) — it becomes the pre-registration when the analysis
   run starts.

### `profile` (mode = analyze, outcome-blind)

The profiler reads the events but computes **no outcome-by-arm summary**: arm
sizes, unit uniqueness, missingness, date range, and the outcome's type,
skewness and expected cell counts on the pooled data only. This is what makes
the pre-registration lock meaningful (CONSENSUS D7).

### `srm`

Run `stat.srm` on the per-arm unit counts against `planned_ratios` with α = 0.001
(Fabijan et al. 2019). A failure **gates to the owner**: the memo then contains
the diagnosis (which arm, by how much, from which date the mismatch starts —
re-run the check per day to find it) and no outcome comparison. Common causes:
bot filtering applied after assignment, redirects that lose one arm, logging
drops, ramp-up windows mixed into the analysis period.

### `select`

The test-selector table decides the test, the effect size and the CI method from
the outcome-blind profile (`skills/stats.test_selection/tables/test_selector.csv`).
For a conversion metric with adequate expected counts this is the pooled
two-proportion z test with Newcombe's hybrid-score interval for the risk
difference; for a continuous metric Welch's t with Hedges' g. The `MethodChoice`
is shown at the plan gate with its `why_not`; the owner may pick an alternative,
which is recorded.

### `analyze`

1. Compute the primary effect with the pack's estimator
   (`two_sample.two_proportions` or `two_sample.welch_t`), per treatment arm
   against `control_arm`.
2. With `covariate_for_cuped`: regress the metric on the covariate (pooled,
   pre-experiment covariate only), analyse the adjusted metric
   Y − θ(X − X̄), and report both the raw and the CUPED estimate (Deng et al. 2013).
3. Guardrails: the same estimator per guardrail; Holm across the family {primary,
   guardrails} (Holm 1979). Guardrails are checked for harm, so one-sided
   non-inferiority bounds are acceptable when pre-registered.
4. `stop_rule == fixed_horizon`: confirm the planned horizon was reached; list
   any interim looks that happened (`stat.stop_rule_respected`). `sequential_msprt`:
   compute the always-valid p-value and the confidence sequence.
5. Report the MDE the achieved sample had at the pre-registered α and power, so
   a null result is read against it.
6. `bayesian == true`: add the Beta-Binomial (or Normal) posterior of the lift,
   P(B > A) and the expected loss of each decision (`stats.bayesian_ab`), as a
   decision aid next to the confirmatory estimate, never instead of it.
7. Exploratory cuts (segments, secondary metrics) go in a separate, labelled
   block without corrections and without decisions resting on them.
8. Seed every resampling step; write `analysis` with every number, the
   `MethodChoice`, and the artifact references.

### `memo`

The reporter fills `skills/stats.test_selection/templates/ab_result.md` from the
artifacts. The first sentence is the decision; the second is the effect with its
interval on the business scale (percentage points, revenue per user). The memo
states what the design could detect, what was not tested, and the limitations
(novelty or primacy effects, seasonality in the window, segment heterogeneity).

## Interpretation language

- "B converted 0.35 pp more than A (95 % CI −0.07 to +0.77 pp; p = 0.10). The
  experiment could detect a lift of 0.6 pp with 80 % power, so an effect smaller
  than that is not excluded."
- Never "no difference"; say "no evidence of a difference at this sample".
- A guardrail that moves against the user is reported before the primary win.

## Pitfalls

Peeking at a fixed-horizon test; switching to a one-sided test after seeing the
direction; headlining the best of several metrics; mixing ramp-up days into the
analysis window; analysing sessions when users were randomised (unit mismatch
inflates significance; Deng, Lu & Litz 2017); treating a Bayesian probability of
superiority as a corrected confirmatory result.

## References

Kohavi, Tang & Xu 2020 *Trustworthy Online Controlled Experiments* (ch. 17, 19,
21) · Fabijan et al. 2019 (SRM) · Newcombe 1998 · Deng, Xu, Kohavi & Walker 2013
(CUPED) · Johari, Koomen, Pekelis & Walsh 2022 (always-valid inference) · Holm 1979
· Delacre, Lakens & Leys 2017 · Deng, Lu & Litz 2017 (delta method for ratio
metrics) · Wasserstein & Lazar 2016.
