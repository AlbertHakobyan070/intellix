---
rubric: stats.robustness/robustness.v1
version: 0.1.0
applies_to: [stats.robustness_check.appendix]
pass_score: 0.7
judge_role: critic.methods
---

# Robustness appendix rubric (DRAFT)

| Dimension | Weight | 0 | 0.5 | 1 |
|---|---|---|---|---|
| Specifications locked before running | 0.30 | no locked digest, or digests differ | digest present, lock timing not evidenced | locked digest equals the run digest; lock precedes the first run in the events |
| Whole curve reported | 0.20 | specifications missing without a reason | failures listed without reasons | every specification shown or its failure explained |
| Primary unchanged | 0.20 | the headline is another specification's estimate | primary shown but not first | primary is the headline; curve is the appendix |
| Inference matches the design | 0.15 | joint inference on an observational curve | descriptive summary where joint inference was allowed and useful | as the table says |
| Estimand changes disclosed | 0.15 | trimming or winsorising variants presented as the same quantity | mentioned in passing | each such variant labelled as a different estimand |

Blocking: a digest mismatch; a headline that is not the pre-registered primary.
