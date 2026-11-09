---
id: stats.robustness_check
version: 0.1.0
title: Robustness check — a pre-registered specification curve around a primary result
area: stats
status: draft
tier_min: T2
desk: analyst.statistics
match:
  intents: [robustness_check, sensitivity_analysis, specification_curve, does_it_hold_up]
  keywords: [robust, robustness, sensitivity, hold up, specification, alternative specifications, outliers, does the result depend on, multiverse]
  data_kinds: [tabular.any, result.json]
  question_kinds: [empirical]
params:
  claim_type: {type: enum, values: [mean_difference, proportion_difference, regression_coefficient, causal_ate, forecast_accuracy, model_metric, correlation], required: true}
  design: {type: enum, values: [randomised, observational, did], required: true}
  primary_metric: {type: column_ref, required: true, description: "the outcome (or accuracy metric) of the primary result"}
  primary_spec: {type: object, required: true, description: "the primary, pre-registered specification: estimator, sample rule, covariates, outlier rule, window, se method"}
  treatment_column: {type: column_ref, default: null}
  covariates: {type: column_list, default: []}
  time_column: {type: column_ref, default: null}
  cluster_column: {type: column_ref, default: null}
  alpha: {type: float, default: 0.05, min: 0.001, max: 0.2}
  n_permutations: {type: int, default: 2000, min: 200, max: 20000}
requires:
  - {name: data, kind: dataset.tabular, contract: tabular.v1}
  - {name: primary_result, kind: result.json}
produces:
  - {name: spec_list, kind: spec.json, schema: spec_list.v1}
  - {name: spec_results, kind: result.json, schema: spec_results.v1, deliverable: true}
  - {name: robustness_appendix, kind: report.md, deliverable: true}
preregistration:
  confirmatory_when: "true"
  primary_metric: $params.primary_metric
  hypotheses:
    - {id: H1, claim: "the primary specification's estimate on $params.primary_metric keeps its sign and excludes the null across the locked specification list", family: $params.primary_spec.estimator, alpha: $params.alpha, sided: two}
  multiplicity: none
  stop_rule: fixed_horizon
  baselines: []
  outcome_blind_profile: true
skills: [stats.robustness, stats.test_selection]
steps:
  - id: family
    kind: tool
    tool: tables.evaluate
    args:
      table: skills/stats.robustness/tables/robustness_family.csv
      inputs:
        claim: {type: $params.claim_type, design: $params.design}
        data: {clustered: $params.cluster_column != null, time_indexed: $params.time_column != null}
    outputs: [{name: family, kind: method_choice.json, schema: method_choice.v1}]
  - id: specify
    kind: agent_task
    agent: analyst
    desk: statistics
    skills: [stats.robustness]
    depends_on: [family]
    inputs: [{name: family, from: family.family}, {name: primary_result}]
    outputs: [{name: spec_list, kind: spec.json, schema: spec_list.v1}]
    tools: [artifact.read, artifact.write, knowledge.ask, ask_owner]
    side_effect_max: L0
    acceptance:
      - {check: schema.json, args: {schema: spec_list.v1}, on_fail: retry}
      - {check: schema.method_choice_within_options, args: {choice: $steps.family.family}, on_fail: retry}
      - {check: robust.specs_non_redundant, on_fail: retry, blocking: true}
      - {check: robust.specs_min_count, args: {min: $steps.family.family.out.min_specs}, on_fail: retry}
      - {check: robust.primary_in_list, args: {primary: $params.primary_spec}, on_fail: retry, blocking: true}
    budget: {usd: 0.15, tokens: 50000, wall_s: 240, tool_calls: 8}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 60, p90_s: 180}
  - id: run_specs
    kind: agent_task
    agent: analyst
    desk: statistics
    skills: [stats.robustness, stats.test_selection]
    depends_on: [specify]
    requires_lock: true
    inputs: [{name: data}, {name: spec_list, from: specify.spec_list}, {name: family, from: family.family}]
    outputs:
      - {name: spec_results, kind: result.json, schema: spec_results.v1}
      - {name: curve, kind: figure.png}
    tools: [artifact.read, artifact.write, sandbox.exec, knowledge.ask, prereg.deviate]
    side_effect_max: L1
    acceptance:
      - {check: robust.specs_preregistered, on_fail: gate, blocking: true}
      - {check: robust.all_specs_run, on_fail: retry, blocking: true}
      - {check: robust.sign_share_reported, on_fail: retry}
      - {check: stat.prereg_followed, on_fail: gate}
      - {check: stat.effect_ci_present, on_fail: retry}
      - {check: repro.seeded, on_fail: warn}
    budget: {usd: 0.60, tokens: 160000, wall_s: 1500, tool_calls: 30}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 300, p90_s: 900}
  - id: appendix
    kind: agent_task
    agent: reporter
    depends_on: [run_specs]
    inputs:
      - {name: spec_results, from: run_specs.spec_results}
      - {name: spec_list, from: specify.spec_list}
      - {name: family, from: family.family}
      - {name: primary_result}
    outputs: [{name: robustness_appendix, kind: report.md}]
    tools: [artifact.read, evidence.lookup, report.render]
    side_effect_max: L1
    acceptance:
      - {check: report.numbers_traced, on_fail: retry}
      - {check: report.claims_cited, on_fail: retry}
      - {check: report.citations_resolve, on_fail: retry}
      - {check: report.prereg_adherence, on_fail: gate}
      - {check: report.limitations_present, on_fail: retry}
      - {check: robust.primary_unchanged, on_fail: retry, blocking: true}
      - {check: critic, rubric: skills/stats.robustness/rubrics/robustness.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.20, tokens: 60000, wall_s: 240, tool_calls: 6}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 60, p90_s: 150}
budgets:
  T2: {usd: 1.20, wall_s: 2400}
  T3: {usd: 3.00, wall_s: 5400}
eta_priors:
  family: {p50_s: 2, p90_s: 5}
  specify: {p50_s: 60, p90_s: 180}
  run_specs: {p50_s: 300, p90_s: 900}
  appendix: {p50_s: 60, p90_s: 150}
knowledge:
  noetrix_queries: ["specification curve analysis", "multiverse analysis", "garden of forking paths researcher degrees of freedom", "cluster robust standard errors few clusters", "placebo test difference in differences"]
  argus: never
goldens: [goldens/robust_known_stable.yaml, goldens/robust_fragile_trap.yaml]
changelog:
  - {version: 0.1.0, date: 2026-11-10, note: "DRAFT (Fable review): first version; the pack stats.robustness is drafted beside it"}
---

# Robustness check

**Status: DRAFT proposal, not in `cookbooks/`.** See
`docs/proposals/2026-11-10-fable/03-cookbooks-skills/catalogue-gaps.md` §1.4.

## Purpose

A result is robust when the reasonable alternative ways of computing it agree.
The catalogue has nothing that tests this; `stats.ab_test`'s pitfalls (lines
253–254) warn against re-running variants until one agrees, which is exactly the
danger an unstructured "sensitivity check" creates. This cookbook does the
opposite: the specification list is fixed from a table and locked *before any of
it runs*, every specification runs and is reported, the primary stays the
headline, and inference about the whole curve is drawn only where the design
allows it (randomisation, or placebo tests for difference-in-differences).

Recipe seed: *"The A/B result looks good. Does it hold up if we drop the
outliers, use the median, or exclude the first two days?"*

## When to use, when not

Use it after a confirmatory result when the owner, a reviewer or the critic asks
whether it depends on analysis choices; attach the appendix to the decision memo.
Use it for a regression coefficient, a causal estimate, a forecast accuracy
claim or a model metric as well as for A/B differences.

Do not use it to rescue a null result ("one of eight specifications is
significant"), to pick a specification (the primary is fixed and pre-registered
elsewhere), or on an observational design to claim that agreement across
specifications makes the estimate causal: shared bias moves every specification
together (the `descriptive_only` rows).

## Procedure

Decision table: `skills/stats.robustness/tables/robustness_family.csv` (claim type,
design, clustering, time index → families to vary, minimum count, summary form,
inference kind, what is forbidden). Deterministic checks:
`robust.specs_non_redundant`, `robust.specs_preregistered`,
`robust.all_specs_run`, `robust.sign_share_reported`, `robust.primary_unchanged`,
plus the platform `stat.prereg_followed` and `report.prereg_adherence`.

### `family` (table lookup)

The row names the families to vary (estimator, outlier rule, covariate sets,
sample windows, standard-error method, ...), the minimum number of specifications,
and whether joint inference is allowed.

### `specify`

1. Resolve every combination the row names into a concrete specification; the
   primary specification must be one of them (`robust.primary_in_list`).
2. Refuse duplicates (`robust.specs_non_redundant`); label the variants that
   change the estimand (trimming, winsorising) as such.
3. Write `spec_list.json` with its digest (canonical JSON). The step runs
   before the plan gate; the digest must be part of what the gate locks (see
   Format notes).

### `run_specs` (requires the lock)

1. Run each specification with a fixed seed; record `estimate`, `ci_low`,
   `ci_high`, or `failed` with the reason. Nothing is dropped silently
   (`robust.all_specs_run`).
2. The list that ran must equal the locked list (`robust.specs_preregistered`;
   a mismatch opens a gate; an owner-approved change is a `prereg.deviate` event).
3. Summarise: same-sign share, zero-excluding share, median, primary rank
   (`robust.sign_share_reported`).
4. Joint inference only when the row says so: under randomisation, re-randomise
   the assignment `n_permutations` times, recompute the curve each time, and
   report the share of permuted curves at least as extreme (by median estimate
   and by zero-excluding share) as the observed one (Simonsohn, Simmons & Nelson
   2020). For DiD, placebo treatment dates and placebo units.

### `appendix`

From `skills/stats.robustness/templates/robustness_appendix.md`: the primary
first, the summary line, the curve figure, the full table, failures with reasons,
estimand-changing variants named.

## Interpretation language

- "Across 12 pre-registered specifications, 11 share the primary's sign and 9
  exclude zero; the median is 0.31 against the primary 0.34, which ranks 8 of 12."
- Randomised only: "the observed curve is more extreme than 97 % of 2000
  re-randomised curves."
- Observational: "agreement across specifications says the result does not
  hinge on these analysis choices; it says nothing about unmeasured confounding."
- Never "the robust specification shows", never a re-ranked headline.

## Pitfalls

| Failure mode | What goes wrong | Caught by |
|---|---|---|
| Forking paths | specifications added or edited after seeing results | `robust.specs_preregistered` (digest, gate) |
| Cherry-picked curve | an inconvenient specification "did not converge" and vanishes | `robust.all_specs_run` |
| Headline swap | the memo leads with the specification that looks best | `robust.primary_unchanged`; `report.prereg_adherence` |
| Padding | near-duplicate specifications inflate the agreeing share | `robust.specs_non_redundant` |
| Causal over-reach | "robust across specifications, therefore causal" on observational data | the table's `descriptive_only` inference; rubric |
| Estimand drift | a trimmed-mean difference presented as the same quantity | the estimand label in `spec_list`; rubric |
| Clustered data, naive SEs | every specification over-confident in the same way | the `regression_clustered` row forces cluster-robust SEs in every specification |

### For the methodologist

1. Confirm joint inference stays off for observational curves and the placebo
   rule for DiD.
2. The minimum counts (4–10 per family) are conventions.
3. Whether the permutation test should condition on the primary's sign.

### Format notes

- `PreregSpec` (cookbook.v1.json) has no field for a locked artifact digest, so
  the spec-list digest has nowhere to live in the pre-registration today; the
  check `robust.specs_preregistered` compares `spec_list.digest` with what
  `run_specs` ran, which is only as strong as the plan gate's snapshot of
  `spec_list`. Proposal: a `locked_artifacts: [spec_list]` field on `PreregSpec`
  at M6 (a contract addition, not a CONSENSUS change). Until then the
  `hypotheses.H1.claim` text carries the digest as a workaround.
- `robust.specs_min_count` and `robust.primary_in_list` are plan-reading checks
  (platform, M5-D4), described in the pack's `checks.yaml` comments.

## References

- Simonsohn, U., Simmons, J. P. & Nelson, L. D. (2020). Specification curve analysis. *Nature Human Behaviour* 4:1208–1214.
- Steegen, S., Tuerlinckx, F., Gelman, A. & Vanpaemel, W. (2016). Increasing transparency through a multiverse analysis. *Perspect. Psychol. Sci.* 11(5):702–712.
- Gelman, A. & Loken, E. (2014). The statistical crisis in science. *American Scientist* 102(6):460.
- Bertrand, M., Duflo, E. & Mullainathan, S. (2004). How much should we trust differences-in-differences estimates? *QJE* 119(1):249–275.
- Cameron, A. C., Gelbach, J. B. & Miller, D. L. (2008). Bootstrap-based improvements for inference with clustered errors. *Rev. Econ. Stat.* 90(3):414–427.
- Nosek, B. A., Ebersole, C. R., DeHaven, A. C. & Mellor, D. T. (2018). The preregistration revolution. *PNAS* 115(11):2600–2606.
