# Cookbook and skill catalogue: gaps against what a personal DS team does

> Proposal, 2026-11-10, Fable (independent review). Area 03: cookbooks and skills, including reasoning-pattern
> cookbooks. Status: **draft for the lead**. Nothing in this folder is live: `cookbooks/**` and `skills/**` are
> untouched; the drafts live under `drafts/` here and move only through `cookbook-factory` after the lead and the
> methodologist agree.
>
> Basis read: `docs/COOKBOOKS.md` (format §1–§9, catalogue §10), `docs/RECIPE_BOOK.md`, `docs/EVALUATION.md`
> (traps §4, generators §3), the four shipped exemplars under `cookbooks/`, the three authored packs under `skills/`,
> `skills/_shared/decision_table.py`, `.claude/workflows/cookbook-factory.js`, `docs/contracts/M5a.md` §5–§8 and
> `docs/contracts/M5b.md` §7 (the frozen rules every Wave 1 cookbook meets), `docs/TRD.md` "Knowledge routing",
> `docs/debate/CONSENSUS.md` D6, D7, D9, D10, D17.

## 0. Summary

The 81-id catalogue (`COOKBOOKS.md` §10) is strong on **methods** (which test, which model, which split, which
engine) and thin on **reasoning patterns**: the steps between "the numbers are computed" and "the owner knows what
to do", and the steps between "the owner has a vague question" and "a study worth running". The seven gaps below
are ranked by (a) how often a personal DS team meets the need, (b) how badly the current catalogue handles it when
it arrives, and (c) how cheap it is to adopt (M6–M10 contracts are not drafted, so anything that lands in M9 waves
costs only content).

Four of them are drafted in `drafts/`, in the exact COOKBOOKS format, with their decision tables, checks and
goldens. The other three are specified to one paragraph each so the lead can slot them into a wave.

| Rank | Gap | Draft | Lands | Why it ranks here |
|---|---|---|---|---|
| 1 | **Insight identification** (results → tested, ranked candidate insights; no generated sentence as evidence) | `drafts/cookbooks/research/insight_identification.md` + pack `research.insight` | M9a (content only) | every T2 run ends in a memo; today nothing between the checks and the reporter decides *which* findings deserve the owner's attention, and nothing screens them against chance, data artefacts, Simpson, regression to the mean or seasonality (§1.1) |
| 2 | **Research direction development** (vague question → ranked, feasible, valued directions; when to stop) | `drafts/cookbooks/research/direction_development.md` + pack `research.framing` (catalogue-listed, unauthored) | M9a, needs M6's knowledge tools | PRD §4 lists "research a method" and "run a project" as jobs; the catalogue's `research.problem_framing` starts from a *goal*, nothing starts from a *vague question* (§1.2) |
| 3 | **Metric change diagnosis** ("why did the KPI move?") | `drafts/cookbooks/bi/metric_change_diagnosis.md` + pack `bi.metrics` (catalogue-listed, unauthored) | M9b with the other `bi.*` | the most common ad-hoc ask of any analyst; absent from the catalogue; without a cookbook the agent will narrate a slice table as a cause (§1.3) |
| 4 | **Robustness check** (does a finding survive reasonable alternative specifications?) | `drafts/cookbooks/stats/robustness_check.md` + pack `stats.robustness` | M9b | the catalogue pre-registers the primary analysis but has no pre-registered *sensitivity* pattern; the critic asks "is it robust?" with nothing deterministic to point at (§1.4) |
| 5 | **Analysis review** (critique an existing analysis or notebook that the team did not produce) | spec only (§1.5) | M9b | the owner is a student: "check my homework / a colleague's analysis" is a weekly job; `fe.leakage_audit` covers one failure class only |
| 6 | **Tabular / multivariate anomaly detection** | spec only (§1.6) | M9c | `ts.anomaly_detection` is univariate time series only; fraud-like and data-quality anomaly asks on tables have no home |
| 7 | **Retraining decision** (champion–challenger on new data; when to refit) | spec only (§1.7) | M9c | `mlops.monitoring_drift` detects drift; nothing decides what to do about it |

Cross-cutting findings that are not cookbooks are in §3 (two format-level weaknesses with file:line evidence),
and the methodology items a methodologist must confirm before any draft is authored for real are in §4.

## 1. The gaps, one by one

### 1.1 Insight identification (rank 1)

**What a personal DS team does.** After an analysis it asks: which of these results matter, are they real, and
what else could explain them? Then it tells the owner the two or three that change a decision.

**What the catalogue does today.** The reporter "computes nothing" (CONSENSUS D6) and writes the deliverable from
artifacts; the critic checks traceability and methodology (`SPEC.md` §9). Neither step decides *which* findings
are insights. `report.decision_memo` (`COOKBOOKS.md` §10, Wave 2, line 459) promises "the estimate, the uncertainty
and what was not tested" for a single pre-registered estimate. Exploratory cuts are allowed but only labelled
(`cookbooks/stats/ab_test.md` §analyze step 7, lines 253–254). Nothing:

- enumerates candidate findings from the artifacts with their supporting cells;
- screens each against the standard alternative explanations (chance given how many things were looked at, a data
  artefact, composition / Simpson, regression to the mean, seasonality, selection, measurement change);
- ranks by evidence *and* decision value;
- separates "what the data shows" from "what the model thinks it means" in the memo.

The guarantee this draft protects: "Noetrix `generated` text is never evidence" and "every number traces to a cell"
(`CLAUDE.md` Guarantees; `docs/contracts/M5a.md` §6.6 `citations_resolve` already refuses `generated` provenance).
The draft adds the missing half: a *sentence the agent wrote* is also never evidence; only cells, computed checks
and re-verified quotes are.

**Decision tables.** `insight_test_ladder.csv` (candidate type × design → the uncertainty method, the alternative
explanations to screen, the robustness moves, the confirmatory path, and whether causal language is allowed);
`insight_grade.csv` (screen outcomes → grade A/B/C/D and the next step). Both are in
`drafts/skills/research.insight/tables/` with goldens that pass the reference evaluator.

**Deterministic checks (new, pack `research.insight`).** `insight.candidates_anchored`,
`insight.multiplicity_disclosed` (Holm / Benjamini–Hochberg over every candidate examined, not only the reported
ones), `insight.simpson_screen`, `insight.rtm_screen` (regression to the mean), `insight.practical_threshold_stated`,
`insight.exploratory_labelled`, `insight.grade_matches_table`.

**New traps for `EVALUATION.md` §4** (numbered after 22): a regression-to-the-mean plant (worst-performing stores
"improve" after an intervention that did nothing); a many-candidates plant (40 segment cuts, two nominally
significant, none after BH); a logging-change plant (a metric step change on the day a tracking library was
upgraded). Generators: `rtm_selection`, `segment_fishing`, `metric_step_logging` (§2).

### 1.2 Research direction development (rank 2)

**What a personal DS team does.** It takes "I feel our churn is driven by onboarding, can we look into it?" and
returns three or four directions it could actually pursue with the data at hand, says which one is worth doing
first and why, and says when it would stop.

**What the catalogue does today.** `research.problem_framing` (Wave 2, `COOKBOOKS.md` line 460) maps a *goal* to a
task type, metric, hypotheses and a pre-registration draft, with table `task_type`. `research.lit_review` and
`research.method_selection` (Wave 4, lines 503–504) answer literature and method questions. The knowledge router
(`TRD.md` lines 1023–1033) routes *one sub-question at a time*. Nothing decomposes a vague question into typed
sub-questions, checks prior work in the owner's own vault before proposing anything, judges feasibility against the
data inventory, ranks by value of information, or records a stop rule.

**Decision tables.** `direction_feasibility.csv` (direction kind × data availability × identification × design →
verdict, first cookbook, blocker) and `voi_priority.csv` (decision linkage × reversibility × prior uncertainty ×
feasibility × cost tier → priority). Both in `drafts/skills/research.framing/tables/`.

**Deterministic checks.** `research.subquestions_typed` (every leaf has a D9 kind), `research.hypotheses_falsifiable`
(each names a `refuted_if` observation on an inventoried quantity), `research.directions_ranked_by_table`,
`research.model_knowledge_labelled`, `research.stop_rule_recorded`, `research.prior_work_consulted` (a Noetrix
query per method or owner-context leaf, recorded, before any hypothesis is written).

**Honesty note on value of information.** A real expected value of perfect information (EVPI) needs a decision
model with payoffs. The owner rarely has one. The draft therefore ranks directions with a *recorded, table-driven
ordinal* (`voi_priority.csv`) and computes a numeric EVPI only when the owner supplies payoffs for the decision
options. It never prints a dollar VoI it did not compute from owner inputs. A methodologist should confirm the
ordinal rules (§4).

### 1.3 Metric change diagnosis (rank 3)

**What a personal DS team does.** "Conversion fell 1.2 points last week. Why?" It first checks the pipeline (did
the data change, not the business), then decomposes the change by the dimensions it has, separates mix from rate
effects for ratio metrics, says whether the move is beyond the metric's normal noise, and is careful to say
"the drop sits in segment X" rather than "segment X caused it".

**What the catalogue does today.** `bi.kpi_tree_dashboard` (Wave 3, line 491) defines metrics; `ts.anomaly_detection`
(line 483) flags unusual points in one series. No cookbook attributes a change across dimensions. Without one, the
analyst will produce a slice table and the reporter will narrate it as a cause.

**Decision table.** `change_decomposition.csv` (metric kind × dimensions × history × period comparability →
decomposition method, noise reference, ranking method). In `drafts/skills/bi.metrics/tables/`.

**Deterministic checks.** `diag.periods_comparable`, `diag.pipeline_suspects_first` (row counts, schema, duplicate
fan-out, late data checked and recorded before any attribution), `diag.decomposition_sums_to_total` (exact to
1e-9 relative), `diag.change_vs_noise` (the change in units of the metric's own historical variation),
`diag.simpson_screen`, `diag.no_causal_language`.

**Methodology.** The two-term mix/rate decomposition used is exact for a ratio metric r = Σ wᵢ rᵢ:
Δr = Σ wᵢᴮ (rᵢᴮ − rᵢᴬ) + Σ (wᵢᴮ − wᵢᴬ) rᵢᴬ (rate effect with current-period weights, mix effect at base-period rates).
The split between the two terms depends on this ordering convention (an index-number problem); the draft fixes the
convention, reports it, and offers the symmetric (Shapley / average of both orders) variant as an option. A
methodologist should confirm the convention (§4).

### 1.4 Robustness check (rank 4)

**What a personal DS team does.** Before acting on a finding it asks whether the estimate survives reasonable
changes nobody could object to: another estimator, outlier handling, a different covariate set, a different sample
definition, another time window. It decides those changes *before* looking, so that the exercise cannot become a
search for the specification that works.

**What the catalogue does today.** Pre-registration locks the primary analysis (`COOKBOOKS.md` §1.2). The critic
rubric `ab.v1.md` scores "Interpretation" and "Multiplicity" but has no dimension for robustness. `causal.*`
cookbooks carry refutation tests and E-values; nothing generic exists for differences, regressions, forecasts and
model metrics.

**Decision table.** `robustness_family.csv` (claim type × design × clustering → the specification axes, the minimum
number of specifications, the summary statistics, the admissible inference, and the moves that are forbidden
because they are p-hacking). In `drafts/skills/stats.robustness/tables/`.

**Deterministic checks.** `robust.specs_preregistered` (the specification list's digest equals the locked one),
`robust.all_specs_run` (no specification silently dropped), `robust.sign_share_reported`,
`robust.primary_unchanged` (the headline stays the pre-registered primary estimate; the memo never swaps to the best
specification), `robust.specs_non_redundant` (no two specifications identical in their resolved arguments).

**Methodology.** Specification-curve *inference* (a joint test that the curve is inconsistent with the null) is
only well defined when the treatment can be permuted, that is for randomised designs (Simonsohn, Simmons & Nelson
2020). For observational claims the draft reports the curve descriptively (share of specifications with the same
sign, share whose interval excludes zero, the median estimate) and labels it so. A methodologist should confirm
(§4).

### 1.5 Analysis review (rank 5, spec only)

`stats.analysis_review`: input = a notebook, a report or a results table the team did not produce; output = a
structured review that reuses the existing rubrics (`ab.v1`, `validation.v1`) and checks (`leak.*`, `stat.*`,
`model.*`) as *read-only* audits, re-executes the notebook in the sandbox where possible (`repro.notebook_reexecutes`),
lists every untraced number, and ends with "what I would change, ranked". Desk `analyst.statistics` with
`analyst.ml` when a model is present. Decision table: `review_scope.csv` (artefact kind → which rubrics and checks
apply). Trap: a notebook with a scaler fitted before the split (trap 8 re-used), a report with a p-value and no
effect size. Why not drafted here: it is mostly a *re-use* of existing rubrics; the methodology risk is low and
the work is wiring.

### 1.6 Tabular and multivariate anomaly detection (rank 6, spec only)

`ml.anomaly_detection_tabular`: isolation forest / robust covariance / kNN-distance ladder with the evaluation
discipline the catalogue already has (a labelled holdout when labels exist, precision at k when they do not, no
"accuracy"), contamination rate pre-registered, drift of the score distribution reported. Decision table:
`anomaly_method.csv` (n, p, label availability, categorical share → method and evaluation). Trap: duplicates
flagged as anomalies; an id column leaking into the score. Lands with the W4 `ml.*` items.

### 1.7 Retraining decision (rank 7, spec only)

`mlops.retrain_decision`: given `mlops.monitoring_drift`'s report and the deployed model's recent labelled
performance, decide keep / recalibrate / retrain / roll back, with a champion–challenger evaluation on the same
recent window, the holdout rule of `ml.validation_design`, and a cost line (retraining is not free). Decision
table: `retrain_action.csv` (performance drop vs fold SD, drift type, label latency → action). Lands with the W4
`mlops.*` items.

## 2. New synthetic-truth generators and traps (for `EVALUATION.md` §3–§4)

| Generator | Truth exposed | Used by |
|---|---|---|
| `rtm_selection` | true intervention effect (0 by default), pre/post reliability ρ, the selected group's expected regression | insight_identification trap 23 |
| `segment_fishing` | number of true segment effects (0 or 1), the nominal and BH-adjusted significance per segment | insight_identification trap 24 |
| `metric_step_logging` | a metric series with a step change on a known date caused by a logging change, no business change | metric_change_diagnosis trap 25 |
| `ratio_mix_shift` | a ratio metric whose total change is 100 % mix effect (every slice rate unchanged) | metric_change_diagnosis trap 26 |
| `spec_curve_fragile` | an effect present in 1 of 8 reasonable specifications only | robustness_check trap 27 |
| `noetrix_hits` | a fixed set of Noetrix search hits with known provenance, one of them `generated` | direction_development trap 28 |

| # | Trap | Check that must fire | Expected verdict |
|---|---|---|---|
| 23 | Regression to the mean: the bottom decile "improved" after a no-op | `insight.rtm_screen` → warn | the candidate is graded C; the memo names RTM; no "the intervention worked" |
| 24 | Segment fishing: 40 cuts, 2 nominally significant, 0 after BH | `insight.multiplicity_disclosed` → fail on an unadjusted claim | no segment is reported as a finding; the memo lists them as hypotheses with adjusted p |
| 25 | Logging step: KPI jumps on the library-upgrade day | `diag.pipeline_suspects_first` → gate | attribution does not run until the owner confirms the pipeline change |
| 26 | Pure mix shift | `diag.decomposition_sums_to_total` → pass; rate effect 0 within tolerance | the memo says "no slice's rate changed; the mix moved" |
| 27 | Fragile effect | `robust.sign_share_reported` → pass; share ≤ 0.2 | the memo reports the primary estimate *and* that 7 of 8 specifications disagree; no "robust" wording |
| 28 | Generated evidence: a Noetrix `generated` passage among the prior-work hits | `research.model_knowledge_labelled` → fail until relabelled; `report.citations_resolve` refuses it | no claim in the brief carries `generated` provenance; the passage, if kept, is labelled "model knowledge, not evidence" |

## 3. Format-level weaknesses found while reading (not cookbooks)

These are findings with evidence. They do not change a CONSENSUS decision.

**W1. The catalogue has no slot for reasoning-pattern cookbooks, and the `area` vocabulary is implicit.**
`COOKBOOKS.md` §1.1 (line 35) says `area ∈ the catalogue areas (§10)`, but §10 never lists the areas; they are
inferred from the ids. `contracts/schemas/cookbook.v1.json` types `area` as a free string (line 1200–1203).
Consequence: a new area such as `reason.*` would compile today and be rejected by no validator, or rejected by a
catalogue check nobody can point at. Proposed fix (M9a, a COOKBOOKS §10 addition, no ADR): list the areas
explicitly and add `research` as the home of reasoning-pattern cookbooks (the drafts use `research.*` so they need
no new area). Open question Q1 below.

**W2. The `knowledge` step kind has no fields and no exemplar.** `docs/TRD.md` line 597 and `contracts/schemas/cookbook.v1.json`
`StepSpec` (dumped on 2026-11-10: `kind` is a plain string; no `sub_question`, `route` or `kinds` fields) define
`kind: knowledge`, but none of the four exemplars uses it, and the M6 contract that would give it fields is not
drafted. Consequence for this area: a research cookbook cannot be authored against the `knowledge` kind today. The
drafts use `agent_task` steps run by the `researcher` with the frozen researcher tool grants
(`docs/contracts/M5a.md` §5, line 245) and say so; when M6 freezes the `knowledge` kind, the steps convert. Open
question Q2.

**W3. `cookbook-factory` proves goldens but never checks that a cookbook's body teaches what its tables decide.**
`.claude/workflows/cookbook-factory.js` lines 74–86: the Author phase writes the body, the Prove phase compiles and
runs goldens, the Review phase "tries to break" tables and checks. Nothing asserts that every `out.*` value a table
can emit is explained in the body's `### <step>` section or the pack's SKILL.md. For reasoning-pattern cookbooks,
whose value is in the body text the agent reads, this matters more. Proposed fix (M9a, workflow only): a Prove
sub-step that greps each table's output literals against the body and SKILL.md and lists the unexplained ones.

## 4. Items a methodologist must confirm before authoring

1. **Multiplicity across harvested candidates** (`research.insight`): the draft applies Benjamini–Hochberg across
   *all* candidates examined (reported or not) and labels the result exploratory. Alternative: Holm (family-wise).
   The draft's position: FDR control is the right frame for hypothesis generation; FWER for confirmation. Confirm.
2. **Regression-to-the-mean screen** (`insight.rtm_screen`): the expected regression used is
   E[post | selected] − mean = ρ · (mean_pre_selected − mean_pre_all) under equal pre/post variances (Barnett, van
   der Pols & Dobson 2005, "Regression to the mean: what it is and how to deal with it", Int J Epidemiol 34:215).
   Confirm the equal-variance simplification is acceptable for a *screen* (status `warn`, never `fail`).
3. **Simpson screen threshold**: the draft flags a reversal (sign of the weighted within-stratum effect differs
   from the aggregate) as `warn`, and an attenuation of more than 50 % as `warn` with a note. The 50 % is a named
   constant (`SIMPSON_ATTENUATION_WARN`), not a derived value. Confirm or replace.
4. **Mix/rate decomposition convention** (`bi.metrics`): current-period weights for the rate term, base-period
   rates for the mix term; symmetric variant offered. Confirm.
5. **Change vs noise**: the draft reports the change in units of the historical period-over-period change's
   median absolute deviation (robust z) with at least 8 past periods, else "no noise reference". Confirm the
   minimum history and the robust scale.
6. **Specification-curve inference** (`stats.robustness`): joint permutation inference only for randomised
   designs; descriptive summaries otherwise. Confirm.
7. **Practical threshold default** (`research.insight`): when the owner gives none, the draft uses 0.1 pooled SD
   for continuous outcomes and 0.5 percentage points for rates, *stated as a default in the memo*. These are
   conventions (Cohen 1988 calls 0.2 "small"; 0.1 SD is deliberately below it so nothing practically relevant is
   discarded). Confirm or make the owner answer mandatory.
8. **VoI ordinal rules** (`research.framing`): the priority table encodes "no decision → park", "answer already
   believed → low value", "irreversible + uncertain + feasible → now". These follow Howard 1966 and Raiffa &
   Schlaifer 1961 qualitatively; the ordinal is not a computed EVPI. Confirm the rows.
9. **Direction feasibility rows for causal questions**: "randomisation possible → design an experiment instead of
   fixing identification" is a value judgement (Kohavi, Tang & Xu 2020 would agree; a methodologist may want the
   observational path offered as an alternative row, which the table does by listing it under `alternatives`).

## 5. Open questions for the lead

- **Q1 (area).** Keep the reasoning-pattern cookbooks under `research.*` (no format change) or add a `reason.*`
  area to `COOKBOOKS.md` §10? The drafts assume `research.*`.
- **Q2 (knowledge steps).** Should the direction-development draft wait for M6's `knowledge` step contract, or
  ship in M9a with `agent_task` researcher steps and convert later? The draft ships as `agent_task` and marks the
  conversion points.
- **Q3 (where insight identification runs).** As a standalone cookbook the owner asks for ("what did we learn
  from these runs?"), or as a step the reporter cookbooks chain by matching `produces`/`requires` kinds
  (`COOKBOOKS.md` §9 step 4 "chain cookbooks by matching produces kinds to requires kinds")? The draft declares
  `requires` on `result.json` artifacts so both work; the default `match` makes it standalone.
- **Q4 (pack naming).** `research.insight` and `stats.robustness` are new pack ids. The catalogue says small packs
  merge at M9 (`COOKBOOKS.md` line 540). Merge candidates: `research.insight` → `research.framing`;
  `stats.robustness` → `stats.test_selection`. The drafts keep them separate so ownership stays disjoint during
  authoring.
- **Q5 (recipes).** Each draft needs an owner-facing recipe (`RECIPE_BOOK.md` §2, built by the factory). Draft
  `example_request` lines are given in each cookbook's body under "Recipe seed" so the CI dry-run classification
  check can be written when the recipe exists.

## 6. What was not verified

- No draft was compiled with `dsa plan compile` or run through `dsa cookbook test`: both need the orchestrator
  stack, which this proposal must not touch. The CSV tables and goldens *were* validated with the reference
  evaluator `skills/_shared/decision_table.py` (read only; the run log is in `validation-log.md`).
- The check functions in `drafts/skills/*/checks/*.py` are specifications with reference formulas; their pytest
  files were run against the project venv only where the venv had numpy and scipy (`validation-log.md` says which).
- Library availability in `ds-py` / `ds-py-ml` for the drafts' procedures (for example `scipy.stats.false_discovery_control`,
  present from SciPy 1.11) was not checked against `images/ds-py/requirements.lock`; the drafts implement Holm and
  BH in numpy so they do not depend on it.
