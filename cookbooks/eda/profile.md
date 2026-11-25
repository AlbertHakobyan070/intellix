---
id: eda.profile
version: 1.0.2
title: "Data profile: schema, missingness, cardinality, time and entity structure, target type, leakage candidates, PII flags"
area: eda
status: stable
tier_min: T1
desk: analyst.eda
explain:
  plain: "Describes what is in your table before any analysis: the columns and their kinds, what is missing, repeated rows, columns that never change, time order, repeated customers or devices, and columns that may hold personal data. It runs no test and fits no model."
  technical: "An outcome-blind profile from the platform's profiler (data_profile.v1) with the PII scan restated as a warning and, when a target is named, the leakage screen as a gate on the staged rows; one executor writes a descriptive report whose every number traces to its summary. Counts describe these rows only; the PII scan covers a sample of rows per column."
match:
  intents: [profile_data, eda]
  keywords: [data profile, profile the data, profile this dataset, exploratory data analysis, missing values, data quality, describe the dataset, duplicate rows, constant columns, pii check]
  data_kinds: [tabular]
  question_kinds: [empirical]
params:
  target: {type: column_ref, default: null, description: "the column a later model would predict, when the owner names one; it switches on the pooled target description and the leakage screen, and nothing else reads it",
    label: "Column to predict (optional)",
    explain: {plain: "If a later model should predict one column, name it. The profile then describes it and screens the other columns for one that gives it away; the screen can miss some leaks, so passing it is no guarantee. Leave it empty when there is no such column.",
      technical: "Switches on the pooled target description and the leak.target_in_features screen, a gate that reports column names and the statistic of the rule that flagged each one (lambda, AUC, equal share or Spearman's rho), never a cell value. Nothing else reads it; the profile stays outcome-blind. The screen has documented residuals, among them a non-monotone numeric leak inside a bin and id or free-text columns, which are not assessed."}}
  time_column: {type: column_ref, default: null, description: "the column that orders the rows in time, when the owner knows it; null lets the profiler detect one",
    label: "Time column (optional)",
    explain: {plain: "The column that puts the rows in time order, if you know it. Leave it empty and the profiler looks for one; the plan then names the column it found as detected.",
      technical: "Passed to profiler.profile; when empty the profiler detects a time index and the plan card marks it as detected. With a time index the report gives the time range and its gaps."}}
  group_column: {type: column_ref, default: null, description: "the column that names the entity (customer, device) behind repeated rows, when the owner knows it; null lets the profiler detect one",
    label: "Who or what each row is about (optional)",
    explain: {plain: "The column that names who or what each row is about, such as a customer or a device, when several rows belong to the same one. Leave it empty and the profiler looks for one.",
      technical: "Passed to profiler.profile as the entity column; when empty the profiler detects repeated entities and the plan card marks the column as detected. The report then states how entities repeat."}}
requires:
  - {name: dataset, kind: dataset.tabular, contract: tabular.v1}
produces:
  - {name: profile, kind: profile.json, schema: data_profile.v1, deliverable: true}
  - {name: summary, kind: result.json}
  - {name: profile_report, kind: report.md, deliverable: true}
preregistration: null
skills: [eda.profiling, fe.leakage]
steps:
  - id: profile
    kind: tool
    tool: profiler.profile
    args: {dataset: $inputs.dataset, outcome_blind: true, target: $params.target, time_column: $params.time_column, group_column: $params.group_column}
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]
    acceptance:
      - {check: dq.pii_scan, on_fail: warn}
      - {check: leak.target_in_features, args: {target: $params.target}, on_fail: gate}
    budget: {wall_s: 90, sandbox_cpu_s: 90}
    eta_prior: {p50_s: 30, p90_s: 90}
  - id: describe
    kind: agent_task
    agent: analyst
    desk: eda
    skills: [eda.profiling]
    depends_on: [profile]
    inputs: [{name: dataset}, {name: profile, from: profile.profile}]
    outputs: [{name: summary, kind: result.json}, {name: profile_report, kind: report.md}]
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: report.numbers_traced, on_fail: retry}
      - {check: report.citations_resolve, on_fail: retry}
      - {check: report.limitations_present, on_fail: retry}
    budget: {usd: 0.15, tokens: 60000, wall_s: 150, tool_calls: 10, sandbox_cpu_s: 120}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 60, p90_s: 130}
budgets:
  T1: {usd: 0.25, wall_s: 300}
  T2: {usd: 0.50, wall_s: 900}
eta_priors:
  profile: {p50_s: 30, p90_s: 90}
  describe: {p50_s: 60, p90_s: 130}
knowledge:
  noetrix_queries: []
  argus: never
goldens: [goldens/known_customers.yaml, goldens/no_target.yaml, goldens/trap04_target_leak.yaml, goldens/trap18_pii.yaml]
changelog:
  - {version: 1.0.0, date: 2026-11-23, note: "first version: an outcome-blind profile step (the platform's profiler, with the PII and leakage-screen checks) and one describe executor that writes the profile report and the summary every number of it traces to"}
  - {version: 1.0.1, date: 2026-11-24, note: "plain and technical explanations and plain labels for the cookbook and every param (ADR-0018 3.1, M5a Revision 21); display only: no prompt, compiler stage or decision table reads them, so the plan is unchanged"}
  - {version: 1.0.2, date: 2026-11-25, note: "L-155 follow-up: the profile procedure says the leakage screen reports the statistic of the rule that flagged each column (lambda, AUC, equal share or Spearman's rho), not lambda only, as leak.target_in_features does"}
---

# Data profile

## Purpose

Say what is in a table before anyone models it: the columns and their types, how much is missing, which rows repeat,
which columns are constant, whether the rows carry a time order or repeated entities, what kind of target the owner has in mind,
whether any column gives that target away, and which columns hold personal data. The platform's profiler computes the
profile (`data_profile.v1`); one executor describes it in a short report whose every number traces to a computed value.

## When to use, when not

Use it first on a new table, or when the owner asks "what is in this data", "is it clean", "does it have PII". It is
descriptive and outcome-blind: it runs no test, selects no method and fits no model. Do not use it to decide whether a
difference is real (`stats.hypothesis_test`, `stats.ab_test`) or to fit a model (`ml.tabular_classification`).

## Procedure

### `profile`

`profiler.profile` on the dataset with `outcome_blind: true`. The step passes `target`, `time_column` and `group_column` when the
owner gave them; with a null `time_column` or `group_column` the profiler detects them, and the plan card names a detected
column as detected. No layout column is passed (the `none` layout), so the profile has no outcome or arms. Two acceptance
checks run on it. `dq.pii_scan` restates the profiler's PII flags as a warning. `leak.target_in_features` screens the staged rows
for a column that determines the target and is a gate; it is skipped when `target` is null. The step reads only the dataset
and writes the profile. The profiler itself is outcome-blind; the leakage screen, a platform check on the staged rows, is the
only place the target meets other columns, and it reports column names and the statistic of the rule that flagged each one
(lambda, AUC, equal share or Spearman's rho), never a cell value.

### `describe`

One executor, one kernel. Follow `skills/eda.profiling/SKILL.md`: read the dataset and the profile, compute the duplicate rows
(over all columns, and with an id column excluded), constant columns and per-column missing counts, report the time range and
gaps when the profile has a time index and the entity repeats when it has groups, and the pooled target shares only when
the owner named a target. Restate the PII flags as entity types, never values. Write `summary` (`result.json`) with every
number the report states, then `profile_report` from `skills/eda.profiling/templates/profile_report.md` in its heading order.
Every count carries the rows behind it. The report never says "no leakage": the screen is the profile step's check and this step
does not see its outcome. Its `## Assumptions and limitations` section says the counts describe these rows only, that the PII
scan covers `sample_rows` rows per column and that the leakage screen has its own residuals.

## Interpretation language

"The table has 2,000 rows and 9 columns. 41 of 2,000 rows (2.1 %) have a missing `plan`. 0 rows are exact duplicates. One
column, `region`, is constant. `contact_email` holds EMAIL_ADDRESS entities in the profiler's sample." The target, when named, is
described as pooled shares: "churned is 1 on 600 of 2,000 rows (30.0 %)". A leak flag is the profile step's gate message, quoted
as it is: the owner decides whether the column is a feature.

## Pitfalls

- Writing "no leakage" or "clean": the screen has residuals (a numeric leak inside a bin, id and text columns not assessed).
- Splitting the target by arm or any other column: the profile is outcome-blind.
- A number in the report that is not in `summary`: it is untraced and the check retries the step.
- Naming a PII column's values: the report restates entity types only.
- Treating a detected time or entity column as the owner's choice: the plan card names it as detected.

## References

- Goodman, L. A. and Kruskal, W. H. (1954). Measures of association for cross classifications. JASA 49:732-764.
- Kaufman, S., Rosset, S., Perlich, C. and Stitelman, O. (2012). Leakage in data mining. ACM TKDD 6(4):15.
- Kapoor, S. and Narayanan, A. (2023). Leakage and the reproducibility crisis in machine-learning-based science. Patterns 4(9):100804.
- Regulation (EU) 2016/679 (GDPR), Art. 4(1).
