---
id: bi.metric_change_diagnosis
version: 0.1.0
title: Metric change diagnosis — where a KPI change sits, after the pipeline suspects are cleared
area: bi
status: draft
tier_min: T1
desk: analyst.eda
match:
  intents: [metric_change, why_did_it_drop, why_did_it_spike, kpi_diagnosis, root_cause_metric]
  keywords: [why did, dropped, fell, spiked, jumped, conversion, revenue, dau, retention, kpi, week over week, month over month, what happened, which segment]
  data_kinds: [tabular.events, tabular.aggregates, tabular.timeseries]
  question_kinds: [empirical]
params:
  metric_kind: {type: enum, values: [additive, ratio], required: true, description: "a sum or count, or a numerator over a denominator"}
  value_column: {type: column_ref, required_if: "params.metric_kind == 'additive'"}
  numerator_column: {type: column_ref, required_if: "params.metric_kind == 'ratio'"}
  denominator_column: {type: column_ref, required_if: "params.metric_kind == 'ratio'"}
  time_column: {type: column_ref, required: true}
  base_period: {type: date_range, required: true}
  current_period: {type: date_range, required: true}
  dimensions: {type: column_list, default: [], description: "slice columns (channel, country, plan, device); each is decomposed separately"}
  history_periods: {type: int, default: 12, min: 0, description: "how many earlier periods of the same length to use as the noise reference"}
  tracking_changes: {type: "list[date]", default: [], description: "known deploy or tracking-change dates; the pipeline screen checks them"}
requires:
  - {name: events, kind: dataset.tabular, contract: tabular.v1}
produces:
  - {name: pipeline_screen, kind: result.json, schema: pipeline_screen.v1}
  - {name: metric_history, kind: result.json, schema: metric_history.v1}
  - {name: decomposition, kind: result.json, schema: change_decomposition.v1, deliverable: true}
  - {name: change_memo, kind: report.md, deliverable: true}
preregistration: null
skills: [bi.metrics, research.insight, eda.data_quality]
steps:
  - id: profile
    kind: tool
    tool: profiler.profile
    args: {dataset: $inputs.events, outcome_blind: false, time_column: $params.time_column}
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]
    acceptance:
      - {check: dq.rows_min, args: {min: 100}, on_fail: abort}
      - {check: dq.time_column_parses, args: {column: $params.time_column}, on_fail: abort}
    budget: {wall_s: 120}
    eta_prior: {p50_s: 30, p90_s: 90}
  - id: pipeline_screen
    kind: agent_task
    agent: analyst
    desk: eda
    skills: [bi.metrics, eda.data_quality]
    depends_on: [profile]
    inputs: [{name: events}, {name: profile, from: profile.profile}]
    outputs:
      - {name: pipeline_screen, kind: result.json, schema: pipeline_screen.v1}
      - {name: metric_history, kind: result.json, schema: metric_history.v1}
    tools: [artifact.read, artifact.write, sandbox.exec, knowledge.ask, ask_owner]
    side_effect_max: L1
    acceptance:
      - {check: schema.json, args: {schema: pipeline_screen.v1}, on_fail: retry}
      - {check: diag.periods_comparable, on_fail: gate}
      - {check: diag.pipeline_suspects_first, on_fail: gate}
      - {check: repro.seeded, on_fail: warn}
    budget: {usd: 0.20, tokens: 60000, wall_s: 300, tool_calls: 12}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 90, p90_s: 240}
  - id: select
    kind: tool
    tool: tables.evaluate
    depends_on: [pipeline_screen]
    args:
      table: skills/bi.metrics/tables/change_decomposition.csv
      inputs:
        metric: {kind: $params.metric_kind}
        dimensions: {count: $steps.pipeline_screen.pipeline_screen.dimensions_count}
        history: {periods: $steps.pipeline_screen.metric_history.n_periods}
        periods: {comparable: $steps.pipeline_screen.pipeline_screen.periods_comparable}
    outputs: [{name: method, kind: method_choice.json, schema: method_choice.v1}]
  - id: decompose
    kind: agent_task
    agent: analyst
    desk: eda
    skills: [bi.metrics, research.insight]
    depends_on: [select]
    inputs:
      - {name: events}
      - {name: method, from: select.method}
      - {name: metric_history, from: pipeline_screen.metric_history}
      - {name: pipeline_screen, from: pipeline_screen.pipeline_screen}
    outputs:
      - {name: decomposition, kind: result.json, schema: change_decomposition.v1}
      - {name: waterfall, kind: figure.png}
    tools: [artifact.read, artifact.write, sandbox.exec, knowledge.ask]
    side_effect_max: L1
    acceptance:
      - {check: stat.method_matches_choice, args: {choice: $steps.select.method}, on_fail: retry}
      - {check: diag.decomposition_sums_to_total, args: {rel_tol: 1.0e-9}, on_fail: retry, blocking: true}
      - {check: diag.change_vs_noise, args: {min_periods: 8}, on_fail: warn}
      - {check: diag.simpson_screen, on_fail: warn}
      - {check: repro.seeded, on_fail: warn}
    budget: {usd: 0.30, tokens: 100000, wall_s: 600, tool_calls: 20}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 150, p90_s: 420}
  - id: memo
    kind: agent_task
    agent: reporter
    depends_on: [decompose]
    inputs:
      - {name: decomposition, from: decompose.decomposition}
      - {name: pipeline_screen, from: pipeline_screen.pipeline_screen}
      - {name: metric_history, from: pipeline_screen.metric_history}
      - {name: method, from: select.method}
    outputs: [{name: change_memo, kind: report.md}]
    tools: [artifact.read, evidence.lookup, report.render]
    side_effect_max: L1
    acceptance:
      - {check: report.numbers_traced, on_fail: retry}
      - {check: report.claims_cited, on_fail: retry}
      - {check: report.citations_resolve, on_fail: retry}
      - {check: report.limitations_present, on_fail: retry}
      - {check: diag.no_causal_language, on_fail: retry, blocking: true}
      - {check: critic, rubric: skills/bi.metrics/rubrics/diagnosis.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.20, tokens: 60000, wall_s: 240, tool_calls: 6}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 60, p90_s: 150}
budgets:
  T1: {usd: 0.50, wall_s: 1200}
  T2: {usd: 1.50, wall_s: 3600}
eta_priors:
  profile: {p50_s: 30, p90_s: 90}
  pipeline_screen: {p50_s: 90, p90_s: 240}
  select: {p50_s: 2, p90_s: 5}
  decompose: {p50_s: 150, p90_s: 420}
  memo: {p50_s: 60, p90_s: 150}
knowledge:
  noetrix_queries: ["Kitagawa decomposition rate mix effect", "metric root cause slicing Adtributor", "Simpson's paradox conversion rate mix shift", "control chart robust z median absolute deviation", "late arriving data pipeline duplicate join fan out"]
  argus: never
goldens: [goldens/diag_known_mix_shift.yaml, goldens/diag_logging_step_trap.yaml]
changelog:
  - {version: 0.1.0, date: 2026-11-10, note: "DRAFT (Fable review): first version; extends the planned bi.metrics pack with a table and two checks"}
---

# Metric change diagnosis

**Status: DRAFT proposal, not in `cookbooks/`.** See
`docs/proposals/2026-11-10-fable/03-cookbooks-skills/catalogue-gaps.md` §1.3.

## Purpose

"Why did conversion drop last week?" is the most frequent question a personal
analytics owner asks, and the one most often answered with a story. This
cookbook answers it with an accounting: first the pipeline suspects (row
counts, tracking changes, duplicate joins, late data), then an *exact*
decomposition of the change over the owner's slices (additive contributions,
or rate and mix terms for a ratio), sized against the metric's own history. The
memo says where the change sits and whether it is unusual. It never says what
caused it; that is `research.direction_development`'s or a causal cookbook's job.

Recipe seed: *"Signup conversion fell from 4.1 % to 3.4 % last week. Which
channel or country is it, and is this normal noise?"*

## When to use, when not

Use it for any additive or ratio KPI compared across two periods with slice
columns available. Use it before `ts.anomaly_detection` when the owner already
knows which period moved.

Do not use it for a causal claim about a product change (use `stats.ab_test` or
`causal.did_synth_control`), for a metric with no slices and no history (the
table's `no_dimensions` row reports the headline change only), or when the two
periods are not comparable and cannot be normalised (`diag.periods_comparable`
gates the run).

## Procedure

Decision table: `skills/bi.metrics/tables/change_decomposition.csv` (metric kind,
slice count, history length, comparability → decomposition method, noise
reference, ranking, report form). Deterministic checks:
`diag.periods_comparable`, `diag.pipeline_suspects_first`,
`diag.decomposition_sums_to_total`, `diag.change_vs_noise`,
`diag.simpson_screen`, `diag.no_causal_language`.

### `profile`

The platform profiler on the events table, with the time column parsed.

### `pipeline_screen`

1. Comparability: the two periods have equal length in days and the same weekday
   composition, or per-day rates are used; record the normalisation.
2. Suspects, each with a status: `row_count_by_period` (a drop in rows that
   matches the metric drop is a pipeline fault until shown otherwise),
   `schema_change` (new nulls or new categories in the current period),
   `duplicate_fan_out` (duplicate keys after a join), `late_arriving_share` (the
   current period's last days have fewer rows than their history), and
   `tracking_change_dates` (any `params.tracking_changes` inside either period).
3. Compute the metric per past period (`history_periods` of them) into
   `metric_history.json`.
4. A failed suspect opens a gate: the owner acknowledges or the run stops. The
   decomposition never runs over a suspected pipeline fault.

### `select` (table lookup)

The table chooses `slice_contribution_additive` or `mix_rate_two_term`, whether
a noise reference exists, how slices are ranked, and the report form.

### `decompose`

1. Additive: per slice, contribution = current − base; share of change; share of
   base; *surprise* = share of change − share of base.
2. Ratio: rate term Σ wᵢᴮ·(rᵢᴮ − rᵢᴬ) and mix term Σ (wᵢᴮ − wᵢᴬ)·rᵢᴬ with current
   weights for the rate term and base rates for the mix term (exact; the
   symmetric Kitagawa form is the alternative row).
3. The contributions must sum to the total change to 1e-9 relative
   (`diag.decomposition_sums_to_total`); a gap means a slice is missing or
   double-counted.
4. Rank by |contribution| and by surprise; group the tail as "other" with its
   share. Run the Simpson screen on the top slice (aggregate vs within-slice).
5. Robust z of the change against the history's period-over-period changes
   (`diag.change_vs_noise`); with fewer than 8 past changes the memo carries the
   banner `noise_reference_unavailable`.
6. One waterfall figure, seeded.

### `memo`

From `skills/bi.metrics/templates/change_memo.md`: headline change and its
robust z, the pipeline screen table, the decomposition table, the Simpson
screen, limitations.

## Interpretation language

- "The 0.7 pp fall is 4.1 robust-z units outside the usual week-to-week change."
- "Paid search accounts for 62 % of the change while being 18 % of the base
  (surprise +44 pp)."
- "The mix term explains the whole fall: no channel's own conversion moved; the
  share of traffic from the low-converting channel rose."
- Never "paid search caused the drop", "because of the campaign", "the reason is".

## Pitfalls

| Failure mode | What goes wrong | Caught by |
|---|---|---|
| Pipeline fault read as business change | a logging change halves events on one platform | `diag.pipeline_suspects_first` (gate) |
| Incomparable periods | a 5-day week against a 7-day week | `diag.periods_comparable` (gate) |
| Non-exact accounting | contributions that do not sum to the total | `diag.decomposition_sums_to_total` |
| Mix read as rate | a ratio fell because traffic shifted to a low-rate slice, reported as "conversion got worse" | the two-term split; `diag.simpson_screen` |
| Noise read as signal | a normal week-to-week wobble becomes a crisis | `diag.change_vs_noise` |
| Causal story | "X drove the drop" | `diag.no_causal_language`; rubric |
| Top-slice tunnel vision | the biggest slice always "explains" the change by size alone | surprise ranking beside contribution |

### For the methodologist

1. Convention for the ratio split (current weights for the rate term, base rates
   for the mix term) versus the symmetric Kitagawa form. Confirm the default.
2. The 8-period floor for the robust z; MAD × 1.4826 as the scale.
3. Whether a seasonal metric should compare against the same period a year
   earlier rather than the previous period (a `comparison_mode` param, out of v1).

## References

- Kitagawa, E. M. (1955). Components of a difference between two rates. *JASA* 50(272):1168–1194.
- Das Gupta, P. (1993). *Standardization and Decomposition of Rates: A User's Manual*. US Census Bureau P23-186.
- Bhagwan, R. et al. (2014). Adtributor: revenue debugging in advertising systems. *NSDI*.
- Montgomery, D. C. (2019). *Introduction to Statistical Quality Control*, 8th ed., ch. 5–6.
- Rousseeuw, P. J. & Croux, C. (1993). Alternatives to the median absolute deviation. *JASA* 88(424):1273–1283.
- Simpson, E. H. (1951). The interpretation of interaction in contingency tables. *JRSS-B* 13(2):238–241.
