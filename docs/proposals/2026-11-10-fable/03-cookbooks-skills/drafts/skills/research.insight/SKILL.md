---
name: research.insight
version: 0.1.0
description: Turn results into candidate insights that are tested against data and the standard alternative explanations (chance over many looks, composition, regression to the mean, data quality, design), then graded by evidence and decision value; no generated sentence is ever evidence.
provides:
  tables: [tables/insight_test_ladder.csv, tables/insight_grade.csv]
  checks: [checks/insight_screens.py]
  rubrics: [rubrics/insight.v1.md]
  templates: [templates/insight_memo.md]
loads_for: [research.insight_identification, research.direction_development, bi.metric_change_diagnosis, report.decision_memo]
desk: analyst.statistics
---

# research.insight

**Status: DRAFT proposal (Fable review 2026-11-10). Not in `skills/`; nothing loads it.**

A result is a number. An insight is a *claim about the world* that the number
supports after the usual ways of being fooled have been ruled out. This pack
makes that move explicit: it names, per kind of candidate claim, the tests it
must survive (`insight_test_ladder.csv`), runs the ones that are computable as
checks, and grades what survives (`insight_grade.csv`). The grade decides how the
memo may talk about the candidate.

## 1. Vocabulary

- **Candidate**: one claim harvested from results, with its type (`null_result`,
  `difference`, `trend`, `association`, `segment_difference`, `anomaly`,
  `model_behaviour`), the artifact cells it rests on, and whether the owner's
  decision depends on it.
- **Screen**: a deterministic test for one alternative explanation. A screen
  can `pass`, `warn` (the alternative stays open) or `fail`.
- **Open alternative**: a screen that warned or could not run, or an
  alternative the ladder names that has no screen (e.g. `confounding`), which the
  analyst must address in prose and the critic scores.
- **Grade**: `A_actionable` (survives every test, practically relevant, linked to
  a decision), `B_promising` (survives, but not linked, or one to two
  alternatives open, or an established null), `C_weak` (fails chance, practical
  relevance or has many open alternatives), `D_discard` (data-quality failure).

## 2. Inputs the tables read

| Input path | Meaning | Source |
|---|---|---|
| `candidate.type` | the claim kind above | the `harvest` step, confirmed by the owner when unclear |
| `design.kind` | `randomised`, `observational`, or missing | `params.design_kind`; the ladder treats missing as observational and asks the owner |
| `candidate.selected_on_extreme` | the units were chosen because they were extreme before the period | the harvest step records it when the candidate is a before–after change on a selected subgroup |
| `candidate.strata_available` | a composition variable exists for a stratified estimate | the data inventory |
| `tests.dq_passed` | every data-quality screen passed | `insight_tests.json` |
| `tests.alternatives_open` | count of open alternatives | `insight_tests.json` |
| `tests.ci_excludes_null` | the interval excludes the null | `insight_tests.json` |
| `tests.practical_threshold_met` | `insight.practical_threshold_stated` passed | `insight_tests.json` |
| `tests.multiplicity_adjusted_significant` | survives `insight.multiplicity_disclosed` over every candidate examined | `insight_tests.json` |
| `decision.linked` | the owner named a decision this candidate changes | `params.decision_context`, or the `harvest` gate answer |

A missing input never matches a specific row; the table falls through and the
`MethodChoice` lists it under `missing_inputs`.

## 3. Procedure

1. **Harvest** every candidate from the result artifacts, with its cell locators.
   No candidate without an anchor (`insight.candidates_anchored`).
2. **Look up the ladder** per candidate (`tables.evaluate` over
   `insight_test_ladder.csv`): the uncertainty method, the alternatives to screen,
   the robustness variants, the confirmatory cookbook that would turn it into a
   pre-registered result, and whether causal language is allowed.
3. **Run the screens** that have checks (`insight.multiplicity_disclosed`,
   `insight.simpson_screen`, `insight.rtm_screen`, `insight.practical_threshold_stated`,
   plus the `dq.*` platform checks). Address the rest in prose, each under its
   own heading, and count what stays open.
4. **Grade** (`tables.evaluate` over `insight_grade.csv`). The grade is written to
   `insights.json` and re-evaluated at check time (`insight.grade_matches_table`).
5. **Write the memo** from `templates/insight_memo.md`: every candidate under
   "Exploratory candidates", its grade, its tests, what would confirm it. The
   deliverable's headline is the list of pre-registration candidates, not a
   finding.

## 4. Language rules (the critic scores them; `rubrics/insight.v1.md`)

| Grade | May say | May not say |
|---|---|---|
| A | "the data support", "a pre-registered test would confirm", "we recommend testing" | "proves", "shows that X causes Y" (unless the ladder row allows causal language) |
| B | "is consistent with", "a candidate worth a confirmatory run" | "we found that" |
| C | "no evidence either way at this sample", "not distinguishable from chance over N looks" | any recommendation |
| D | the data-quality failure and the fix | anything about the claim |

Multiplicity is always disclosed as a count: "one of 40 segments examined".

## 5. Reference formulas in `checks/insight_screens.py`

- Holm (1979) step-down and Benjamini–Hochberg (1995) step-up over *every*
  candidate examined, not the ones reported.
- Simpson screen: within-stratum effect = Σ wᵢ·effectᵢ with the current weights;
  warn on a sign reversal or an attenuation above `SIMPSON_ATTENUATION_WARN` (0.5).
- Regression to the mean (Barnett, van der Pols & Dobson 2005): expected change of a
  group selected on the pre measurement with no intervention is
  (ρ − 1)·(mean_pre_selected − mean_pre_all) under equal variances; warn unless the
  observed change exceeds it by more than `z_margin` (2) standard errors of the
  selected group's mean change.
- Practical threshold: an effect claim passes when the whole interval lies beyond
  the threshold; a null claim passes when the interval lies inside ±threshold
  (Lakens 2017).

## 6. For the methodologist (open items, also in `catalogue-gaps.md` §4)

1. BH over all candidates is the default; Holm when the owner will act on any
   single candidate. Confirm the default.
2. The RTM screen's equal-variance simplification; the general form uses
   ρ·σ_post/σ_pre. Confirm or extend.
3. `SIMPSON_ATTENUATION_WARN = 0.5` is a convention, not a derived constant.
4. Practical-threshold fallbacks (0.1 SD continuous, 0.5 pp proportion) when the
   owner gives none; each use is a named degradation `practical_threshold_default`.
