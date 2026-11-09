---
rubric: research.framing/framing.v1
version: 0.1.0
applies_to: [research.direction_development.brief]
pass_score: 0.7
judge_role: critic.methods
---

# Research brief rubric (DRAFT)

Scored from `question_tree.json`, `hypotheses.json`, `directions.json`, `brief_claims.json` and the brief.

| Dimension | Weight | 0 | 0.5 | 1 |
|---|---|---|---|---|
| Decomposition is complete and typed | 0.20 | a leaf has no kind, or the owner's question has an obvious untreated part | all typed, one gap | all typed; every part of the owner's question maps to a leaf or a recorded out-of-scope note |
| Hypotheses are falsifiable | 0.20 | a hypothesis nothing could refute | `refuted_if` present but not on an inventoried quantity | each names the observation and the quantity |
| Prior work consulted and labelled | 0.20 | a claim from `generated` text, or no prior-work pass | consulted, provenance partly missing | every claim has provenance; model knowledge labelled; gaps recorded |
| Feasibility and priority from the tables | 0.15 | a direction's verdict or priority disagrees with the tables | agrees, inputs not recorded | agrees, inputs recorded, blockers named |
| Stop rules recorded | 0.15 | none | generation rule only | generation rule and each inquiry's stop criterion |
| Brief is decision-first | 0.10 | the decision is not stated | stated, directions not tied to it | each direction says which decision it informs and how |

Blocking: a numeric value of information with no owner payoffs in the artifacts; a
causal direction marked feasible with `identification.confounders_measured == none`
and no randomisation.
