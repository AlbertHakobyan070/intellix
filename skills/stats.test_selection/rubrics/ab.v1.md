---
rubric: stats/ab.v1
version: 1.0.0
applies_to: [stats.ab_test, stats.hypothesis_test]
pass_score: 0.7
judge_role: review.critique
blocking_dimensions: [1, 2]
---

# Critic rubric — A/B test analysis (v1)

Score each dimension 0, 0.5 or 1 and weight as shown. The judge reads the
profile step's checks (stat.srm, dq.unique_key, stat.stop_rule_respected), `result`, checks.json and the pre-registration
block, and the memo; it never recomputes numbers, it checks that the numbers in the memo are the
numbers in the artifacts. Any **blocking** condition fails the review regardless of
the score.

| # | Dimension | Weight | 1 | 0.5 | 0 |
|---|---|---|---|---|---|
| 1 | **Pre-registration adherence** | 0.20 | primary metric, hypotheses, α, sidedness, multiplicity and stop rule match the locked block; exploratory results labelled and separated | one exploratory result stated next to confirmatory ones without a label | the primary metric, α or the hypothesis changed after the lock without a `plan.deviation` acknowledged by the owner |
| 2 | **Assignment integrity** | 0.15 | SRM check run and passed (or failed and the memo stops at the diagnosis); exposure counts and dates stated | SRM run, borderline, discussed | SRM not run, or failed and the analysis proceeded |
| 3 | **Method matches the profile** | 0.15 | the test, CI and effect size equal the `MethodChoice` from `test_selector.csv` (or a recorded owner choice on a tie) | a defensible deviation, recorded with a reason | Student's t, a test switched after a Levene/Shapiro pre-test, or a method not in the table's options |
| 4 | **Estimate with uncertainty** | 0.15 | effect size with a 95 % CI on the decision scale (percentage points, ratio), plus the MDE the design had | CI present but the practical scale is missing | p-value only, or a CI without the point estimate |
| 5 | **Multiplicity and guardrails** | 0.10 | every pre-registered family corrected as declared; guardrail metrics reported with intervals | corrected but a guardrail missing | several metrics tested, none corrected, the best one headlined |
| 6 | **Stop rule and peeking** | 0.10 | the stop rule was followed (fixed horizon reached; sequential rules are not supported in v2); interim looks listed | one undocumented interim look | result taken at the first significant look under a fixed-horizon design |
| 7 | **Interpretation** | 0.10 | the recommendation follows from the interval and the MDE; "no evidence" is not read as "no effect"; limitations named (novelty effects, segment heterogeneity, carry-over) | minor over-claiming | causal or business claims beyond the design |
| 8 | **Traceability** | 0.05 | every number traces to an artifact cell (`report.numbers_traced` pass) | one untraced descriptive number | untraced headline numbers |

**Blocking conditions** (fail regardless of score): dimension 1 or 2 scored 0; a
confirmatory claim on a metric outside the pre-registration; a p-value reported
without its effect size; any number the grounding pass could not locate in an
artifact.

**Output contract** (`JudgeReply`): `{dimensions: [{id: "d<#>", score: 0|0.5|1, evidence, note}], unseen: ["d<#>"],
blocking: [...], requests: [...]}`. `id` is the row number prefixed with `d`; `evidence` quotes what the judge read; `unseen` lists
rows the judge could not see; `blocking` quotes each blocking condition observed; `requests` are short change requests.
