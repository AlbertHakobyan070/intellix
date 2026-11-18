---
rubric: math/derivation.v1
version: 1.0.0
applies_to: [math.derive_verify]
pass_score: 0.7
judge_role: review.critique
blocking_dimensions: [1]
---

# Critic rubric: derivation and verification (v1)

The judge reads `result.json`, `checks.json` and `report.md`. It does not redo the algebra; it checks that the report says
what `result.json` says and that nothing was passed that the two tiers did not pass. Score each dimension 0, 0.5 or 1.

| # | Dimension | Weight | 1 | 0.5 | 0 |
|---|---|---|---|---|---|
| 1 | **Verdicts match the artifact** | 0.30 | every verdict in the report equals `result.json`; counts agree | a verdict is softened or reordered but not changed | a refuted, inconclusive or unverifiable claim is presented as verified |
| 2 | **Verification judged, not authored** | 0.20 | the derivation is labelled the analyst's; every claim was parsed and run through both tiers | one claim judged by a tier only without saying so | a result asserted without running the tiers |
| 3 | **Domain stated** | 0.15 | each claim states its domain (or says the default window was used); a domain failure is named as such | domain implied | a claim valid only on part of the real line is reported as valid everywhere |
| 4 | **Refutations explained** | 0.15 | each refuted claim shows the counterexample point and, where possible, the corrected statement, itself judged | counterexample shown, no correction | refuted without a point |
| 5 | **Honest about the undecided** | 0.10 | `inconclusive` and `unverifiable` say why and what would settle them (a narrower interval, an explicit multiplication) | reason given, no next step | treated as a pass or silently dropped |
| 6 | **Traceability** | 0.10 | every number in the report is a value in `result.json` or the request | one untraced descriptive number | untraced headline numbers |

**Blocking conditions** (fail regardless of score): dimension 1 scored 0; a claim reported `verified` whose symbolic or numeric
tier was not `proved` or `pass`; a refuted claim reported without its counterexample.
