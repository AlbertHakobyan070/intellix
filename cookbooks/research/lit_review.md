---
id: research.lit_review
version: 0.1.6
title: "Research brief: the literature from ARGUS and a concept from the owner's vault, in one cited report"
area: research
status: stable
tier_min: T2
desk: researcher.literature
explain:
  plain: "Answers a literature question and explains one concept in a short brief. Every statement is tied to a source that was checked, and a question no source covers is said to be uncovered, never filled in from memory."
  technical: "Two knowledge sub-questions routed by the D9 table (the literature question to the owner's vault first and to ARGUS for its gap, ADR-0020; the concept to the owner's vault), then one reporter step. Citations must resolve to verified items, a source's numbers are left out, and each bundle's route and warnings are stated."
match:
  intents: [literature_review, research_brief]
  keywords: [literature review, state of the art, what does the literature say, research brief, recent papers]
  data_kinds: [none]
  question_kinds: [literature, definition]
params:
  literature_question: {type: string, required: true, description: "the literature question, one sentence of 3 to 300 characters",
    label: "Literature question",
    explain: {plain: "What you want to know from the published research, in one sentence of at most 300 characters. A longer question is never shortened: over 300 characters ARGUS is skipped, and over 400 the plan is refused.",
      technical: "Sub-question text of kind literature, sent to ARGUS as its title (at most evidence.TITLE_MAX, 300 characters). V022 refuses more than 400 at compile. A text of 301 to 400 compiles, and the run then names `argus_failed` and follows the fallback route. It is never cut."}}
  concept_question: {type: string, required: true, description: "the method or definition the brief rests on, one sentence of 3 to 400 characters",
    label: "Concept to explain",
    explain: {plain: "A method or term the brief should explain from your own books, in one sentence of at most 400 characters.",
      technical: "Sub-question text of kind definition, routed to the owner's vault and then to labelled model knowledge, which is never cited; a longer text than 400 characters fails V022 at compile."}}
requires: []
produces:
  - {name: brief, kind: report.md, deliverable: true}
preregistration: null
skills: [knowledge.navigator]
steps:
  - id: research
    kind: knowledge
    title: Route each sub-question by its kind
    agent: researcher
    args:
      argus: allowed
      sub_questions:
        - {id: literature, kind: literature, text: $params.literature_question}
        - {id: concept, kind: definition, text: $params.concept_question}
    outputs:
      - {name: evidence_literature, kind: evidence.json, schema: evidence_bundle.v1}
      - {name: evidence_concept, kind: evidence.json, schema: evidence_bundle.v1}
    tools: [argus.research, noetrix.search, noetrix.evidence_pack, noetrix.chunk, web.search, web.fetch]
    side_effect_max: L2
    budget: {usd: 0.20, tokens: 40000, wall_s: 2400, tool_calls: 20}
    eta_prior: {p50_s: 600, p90_s: 1400}
  - id: report
    kind: agent_task
    agent: reporter
    depends_on: [research]
    inputs: [{name: evidence_literature, from: research.evidence_literature}, {name: evidence_concept, from: research.evidence_concept}]
    outputs: [{name: brief, kind: report.md}]
    tools: [artifact.read, evidence.lookup, report.render]
    side_effect_max: L1
    acceptance:
      - {check: report.citations_resolve, on_fail: retry}
      - {check: report.claims_cited, on_fail: retry}
      - {check: report.numbers_traced, on_fail: retry}
      - {check: report.limitations_present, on_fail: retry}
    budget: {usd: 0.45, tokens: 60000, wall_s: 180, tool_calls: 12}
    retry: {max_attempts: 2, on: [acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 90, p90_s: 240}
budgets:
  T2: {usd: 1.00, wall_s: 3600}
eta_priors:
  research: {p50_s: 600, p90_s: 1400}
  report: {p50_s: 90, p90_s: 240}
knowledge:
  noetrix_queries: []
  argus: allowed
goldens:
  - goldens/compile_t2.yaml
changelog:
  - {version: 0.1.6, date: 2026-12-04, note: "L-168: stable. Live demo (e) run 1 failed at intake: the T2 planner sees stable cookbooks only and a pin must be a stable T1 cookbook, so a draft was never selectable. Its compile golden is the known-truth golden; a trap golden cannot be written for a cookbook without data (expect.failure reads the profile step), and its traps are content tests (V022 never cuts, every claim cited)"}
  - {version: 0.1.5, date: 2026-12-04, note: "L-168: report usd cap 0.45 and tool_calls 12: it may read up to four items per bundle from two bundles before render, and each evidence.lookup is a model turn (live demo (d) run 7 spent 0.158 after five lookups); the T2 step sum is 0.65 of 1.00"}
  - {version: 0.1.4, date: 2026-12-04, note: "L-168: the report step reads an evidence item with evidence.lookup (M6 §3.7, now built) before citing it; under cloud_ok the bundle input shows ids only (live demo (d) run 6)"}
  - {version: 0.1.3, date: 2026-12-04, note: "L-168: the report step reads a bundle whole with artifact.read before citing it; the 600-char input preview ends inside the first item (live demo (d) runs 4 and 5)"}
  - {version: 0.1.2, date: 2026-12-01, note: "ADR-0020 (owner's choice): the literature question goes to the owner's vault first and to ARGUS only on a vault gap (fewer than two citable items) or a vault failure, one bundle for both routes; wording only"}
  - {version: 0.1.1, date: 2026-12-01, note: "C1 demo preflight, L-167: the report step says this brief has no ## Result (its listed headings replace it) and that every factual sentence ends with a [^id] anchor whose claim is kind fact, value null, one source evidence:<bundle sha256>:<item id>"}
  - {version: 0.1.0, date: 2026-11-30, note: "C1 demo (e), ADR-0019: one knowledge step (literature to ARGUS, a concept to the vault) and one cited report"}
---

# Research brief

## Purpose

Answer one literature question and explain one concept in a short brief whose every factual sentence cites a source that was checked. The literature question goes to the owner's vault first, with ARGUS for what the vault does not cover; the concept goes to the owner's vault. A question no citable source covers is reported as not covered, with its banner, and is never filled from memory.

## When to use, when not

Use it when the question is about published work or a definition: "what does the literature say about X", "what is Y". It is a T2 cookbook, because a knowledge step with an ARGUS grant is T2 (V012 allows one executor at T1).

Do not use it for the project's own data: a question that names the data is `empirical` by `data_guard` and ends `gap`. Do not use it under `local_only` (the vault and ARGUS grants fail V020). Under `redacted` ARGUS is refused before any request (M6-D29) and the literature question follows the fallback route.

## Procedure

### `research`

A knowledge step (docs/contracts/M6.md section 2.3) is the researcher's fixed procedure, not an agent loop. Each sub-question's kind picks its routes from the D9 table. `literature` goes to the owner's vault first (ADR-0020); ARGUS is asked only when the vault holds fewer than two citable items for the question, or the vault fails, and its items join the same bundle. When ARGUS then adds nothing citable (`argus_off`, `argus_down`, `argus_refused_policy`, quota), the vault's items stand; if the judge still finds a gap, the fallback is light web, then labelled model knowledge, each a recorded route with a named degradation. `definition` goes to the vault, then to labelled model knowledge, which is never cited. Each sub-question gives one bundle, `evidence_<id>`. The step's `wall_s` is the ARGUS follow window: the client cancels the ARGUS run at that limit. The question texts are the params, never cut: ARGUS takes at most 300 characters, so a literature question of 301 to 400 characters compiles but the ARGUS route is named `argus_failed` and falls back to the vault, and a text over 400 fails V022.

### `report`

This brief has no `## Result`: the headings listed here replace it. Write `brief` with `## Summary`, `## What the literature says` (from `evidence_literature`), `## The concept` (from `evidence_concept`), `## Where sources disagree` (only when a bundle holds an open conflict: one sentence whose claims cite every item of it) and `## Assumptions and limitations`. The last section holds the route each bundle took, from `routes_tried`, and every warning's banner text. Unjudged ARGUS items are said to be unjudged.

`# Inputs` shows a bundle's item ids and `quote_verified`, never what an item says: read an item with `evidence.lookup {ref: <the bundle's alias from # Inputs>, item: <item id>}` before citing it (only items whose `quote_verified` is true, at most four per bundle), and never cite an item you have not read. Where every lookup fails, cite nothing from that bundle. Every factual sentence carries a claim anchored by `[^<id>]` at the sentence's end, citing a citable item (`quote_verified` true) as `evidence:<sha256>:<item id>`, `<sha256>` the bundle input's sha256 from `# Inputs`; the claim is of kind `fact`, value null, with that one source: `ar` items are ARGUS verified note claims, `nx` items are vault chunks re-read through `/chunks/{id}`. Never cite an `mk` item. A bundle that holds only model knowledge, or has coverage `gap`, is reported as not covered, with its banner, and is never filled.

State sources' findings in words. No number from a source appears: no effect size, percentage, count or year. A number traces only to a cell (M6-D37), and `report.numbers_traced` cuts it. Name sources by their anchors; the platform renders the source list.

## Interpretation language

- "The literature the vault and ARGUS returned says X (cited). No citable source covers Y; this brief does not answer it."
- An ARGUS item that was not judged is "reported by ARGUS and not judged", never "established".
- A bundle with coverage `gap` is "not covered", never "no evidence of an effect".

## Pitfalls

Unjudged ARGUS findings read as settled; a model answer cited; a source's number copied into the brief; a gap filled from memory; a question that names the project's data sent here.

## References

docs/contracts/M6.md sections 2, 3 and 7; docs/EVALUATION.md trap 22.
