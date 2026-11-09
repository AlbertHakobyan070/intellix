---
name: research.framing
version: 0.2.0-draft
description: Turn a vague owner question into typed sub-questions, falsifiable hypotheses and ranked, feasible research directions, with an explicit stop rule; prior work comes from Noetrix and ARGUS, never from a generated sentence.
provides:
  tables: [tables/task_type.csv, tables/direction_feasibility.csv, tables/voi_priority.csv]
  checks: [checks/framing_checks.py]
  rubrics: [rubrics/framing.v1.md]
  templates: [templates/research_brief.md]
loads_for: [research.problem_framing, research.direction_development, research.lit_review]
desk: planner
---

# research.framing

**Status: DRAFT proposal (Fable review 2026-11-10).** `research.framing` and its
`task_type` table are already in the catalogue (COOKBOOKS.md §10, W2) but not
written; this draft adds two tables and four checks to that planned pack, so the
pack name is reused on purpose. `tables/task_type.csv` is not drafted here.

## 1. Vocabulary

- **Sub-question**: a leaf of the question tree; each carries a CONSENSUS D9
  knowledge kind (`empirical`, `method`, `procedure`, `definition`, `current_fact`,
  `literature`, `owner_context`, `derivation`, `tooling`) that fixes where its
  answer comes from (compute, Noetrix, light web, ARGUS, the owner).
- **Hypothesis**: a claim with an *estimand* (the quantity, on an inventoried
  column or a planned collection) and a *refuting observation* (`refuted_if`).
- **Direction**: a hypothesis plus the first cookbook that would test it, a
  feasibility verdict and a priority.
- **Value of information (VoI)**: how much knowing the answer would change the
  owner's decision. Here it is an *ordinal* (P1–P4) from `voi_priority.csv`; a
  numeric expected value of perfect information is computed only when the owner
  gives payoffs for each action and state (Howard 1966; Raiffa & Schlaifer 1961).
- **Stop rules**: for *generating* directions (`covered`: every leaf has a
  direction or a recorded gap; `marginal_value`: the last two directions scored
  P3 or lower; `budget`), and for *each inquiry* (the result that would end it).

## 2. Inputs the tables read

`direction_feasibility.csv`: `direction.kind` (`knowledge`, `descriptive`,
`predictive`, `forecasting`, `causal`), `data.available`, `data.n_vs_required`
(`below`, `near`, `above`, from the power or learning-curve rule of thumb the
direction's cookbook states), `identification.confounders_measured` (`none`,
`partial`, `all`), `design.randomisation_possible`, `data.history_vs_horizon`
(`short`, `adequate`).

`voi_priority.csv`: `direction.verdict` (the feasibility output), `decision.exists`,
`decision.reversible`, `prior.uncertainty` (`low`, `medium`, `high`: the owner's own
confidence, elicited), `cost.tier` (`T0`–`T3`).

## 3. Procedure (the `research.direction_development` cookbook drives it)

1. Elicit: the decision, what the owner already believes, how confident, what is
   reversible, what data exists.
2. Decompose the question into at most 12 typed leaves (`research.subquestions_typed`).
3. Consult prior work per leaf of kind `method`, `literature`, `owner_context`
   (Noetrix `concept`/`code` for the owner's notes and books; ARGUS when the plan
   allows a literature pass). Every claim carries provenance; `generated` is refused
   (`research.model_knowledge_labelled`).
4. Write hypotheses with `refuted_if` (`research.hypotheses_falsifiable`).
5. Feasibility per direction (`tables.evaluate`), then priority (`tables.evaluate`).
6. Record the stop rule that fired and each direction's inquiry stop criterion
   (`research.stop_rule_recorded`).
7. The brief lists directions by priority with the first cookbook each would run;
   infeasible ones stay listed with their blocker.

## 4. Rules that keep it honest

- A `knowledge` leaf is answered from Noetrix or the web, never by a computation
  on the owner's data, and never by the model alone without the label
  "model knowledge, not evidence".
- A causal direction with no measured confounders and no possible randomisation
  is `infeasible`, and the brief says so; it does not become a "correlational
  analysis" quietly.
- The ordinal priority is never printed as a monetary value.

## 5. For the methodologist

1. The P1–P4 mapping in `voi_priority.csv` (irreversible + high uncertainty + feasible
   now → P1) is a convention; confirm or replace it with a scored rule.
2. `data.n_vs_required` leans on each cookbook's own sample-size rule; the framing
   pack should not duplicate those rules.
