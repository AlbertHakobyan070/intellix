---
id: research.insight_identification
version: 0.1.0
title: Insight identification — from results to tested, graded candidate insights
area: research
status: draft
tier_min: T1
desk: analyst.statistics
match:
  intents: [insight_identification, results_interpretation, findings_review, what_did_we_learn]
  keywords: [insight, insights, findings, what stands out, so what, takeaways, learnings, surprising, interpret these results, what does this mean]
  data_kinds: [result.json, tabular.summary, report.md, figure.png]
  question_kinds: [empirical]
params:
  results: {type: "list[artifact_ref]", required: true, description: "result artifacts (result.json, tables, figures, reports) of earlier runs or steps to harvest candidates from"}
  data: {type: artifact_ref, default: null, description: "the dataset the results were computed from; needed for the challenge screens that recompute"}
  decision_context: {type: string, default: null, description: "the decision the owner faces; a candidate is 'linked' when it would change it"}
  design_kind: {type: enum, values: [randomised, observational, unknown], default: unknown, description: "how the compared groups came to be; unknown is treated as observational and the owner is asked"}
  practical_threshold: {type: float, default: null, min: 0, description: "smallest effect that matters, on the metric scale; when null the thresholds gate asks the owner"}
  alpha: {type: float, default: 0.05, min: 0.001, max: 0.2}
  multiplicity: {type: enum, values: [holm, benjamini_hochberg], default: benjamini_hochberg, description: "adjustment over every candidate examined"}
  max_candidates: {type: int, default: 12, min: 1, max: 40}
requires:
  - {name: results, kind: artifact.set}
  - {name: data, kind: dataset.tabular, contract: tabular.v1, when: "params.data != null"}
produces:
  - {name: candidates, kind: result.json, schema: insight_candidates.v1}
  - {name: insight_tests, kind: result.json, schema: insight_tests.v1}
  - {name: insights, kind: result.json, schema: insights.v1, deliverable: true}
  - {name: insight_memo, kind: report.md, deliverable: true}
preregistration: null
skills: [research.insight, stats.test_selection]
steps:
  - id: harvest
    kind: agent_task
    agent: analyst
    desk: statistics
    skills: [research.insight]
    inputs: [{name: results}]
    outputs: [{name: candidates, kind: result.json, schema: insight_candidates.v1}]
    tools: [artifact.read, artifact.write, sandbox.exec, knowledge.ask, ask_owner]
    side_effect_max: L1
    acceptance:
      - {check: schema.json, args: {schema: insight_candidates.v1}, on_fail: retry}
      - {check: insight.candidates_anchored, on_fail: retry}
      - {check: insight.candidate_count_max, args: {max: $params.max_candidates}, on_fail: retry}
    budget: {usd: 0.25, tokens: 80000, wall_s: 300, tool_calls: 15}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 90, p90_s: 240}
  - id: thresholds
    kind: gate
    when: "params.practical_threshold == null or params.decision_context == null"
    depends_on: [harvest]
    gate:
      kind: question
      prompt: "Two things decide how the candidates are graded. (1) What is the smallest effect that would matter to you, on the metric's own scale? (2) Which decision would any of these change?"
      fields: [practical_threshold, decision_context]
      default: {practical_threshold: pack_default, decision_context: none}
      timeout_s: 86400
    outputs: [{name: thresholds, kind: result.json, schema: insight_thresholds.v1}]
    on_exhausted: degrade:practical_threshold_default
  - id: ladder
    kind: map
    over: candidates
    item: candidate
    depends_on: [harvest]
    tool: tables.evaluate
    args:
      table: skills/research.insight/tables/insight_test_ladder.csv
      inputs:
        candidate: {type: $item.type, selected_on_extreme: $item.selected_on_extreme, strata_available: $item.strata_available}
        design: {kind: $params.design_kind}
    outputs: [{name: ladder, kind: method_choice.json, schema: method_choice.v1}]
  - id: challenge
    kind: agent_task
    agent: analyst
    desk: statistics
    skills: [research.insight, stats.test_selection]
    depends_on: [ladder, thresholds]
    inputs:
      - {name: candidates, from: harvest.candidates}
      - {name: ladder, from: ladder.ladder}
      - {name: thresholds, from: thresholds.thresholds, optional: true}
      - {name: data, optional: true}
    outputs:
      - {name: insight_tests, kind: result.json, schema: insight_tests.v1}
      - {name: screen_figures, kind: figure.png}
    tools: [artifact.read, artifact.write, sandbox.exec, knowledge.ask]
    side_effect_max: L1
    acceptance:
      - {check: schema.method_choice_within_options, args: {choice: $steps.ladder.ladder}, on_fail: retry}
      - {check: insight.multiplicity_disclosed, args: {method: $params.multiplicity, alpha: $params.alpha}, on_fail: retry, blocking: true}
      - {check: insight.practical_threshold_stated, on_fail: retry, blocking: true}
      - {check: insight.simpson_screen, on_fail: warn}
      - {check: insight.rtm_screen, on_fail: warn}
      - {check: repro.seeded, on_fail: warn}
    budget: {usd: 0.45, tokens: 160000, wall_s: 900, tool_calls: 25}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: replan
    eta_prior: {p50_s: 240, p90_s: 600}
  - id: grade
    kind: map
    over: insight_tests
    item: tested
    depends_on: [challenge]
    tool: tables.evaluate
    args:
      table: skills/research.insight/tables/insight_grade.csv
      inputs:
        tests: {dq_passed: $item.dq_passed, alternatives_open: $item.alternatives_open, ci_excludes_null: $item.ci_excludes_null, practical_threshold_met: $item.practical_threshold_met, multiplicity_adjusted_significant: $item.multiplicity_adjusted_significant}
        decision: {linked: $item.decision_linked}
    outputs: [{name: grades, kind: method_choice.json, schema: method_choice.v1}]
  - id: memo
    kind: agent_task
    agent: reporter
    depends_on: [grade]
    inputs:
      - {name: candidates, from: harvest.candidates}
      - {name: insight_tests, from: challenge.insight_tests}
      - {name: grades, from: grade.grades}
      - {name: thresholds, from: thresholds.thresholds, optional: true}
    outputs:
      - {name: insights, kind: result.json, schema: insights.v1}
      - {name: insight_memo, kind: report.md}
    tools: [artifact.read, evidence.lookup, report.render]
    side_effect_max: L1
    acceptance:
      - {check: report.numbers_traced, on_fail: retry}
      - {check: report.claims_cited, on_fail: retry}
      - {check: report.citations_resolve, on_fail: retry}
      - {check: report.limitations_present, on_fail: retry}
      - {check: insight.grade_matches_table, args: {grades: $steps.grade.grades}, on_fail: retry, blocking: true}
      - {check: insight.exploratory_labelled, on_fail: retry, blocking: true}
      - {check: critic, rubric: skills/research.insight/rubrics/insight.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.25, tokens: 80000, wall_s: 300, tool_calls: 8}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 90, p90_s: 240}
budgets:
  T1: {usd: 0.60, wall_s: 1200}
  T2: {usd: 1.80, wall_s: 3600}
eta_priors:
  harvest: {p50_s: 90, p90_s: 240}
  thresholds: {p50_s: 600, p90_s: 43200}
  ladder: {p50_s: 2, p90_s: 5}
  challenge: {p50_s: 240, p90_s: 600}
  grade: {p50_s: 2, p90_s: 5}
  memo: {p50_s: 90, p90_s: 240}
knowledge:
  noetrix_queries: ["garden of forking paths multiple comparisons exploratory", "Simpson's paradox stratified estimate", "regression to the mean before after selected extreme", "equivalence testing smallest effect size of interest", "practical significance versus statistical significance"]
  argus: never
goldens: [goldens/insight_known_candidates.yaml, goldens/insight_segment_fishing_trap.yaml, goldens/insight_rtm_trap.yaml]
changelog:
  - {version: 0.1.0, date: 2026-11-10, note: "DRAFT (Fable review): first version; the pack research.insight is drafted beside it"}
---

# Insight identification

**Status: DRAFT proposal, not in `cookbooks/`.** Written in the live format so it
can be adopted by `cookbook-factory` with no re-authoring. See
`docs/proposals/2026-11-10-fable/03-cookbooks-skills/catalogue-gaps.md` §1.1.

## Purpose

Results are numbers; insights are claims the numbers support once the usual ways
of being fooled have been tested. This cookbook harvests every candidate claim
from a set of results, names (from a table) the alternative explanations each
kind of claim must survive, runs the deterministic screens, grades what survives,
and writes a memo whose headline is *a ranked list of hypotheses worth
pre-registering*, never a finding. It exists so that "the interesting bit" of an
analysis is a traced, tested object rather than a sentence an agent wrote.

Recipe seed (`RECIPE_BOOK.md` format): *"Here are the three analyses from last
month. What did we actually learn, and what should we test next?"*

## When to use, when not

Use it after one or more analyses have produced artifacts (a dashboard, an A/B
read-out, a model evaluation, an EDA) and the owner asks what they mean, what
stands out, or what to do next. Use it on exploratory output: it is the step that
turns exploration into pre-registration candidates.

Do not use it to *confirm* anything. It has no pre-registration (`preregistration:
null`) because every candidate is chosen after the data were seen; a candidate
that matters goes to the confirmatory cookbook its ladder row names
(`stats.ab_test`, `causal.observational_ate`, `ts.diagnostics`, ...). Do not use it
when the results have no cell-level artifacts (a pasted screenshot): the harvest
cannot anchor candidates and fails `insight.candidates_anchored`.

## Procedure

Decision tables: `skills/research.insight/tables/insight_test_ladder.csv` (per
candidate type and design: uncertainty method, alternatives to screen, robustness
variants, confirmatory path, whether causal language is allowed) and
`skills/research.insight/tables/insight_grade.csv` (test results and decision
link → grade). Deterministic checks: `insight.candidates_anchored`,
`insight.multiplicity_disclosed`, `insight.practical_threshold_stated`,
`insight.simpson_screen`, `insight.rtm_screen`, `insight.grade_matches_table`,
`insight.exploratory_labelled`, plus the platform `report.*` checks.

### `harvest`

1. Read every result artifact. For each number or pattern that could be a claim,
   write a candidate: `id`, `type` (one of the ladder's `candidate.type` values),
   `claim` (one sentence, associational wording), `anchors` (cell locators the
   claim rests on), `selected_on_extreme` (true when it is a before–after change
   on units picked for being extreme), `strata_available` (a composition variable
   exists), and the nominal p-value or interval already in the artifact, if any.
2. Record every candidate examined, including the dull ones; the multiplicity
   adjustment runs over all of them. Cap at `max_candidates`; when more exist,
   keep the ones with the largest standardised effect and say how many were
   dropped.
3. If a candidate's type is unclear, ask the owner (`ask_owner`) rather than
   guess; the ladder's `default` row handles a missing type but grades it C.

### `thresholds` (gate, when the owner gave no threshold or decision)

The owner states the smallest effect that matters and the decision at stake. On
timeout the pack defaults apply (0.1 SD for a continuous metric, 0.5 percentage
points for a proportion) under the named degradation
`practical_threshold_default`, which the memo banner shows.

### `ladder` (table lookup, one `MethodChoice` per candidate)

The table fixes, per candidate, what "tested" means. No agent chooses the
alternatives to consider; the row does. The `MethodChoice` records the rule hit,
the alternatives rows, `why_not` and the source.

### `challenge`

1. For each candidate run the uncertainty method the row names (a bootstrap or
   the `stats.test_selection` estimator; HAC standard errors for a trend).
2. Run every screen with a check: multiplicity over *all* candidates
   (`insight.multiplicity_disclosed`), practical threshold
   (`insight.practical_threshold_stated`), Simpson (`insight.simpson_screen`, when
   strata exist), regression to the mean (`insight.rtm_screen`, when
   `selected_on_extreme`), and the data-quality screens (`dq.*`).
3. For alternatives without a check (`confounding`, `reverse_causation`,
   `seasonality`, `logging_or_measurement_change`, ...), write one paragraph each
   with the evidence used; an alternative not addressed counts as open.
4. Write `insight_tests.json`: per candidate the screen results, the count of
   open alternatives, `ci_excludes_null`, `practical_threshold_met`,
   `multiplicity_adjusted_significant`, `dq_passed`, `decision_linked`.

### `grade` (table lookup)

`insight_grade.csv` maps the test results to `A_actionable`, `B_promising`,
`C_weak` or `D_discard`, with the next step. A grade is never set by hand.

### `memo`

From `skills/research.insight/templates/insight_memo.md`: the candidates under an
"Exploratory candidates" heading, ranked by grade then by evidence, each with its
anchors, screens, open alternatives and confirmatory path. `## Result` states
how many candidates were examined and the adjustment used.

## Interpretation language

- Grade A: "the data support X; a pre-registered `<cookbook>` run would confirm
  it; we recommend testing with threshold t."
- Grade B: "X is consistent with the data; one alternative (Y) remains open."
- Grade C: "X is not distinguishable from chance over N candidates examined" or
  "X is detectable but smaller than the threshold that matters (t)."
- Grade D: "the data-quality screen Z failed; nothing can be said about X until
  it is fixed."
- Causal verbs only where the ladder row allows them (randomised designs).
- Multiplicity always as a count: "one of 40 segments examined".

## Pitfalls

| Failure mode | What goes wrong | Caught by |
|---|---|---|
| Fishing | the one significant segment of forty is reported alone | `insight.multiplicity_disclosed` over all candidates; `harvest` records every candidate |
| Regression to the mean | "the worst stores improved after the programme" | `insight.rtm_screen` on `selected_on_extreme` candidates |
| Composition | an aggregate difference that reverses within strata | `insight.simpson_screen` |
| Statistically-but-not-practically | a tiny effect with a narrow interval becomes a recommendation | `insight.practical_threshold_stated` |
| Null read as absence | "no effect" from a non-significant p | the `null_result` row demands an equivalence interval against the threshold |
| Generated evidence | a Noetrix `generated` sentence or the agent's own prose cited as support | `report.citations_resolve`; rubric blocking condition |
| Grade drift | the memo upgrades a C to a recommendation | `insight.grade_matches_table`, `insight.exploratory_labelled` |
| Unanchored candidate | a claim with no cell behind it | `insight.candidates_anchored` |

### For the methodologist

1. BH as the default over candidates (FDR control suits a screening list); Holm
   when the owner will act on any single candidate. Confirm.
2. The RTM screen assumes equal pre/post variances; the general form uses
   ρ·σ_post/σ_pre. Confirm the simplification or extend the check.
3. `SIMPSON_ATTENUATION_WARN = 0.5` and the RTM `z_margin = 2` are conventions.
4. Practical-threshold defaults (0.1 SD; 0.5 pp). Confirm or replace by "no
   grade above C without an owner threshold".
5. The ladder's `trend` row prescribes HAC (Newey–West) slope intervals; confirm
   the rank-based alternative (Mann–Kendall) as the robustness variant.

### Format notes

- `map` steps use `over`/`item` (schema StepSpec); `$item.<field>` is the natural
  reference but is not in the documented `$` grammar (COOKBOOKS.md §3.3). Open
  question Q6 in `catalogue-gaps.md`.
- `insight.candidate_count_max`, `insight.candidates_anchored`,
  `insight.grade_matches_table` and `insight.exploratory_labelled` read plan or
  report text and are therefore *platform* checks (M5-D4), proposed in the pack's
  `checks.yaml` as comments, to be registered in code at M6+.

## References

- Gelman, A. & Loken, E. (2014). The statistical crisis in science. *American Scientist* 102(6):460.
- Holm, S. (1979). A simple sequentially rejective multiple test procedure. *Scand. J. Stat.* 6:65–70.
- Benjamini, Y. & Hochberg, Y. (1995). Controlling the false discovery rate. *JRSS-B* 57(1):289–300.
- Barnett, A. G., van der Pols, J. C. & Dobson, A. J. (2005). Regression to the mean: what it is and how to deal with it. *Int. J. Epidemiol.* 34(1):215–220.
- Simpson, E. H. (1951). The interpretation of interaction in contingency tables. *JRSS-B* 13(2):238–241.
- Lakens, D. (2017). Equivalence tests. *Soc. Psychol. Personal. Sci.* 8(4):355–362.
- Altman, D. G. & Bland, J. M. (1995). Absence of evidence is not evidence of absence. *BMJ* 311:485.
- Wang, R., Lagakos, S. W., Ware, J. H., Hunter, D. J. & Drazen, J. M. (2007). Statistics in medicine: reporting of subgroup analyses. *NEJM* 357:2189–2194.
- Newey, W. K. & West, K. D. (1987). A simple, positive semi-definite, heteroskedasticity and autocorrelation consistent covariance matrix. *Econometrica* 55(3):703–708.
- Anscombe, F. J. (1973). Graphs in statistical analysis. *Am. Stat.* 27(1):17–21.
- Kohavi, R., Tang, D. & Xu, Y. (2020). *Trustworthy Online Controlled Experiments*, ch. 17, 19, 21.
