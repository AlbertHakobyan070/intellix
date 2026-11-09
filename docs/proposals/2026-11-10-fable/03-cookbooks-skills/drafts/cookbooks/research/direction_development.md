---
id: research.direction_development
version: 0.1.0
title: Research direction development — from a vague question to ranked, feasible, falsifiable directions
area: research
status: draft
tier_min: T1
desk: planner
match:
  intents: [research_direction, problem_decomposition, what_should_we_investigate, hypothesis_generation, scoping]
  keywords: [where should we look, what should we investigate, research direction, hypotheses, scope, decompose, is it worth, what would it take, open question, explore]
  data_kinds: [none, tabular.any, text.notes]
  question_kinds: [empirical, method, literature, owner_context]
params:
  question: {type: string, required: true, description: "the owner's question, as asked"}
  decision_context: {type: string, default: null, description: "the decision the answer would inform; elicited when null"}
  data_inventory: {type: artifact_ref, default: null, description: "a catalogue of available tables and columns; built from the lake when null"}
  literature_pass: {type: bool, default: false, description: "allow an ARGUS literature pass for leaves of kind literature (costs apply)"}
  max_leaves: {type: int, default: 12, min: 2, max: 20}
  max_directions: {type: int, default: 6, min: 1, max: 12}
requires:
  - {name: data_inventory, kind: catalog.json, contract: data_inventory.v1, when: "params.data_inventory != null"}
produces:
  - {name: question_tree, kind: result.json, schema: question_tree.v1}
  - {name: prior_work, kind: evidence_bundle.json}
  - {name: hypotheses, kind: result.json, schema: hypotheses.v1}
  - {name: directions, kind: result.json, schema: directions.v1, deliverable: true}
  - {name: research_brief, kind: report.md, deliverable: true}
preregistration: null
skills: [research.framing, research.insight]
steps:
  - id: elicit
    kind: gate
    gate:
      kind: question
      prompt: "Before I break this down: (1) what decision would the answer change? (2) what do you currently believe the answer is, and how sure are you (low / medium / high)? (3) is that decision easy to reverse? (4) what data do you already have on this?"
      fields: [decision, prior_belief, prior_uncertainty, decision_reversible, data_hint]
      default: {decision: none, prior_belief: unknown, prior_uncertainty: high, decision_reversible: true, data_hint: none}
      timeout_s: 86400
    outputs: [{name: elicitation, kind: result.json, schema: elicitation.v1}]
    on_exhausted: degrade:elicitation_defaults
  - id: decompose
    kind: agent_task
    agent: planner
    skills: [research.framing]
    depends_on: [elicit]
    inputs: [{name: elicitation, from: elicit.elicitation}, {name: data_inventory, optional: true}]
    outputs: [{name: question_tree, kind: result.json, schema: question_tree.v1}]
    tools: [ask_owner, catalog.search, memory.search, noetrix.search]
    side_effect_max: L0
    acceptance:
      - {check: schema.json, args: {schema: question_tree.v1}, on_fail: retry}
      - {check: research.subquestions_typed, args: {max_leaves: $params.max_leaves}, on_fail: retry, blocking: true}
    budget: {usd: 0.20, tokens: 60000, wall_s: 300, tool_calls: 12}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 90, p90_s: 240}
  - id: prior_work
    kind: agent_task
    agent: researcher
    skills: [research.framing]
    depends_on: [decompose]
    inputs: [{name: question_tree, from: decompose.question_tree}]
    outputs:
      - {name: prior_work, kind: evidence_bundle.json}
      - {name: prior_work_claims, kind: result.json, schema: claims.v1}
    tools: [noetrix.search, noetrix.chunk, noetrix.evidence_pack, web.search, web.fetch, evidence.write, ask_owner, {id: argus.research, when: "params.literature_pass == true"}]
    side_effect_max: L1
    acceptance:
      - {check: research.model_knowledge_labelled, on_fail: retry, blocking: true}
      - {check: research.prior_work_consulted, on_fail: retry}
      - {check: report.citations_resolve, on_fail: retry}
    budget: {usd: 0.40, tokens: 120000, wall_s: 900, tool_calls: 30}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: degrade:prior_work_partial
    eta_prior: {p50_s: 240, p90_s: 720}
  - id: hypothesize
    kind: agent_task
    agent: planner
    skills: [research.framing]
    depends_on: [prior_work]
    inputs:
      - {name: question_tree, from: decompose.question_tree}
      - {name: prior_work, from: prior_work.prior_work}
      - {name: data_inventory, optional: true}
    outputs: [{name: hypotheses, kind: result.json, schema: hypotheses.v1}]
    tools: [ask_owner, memory.search, noetrix.search, catalog.search]
    side_effect_max: L0
    acceptance:
      - {check: schema.json, args: {schema: hypotheses.v1}, on_fail: retry}
      - {check: research.hypotheses_falsifiable, on_fail: retry, blocking: true}
    budget: {usd: 0.20, tokens: 60000, wall_s: 300, tool_calls: 10}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 90, p90_s: 240}
  - id: feasibility
    kind: map
    over: hypotheses
    item: h
    depends_on: [hypothesize]
    tool: tables.evaluate
    args:
      table: skills/research.framing/tables/direction_feasibility.csv
      inputs:
        direction: {kind: $item.direction_kind}
        data: {available: $item.data_available, n_vs_required: $item.n_vs_required, history_vs_horizon: $item.history_vs_horizon}
        identification: {confounders_measured: $item.confounders_measured}
        design: {randomisation_possible: $item.randomisation_possible}
    outputs: [{name: feasibility, kind: method_choice.json, schema: method_choice.v1}]
  - id: priority
    kind: map
    over: hypotheses
    item: h
    depends_on: [feasibility]
    tool: tables.evaluate
    args:
      table: skills/research.framing/tables/voi_priority.csv
      inputs:
        direction: {verdict: $steps.feasibility.feasibility[$item.id].out.verdict}
        decision: {exists: $steps.elicit.elicitation.decision_exists, reversible: $steps.elicit.elicitation.decision_reversible}
        prior: {uncertainty: $steps.elicit.elicitation.prior_uncertainty}
        cost: {tier: $item.cost_tier}
    outputs: [{name: priority, kind: method_choice.json, schema: method_choice.v1}]
  - id: directions
    kind: agent_task
    agent: planner
    skills: [research.framing]
    depends_on: [priority]
    inputs:
      - {name: hypotheses, from: hypothesize.hypotheses}
      - {name: feasibility, from: feasibility.feasibility}
      - {name: priority, from: priority.priority}
    outputs: [{name: directions, kind: result.json, schema: directions.v1}]
    tools: [ask_owner, catalog.search]
    side_effect_max: L0
    acceptance:
      - {check: schema.json, args: {schema: directions.v1}, on_fail: retry}
      - {check: research.directions_ranked_by_table, args: {feasibility: $steps.feasibility.feasibility, priority: $steps.priority.priority}, on_fail: retry, blocking: true}
      - {check: research.stop_rule_recorded, on_fail: retry, blocking: true}
    budget: {usd: 0.15, tokens: 40000, wall_s: 240, tool_calls: 6}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 60, p90_s: 180}
  - id: brief
    kind: agent_task
    agent: reporter
    depends_on: [directions]
    inputs:
      - {name: directions, from: directions.directions}
      - {name: question_tree, from: decompose.question_tree}
      - {name: prior_work, from: prior_work.prior_work}
      - {name: elicitation, from: elicit.elicitation}
    outputs:
      - {name: research_brief, kind: report.md}
      - {name: brief_claims, kind: result.json, schema: claims.v1}
    tools: [artifact.read, evidence.lookup, report.render]
    side_effect_max: L1
    acceptance:
      - {check: report.numbers_traced, on_fail: retry}
      - {check: report.claims_cited, on_fail: retry}
      - {check: report.citations_resolve, on_fail: retry}
      - {check: report.limitations_present, on_fail: retry}
      - {check: research.model_knowledge_labelled, on_fail: retry, blocking: true}
      - {check: critic, rubric: skills/research.framing/rubrics/framing.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.20, tokens: 60000, wall_s: 300, tool_calls: 6}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 90, p90_s: 240}
budgets:
  T1: {usd: 0.70, wall_s: 1800}
  T2: {usd: 2.50, wall_s: 5400}
eta_priors:
  elicit: {p50_s: 600, p90_s: 43200}
  decompose: {p50_s: 90, p90_s: 240}
  prior_work: {p50_s: 240, p90_s: 720}
  hypothesize: {p50_s: 90, p90_s: 240}
  feasibility: {p50_s: 2, p90_s: 5}
  priority: {p50_s: 2, p90_s: 5}
  directions: {p50_s: 60, p90_s: 180}
  brief: {p50_s: 90, p90_s: 240}
knowledge:
  noetrix_queries: ["problem decomposition issue tree MECE", "falsifiability refutation hypothesis", "value of information decision analysis", "strong inference Platt alternative hypotheses", "identification strategy confounding measured"]
  argus: allowed
goldens: [goldens/direction_known_tree.yaml, goldens/direction_generated_evidence_trap.yaml]
changelog:
  - {version: 0.1.0, date: 2026-11-10, note: "DRAFT (Fable review): first version; extends the planned research.framing pack with two tables and four checks"}
---

# Research direction development

**Status: DRAFT proposal, not in `cookbooks/`.** See
`docs/proposals/2026-11-10-fable/03-cookbooks-skills/catalogue-gaps.md` §1.2.
The catalogue's `research.problem_framing` (W2) types a *task*; this cookbook
sits before it, when the owner has a question but not yet a task.

## Purpose

Turn "why is churn up?" or "is there anything in the sensor data?" into a small
set of directions, each with a falsifiable hypothesis, the first cookbook that
would test it, a feasibility verdict, a priority that reflects what knowing the
answer is worth to the owner's decision, and the result that would end the
inquiry. Prior work comes from the owner's own notes and books (Noetrix) and,
when allowed, the literature (ARGUS); a sentence the model generated is labelled
as such and never counts as evidence.

Recipe seed: *"Our retention has been slipping for two quarters and I don't
know where to start. What should we look into first?"*

## When to use, when not

Use it when the owner's question has no single estimand yet, when several
analyses could be run and it is unclear which is worth it, or at the start of a
project. Use it after `research.insight_identification` has produced grade-B
candidates: they are inputs to `hypothesize`.

Do not use it when the task is already typed (`research.problem_framing` does
that), when the owner wants a specific analysis run, or to answer a
knowledge-only question (a `knowledge` leaf is answered by the researcher route
and the cookbook stops there).

## Procedure

Decision tables: `skills/research.framing/tables/direction_feasibility.csv`
(direction kind, data, identification, design → verdict, first cookbook, blocker)
and `skills/research.framing/tables/voi_priority.csv` (verdict, decision,
uncertainty, cost → P1–P4). Deterministic checks:
`research.subquestions_typed`, `research.hypotheses_falsifiable`,
`research.stop_rule_recorded`, `research.model_knowledge_labelled`,
`research.prior_work_consulted`, `research.directions_ranked_by_table`.

### `elicit` (gate)

The owner states the decision, their current belief and confidence, whether the
decision is reversible, and what data exists. These four answers feed the
priority table directly; on timeout the defaults (no decision, high uncertainty,
reversible) apply under `elicitation_defaults`, which lowers every priority to
at most P2 and says so in the brief.

### `decompose`

1. Build a question tree: the owner's question at the root, sub-questions as
   children, leaves small enough that one analysis or one lookup answers each.
2. Type every leaf with a CONSENSUS D9 knowledge kind. The kind decides the
   route: `empirical` and `derivation` → compute on data; `method`, `definition`,
   `procedure` → Noetrix; `current_fact`, `tooling` → light web; `literature` →
   ARGUS (if allowed); `owner_context` → ask the owner.
3. At most `max_leaves` leaves; a part of the question left out is recorded as
   `out_of_scope` with a reason.

### `prior_work`

1. For each `method`, `literature` and `owner_context` leaf, search the owner's
   vault (`noetrix.search`, `noetrix.evidence_pack`); record an EvidenceBundle or
   an explicit `gap`.
2. Every claim carries provenance (`authored`, `source`, `web`, `owner`, `model`).
   Noetrix `generated` text is never cited. Model knowledge is allowed only with
   the label "model knowledge, not evidence".
3. ARGUS runs only for `literature` leaves and only when `literature_pass` is
   true; its budget is the step's.

### `hypothesize`

For each empirical leaf write one or more hypotheses: `claim`, `estimand`
(`quantity` on an inventoried column or a planned collection, `population`,
`comparison`), `refuted_if` (the observation that would make the owner drop it),
`direction_kind` (`knowledge`, `descriptive`, `predictive`, `forecasting`,
`causal`), and the feasibility inputs the table reads. A hypothesis nothing
could refute is a belief; it is recorded as such and not carried forward.

### `feasibility` and `priority` (table lookups)

Feasibility first: it can stop a direction (`infeasible`,
`answer_from_knowledge`, `needs_design_change`). Priority then: an ordinal
P1–P4 from the decision's existence, reversibility, the owner's uncertainty and
the cost tier. A numeric expected value of perfect information is computed
only when the owner has given payoffs for each action and state; otherwise the
brief says "ordinal priority" and nothing else.

### `directions`

Assemble `directions.json`: per hypothesis the two `MethodChoice`s, the first
cookbook, the blocker, the inquiry stop criterion ("stop when the interval
excludes 0 or lies inside ±t", "stop when MASE < 1 on the back-test", ...). Record
which generation stop rule fired: `covered` (every leaf has a direction or a
gap), `marginal_value` (the last two directions scored P3 or lower), or `budget`.

### `brief`

From `skills/research.framing/templates/research_brief.md`: decision first,
directions by priority, the tree, prior work with provenance, limitations.

## Interpretation language

- "Direction 1 (P1): test whether completing onboarding lowers 30-day churn;
  refuted if the adjusted risk difference's interval lies above −0.5 pp; first
  cookbook `causal.observational_ate`; feasible now; stop when the interval
  excludes 0 or lies inside ±0.5 pp."
- "Direction 4 is infeasible as a causal question: no confounder is measured and
  randomisation is not possible. A descriptive version is listed as Direction 5."
- Never "the most valuable direction is worth X" without owner payoffs.

## Pitfalls

| Failure mode | What goes wrong | Caught by |
|---|---|---|
| Untyped decomposition | a leaf is answered by computing on data when it is a definition or a literature question | `research.subquestions_typed`; the ladder of routes |
| Unfalsifiable hypothesis | "users feel better" with no estimand | `research.hypotheses_falsifiable` |
| Generated prior work | a Noetrix `generated` paragraph cited as what the owner's notes say | `research.model_knowledge_labelled`, `report.citations_resolve` |
| Quiet downgrade | an infeasible causal question becomes "a correlation analysis" without saying so | the feasibility table's `infeasible` row; rubric blocking condition |
| Fake precision | a monetary value of information from invented payoffs | rubric blocking condition |
| No end | directions with no stop criterion; generation that never stops | `research.stop_rule_recorded` |
| Priorities by hand | the planner re-ranks against the table | `research.directions_ranked_by_table` |

### For the methodologist

1. The P1–P4 mapping is a convention (irreversible + high uncertainty + feasible
   now → P1). Confirm or define a scored rule.
2. `data.n_vs_required` leans on each target cookbook's sample-size rule; confirm
   the framing pack does not need its own.
3. The `causal_randomise_instead` row: when randomisation is possible the
   direction becomes an experiment design, not an observational study. Confirm
   this is always the right default (cost and ethics may say otherwise).

### Format notes

- The `knowledge` step kind exists (TRD line 528; COOKBOOKS.md §3.2 line 97) but has
  no fields or exemplar, so `prior_work` is an `agent_task` for the researcher.
  When M6 defines `knowledge` steps, `prior_work` should become one per leaf.
- `priority`'s `$steps.feasibility.feasibility[$item.id]` indexes a map output by
  item id; this reference form is not in the documented grammar (open question Q6).
- Conditional tool grants (`{id: argus.research, when: ...}`) mirror the conditional
  skill form of `stats.ab_test` `analyze`; whether `tools` accepts it is not verified.

## References

- Platt, J. R. (1964). Strong inference. *Science* 146(3642):347–353.
- Popper, K. (1959). *The Logic of Scientific Discovery*, ch. 1, 4.
- Howard, R. A. (1966). Information value theory. *IEEE Trans. Syst. Sci. Cybern.* 2(1):22–26.
- Raiffa, H. & Schlaifer, R. (1961). *Applied Statistical Decision Theory*, ch. 4.
- Hernán, M. A. & Robins, J. M. (2020). *Causal Inference: What If*, ch. 1–3, 7.
- Hyndman, R. J. & Athanasopoulos, G. (2021). *Forecasting: Principles and Practice*, 3rd ed., ch. 5.
- CONSENSUS D9 and `docs/TRD.md` Knowledge routing (the kind → route table).
