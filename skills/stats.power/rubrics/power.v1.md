---
rubric: stats/power.v1
version: 1.0.0
applies_to: [stats.hypothesis_test, stats.ab_test]
pass_score: 0.7
judge_role: review.critique
blocking_dimensions: [2]
---

# Critic rubric: power statements (v1)

Score each dimension 0, 0.5 or 1. The judge reads `result.json` and `report.md`; it never recomputes.

| # | Dimension | Weight | 1 | 0.5 | 0 |
|---|---|---|---|---|---|
| 1 | **MDE stated** | 0.4 | the MDE at the achieved n, alpha and target power appears beside the interval, with its scale | the MDE appears without its scale or alpha | no statement of what the sample could detect |
| 2 | **No post-hoc power** | 0.4 | no observed, achieved or post-hoc power anywhere | the phrase appears but is disclaimed | a power value is computed from the estimate or the p-value |
| 3 | **Approximation named** | 0.2 | a rank, count or k-sample test says its MDE is an approximation or not computed | approximation implied | an approximate MDE is presented as exact |

**Blocking conditions**: dimension 2 scoring 0.
