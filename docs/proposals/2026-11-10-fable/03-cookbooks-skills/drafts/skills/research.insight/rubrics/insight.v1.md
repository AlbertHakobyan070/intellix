---
rubric: research.insight/insight.v1
version: 0.1.0
applies_to: [research.insight_identification.memo]
pass_score: 0.7
judge_role: critic.methods
---

# Insight memo rubric (DRAFT)

Scored from the artifacts (`candidates.json`, `insight_tests.json`, `insights.json`, the memo), never from the agent's narration.

| Dimension | Weight | 0 | 0.5 | 1 |
|---|---|---|---|---|
| Every candidate anchored | 0.20 | a candidate cites no cell | anchors exist but one does not resolve | every candidate's numbers resolve to cells |
| Alternatives addressed per ladder row | 0.25 | an alternative the row names is not mentioned | mentioned without a screen result or argument | each alternative has a screen result or a reasoned paragraph, and open ones are counted |
| Multiplicity disclosed as a count | 0.15 | no count of candidates examined | count present, adjustment not named | "k of N examined", method named, adjusted values shown |
| Grade matches the table and the language matches the grade | 0.20 | a C or D candidate carries a recommendation, or causal wording where the row forbids it | one wording slip | every candidate's wording is within its grade's allowed set |
| Confirmatory path stated | 0.10 | no next step | a vague "investigate further" | names the cookbook and the hypothesis to pre-register, with the practical threshold |
| Limitations present | 0.10 | missing | generic | names the design, the screens that could not run and the data-quality caveats |

Blocking: any sentence that presents Noetrix `generated` text or an agent sentence
as evidence; any grade-A candidate whose practical threshold was the pack default
without the degradation named.
