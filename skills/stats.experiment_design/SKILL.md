---
name: stats.experiment_design
version: 1.1.1
description: Design a randomised experiment (sample size, whole-week duration; CUPED is not in v2) and analyse it under Holm across the primary metric and its guardrails, with the stop rule and the randomisation unit checked.
provides:
  checks: [checks/stop_rule.py]
  templates: [templates/ab_design.v1.schema.json]
loads_for: [stats.ab_test]
desk: analyst.statistics
---

# stats.experiment_design

The procedures of `stats.ab_test`. The statistics are in `stats.test_selection` (the test, the interval, Holm) and `stats.power`
(the MDE, `stat.power_recomputed`); this pack adds the design arithmetic and the experiment-specific guards.

## Design

1. Read the registered design in the contract's `# Design params`: `metric_type` and its baseline (`baseline_rate` for binary,
   `sd` for continuous), the absolute `mde`, `alpha`, `sided`, `power`, `guardrails` (under `redacted`, their `col_` aliases)
   and `daily_units`; v2 sizes an equal allocation, `ratio` 1.
2. The control arm's n is `n = (z(1 - alpha/(s m)) + z(power))^2 * V / mde^2`, with s = 2 for a two-sided test and 1 otherwise:
   alpha is the primary's Holm threshold alpha/(1 + number of guardrails) (m = 1 + the registered `guardrails`, which the spec repeats; Holm 1979).
   `V = p1 (1 - p1) + p2 (1 - p2) / ratio` with `p2 = baseline - mde` for `one_less` and `baseline + mde` otherwise, for a binary metric, or `V = sd^2 (1 + 1/ratio)` for a
   continuous one (Kohavi, Tang & Xu 2020 ch. 17; Chow, Shao & Wang 2008 sec. 4.2). Round n up. `stat.power_recomputed` repeats
   this arithmetic from the params (M5b Revision 13 C4): it fails a spec whose metric_type, alpha, power, sided, mde, daily_units, ratio, guardrails,
   baseline_rate or sd differ from the params, or whose `n_per_arm` differs by more than 2 %.
3. Convert the total n into days at the registered `daily_units` (new randomisation units a day over all arms; a returning unit
   counts once), rounded **up to whole weekly cycles** so weekday effects are balanced:
   `duration_days = 7 ceil(n_total / (7 daily_units))`, and write `daily_units` into the spec. `stat.power_recomputed` recomputes
   the duration from the required n_total (n_per_arm x (1 + ratio)) and fails another value.
4. CUPED is not in v2: a design has no data to estimate rho, and the analysis has no adjusted estimator, so `covariate_for_cuped`
   is not a param (the compile refuses it, C003).
5. `stop_rule: sequential_msprt` is not supported in v2: it needs an always-valid estimator row in `test_selector.csv`
   (Johari et al. 2022), and `stat.stop_rule_respected` reports `rule_unknown` for it.
6. Write `design_spec` (`templates/ab_design.v1.schema.json`); it becomes the pre-registration when the analysis run starts.

## Analyze

- Holm across the family {primary, guardrails} (Holm 1979). `result.family` lists every member with its own `p` and its
  `p_adjusted`, the primary first; `stat.multiplicity_applied` recomputes the step-down.
- Exploratory cuts (segments, secondary metrics) go under the `Exploratory (not confirmatory)` heading, uncorrected, with no
  decision resting on them.
- State the MDE at the achieved n, the primary's Holm threshold alpha / m and the planned power, never observed power.
- `arms.counts` in the profile are rows with a non-null metric, not assigned units: missing outcomes concentrated in one arm
  can trip SRM when the loss is large; at alpha 0.001 a 4 % one-arm loss at 10,000 per arm does not, so the memo states the
  per-arm count of rows with a missing metric next to the assigned counts. When `dq.unique_key` fails the rows are sessions,
  not units.
- `dq.unique_key` is the unit guard: a repeated randomisation unit means rows are not the unit of analysis (sessions analysed
  where users were randomised inflate significance; Deng, Lu & Litz 2017), and the analysis stops at the owner.
- `stat.stop_rule_respected` compares the observed days (from `time_column`) with `planned_days` for a fixed-horizon test: stopping
  early is a failure, an overrun is a warning, and any rule but `fixed_horizon` is an error (`rule_unknown`).
