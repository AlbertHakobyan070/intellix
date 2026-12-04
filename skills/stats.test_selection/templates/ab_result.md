# {{experiment_name}} — result

_Confirmatory analysis under pre-registration `{{prereg_digest}}`; computed in run `{{run_id}}`._

## Decision

{{decision_sentence}}  <!-- one sentence: ship / do not ship / extend, and why; names the direction with the arm names -->

## Pre-registration

Primary metric `{{primary_metric}}`; hypothesis {{hypothesis_claim}}; alpha {{alpha}} ({{sided}}); multiplicity {{multiplicity}}; stop rule `{{stop_rule}}`. Any deviation from the locked block: {{deviations}}.

## Result

| Arm | Units | Events | Rate |
|---|---|---|---|
{{#arms}}| {{name}} | {{n}} | {{x}} | {{rate}} |
{{/arms}}

- Effect, {{treatment_arm}} minus {{control_arm}}: **{{effect_name}} = {{effect_estimate}}** ({{ci_level}} % CI {{ci_low}} to {{ci_high}}), method `{{ci_method}}` — from artifact `{{result_ref}}`.
- One-sided test ({{sided}}): p is one-sided; the interval above is the two-sided {{ci_level}} % interval, so it can cover the null while p < alpha.  <!-- printed only when sided is not two -->
- Test: `{{test}}`, p = {{p_value}} ({{alternative}}); Holm-adjusted {{p_adjusted}} across the family (never `p = ` before it: `p_adjusted` is not a p key); the decision rests on the adjusted p.
- Minimum detectable effect at the achieved sample: {{mde}}.
- Interpretation: {{interpretation_sentence}}

## Assignment integrity

- SRM: p = {{srm_p}} → **{{srm_status}}** (profile step check `stat.srm`).
- Rows with a missing metric, per arm: {{missing_metric_by_arm}} (next to the assigned counts {{assigned_by_arm}}; a one-arm loss can pass SRM at alpha 0.001).
- Unit key: {{unit_key_status}}. Exposure window: {{start_date}} to {{end_date}}; stop rule `{{stop_rule}}`; stop-rule check: {{stop_rule_status}}.

## Guardrails ({{multiplicity}} across {{n_tests}} tests)

| Metric | Effect | CI | p | Adjusted p | Note |
|---|---|---|---|---|---|
{{#guardrails}}| {{metric}} | {{effect}} | {{ci}} | {{p}} | {{p_adj}} | {{note}} |
{{/guardrails}}

## Diagnostics

{{diagnostics}}  <!-- the table's out.report items (variance ratio, skewness, expected counts); context only, they never change the test -->

## Exploratory (not confirmatory)

{{exploratory_block}}  <!-- segment cuts, secondary metrics; labelled, uncorrected, no decisions rest on them -->

## Assumptions and limitations

{{limitations}}

## Method choice

`{{rule_or_rationale}}` — alternatives: {{alternatives}}. Why not: {{why_not}}. Source: {{source}}.
