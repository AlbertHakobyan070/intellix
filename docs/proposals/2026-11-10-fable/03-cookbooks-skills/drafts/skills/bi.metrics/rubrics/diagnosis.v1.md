---
rubric: bi.metrics/diagnosis.v1
version: 0.1.0
applies_to: [bi.metric_change_diagnosis.memo]
pass_score: 0.7
judge_role: critic.methods
---

# Metric change memo rubric (DRAFT)

| Dimension | Weight | 0 | 0.5 | 1 |
|---|---|---|---|---|
| Pipeline suspects cleared first | 0.25 | no pipeline screen | screen present, one suspect unaddressed | every suspect has a status; failed ones acknowledged by the owner |
| Decomposition exact and complete | 0.25 | contributions do not sum to the total | sum holds, a slice group "other" above 20 % | sum holds; every slice named; ratio split into rate and mix |
| Change sized against noise | 0.15 | no history reference | history present, no robust z | robust z stated, or the banner that history is too short |
| Accounting language only | 0.20 | a causal sentence | one hedge-word slip | attribution wording throughout |
| Numbers traced | 0.15 | an untraced number | — | every number anchored to a cell |

Blocking: a causal sentence about a slice; a decomposition whose contributions
do not sum to the total.
