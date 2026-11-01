# {{experiment_name}} — result

_Confirmatory analysis under pre-registration `{{prereg_digest}}`; computed in run `{{run_id}}`._

## Decision

{{decision_sentence}}  <!-- one sentence: ship / do not ship / extend, and why -->

## Primary metric — {{primary_metric}}

| Arm | Exposed | Converted | Rate |
|---|---|---|---|
{{#arms}}| {{name}} | {{n}} | {{x}} | {{rate}} |
{{/arms}}

- Effect: **{{effect_name}} = {{effect_estimate}}** ({{ci_level}} % CI {{ci_low}} to {{ci_high}}), method `{{ci_method}}` — from artifact `{{analysis_ref}}`.
- Test: `{{test}}`, statistic {{statistic}}, p = {{p_value}} ({{alternative}}).
- Minimum detectable effect at the planned sample: {{mde}}.
- Interpretation: {{interpretation_sentence}}

## Assignment integrity

- SRM: χ²({{srm_dof}}) = {{srm_chi2}}, p = {{srm_p}} → **{{srm_status}}** (artifact `{{srm_ref}}`).
- Exposure window: {{start_date}} to {{end_date}}; stop rule `{{stop_rule}}`; interim looks: {{interim_looks}}.

## Guardrails ({{multiplicity}} across {{n_tests}} tests)

| Metric | Effect | CI | Adjusted p | Note |
|---|---|---|---|---|
{{#guardrails}}| {{metric}} | {{effect}} | {{ci}} | {{p_adj}} | {{note}} |
{{/guardrails}}

## Exploratory (not confirmatory)

{{exploratory_block}}  <!-- segment cuts, secondary metrics; labelled, uncorrected, no decisions rest on them -->

## Limitations

{{limitations}}

## Method choice

`{{rule_or_rationale}}` — alternatives: {{alternatives}}. Why not: {{why_not}}. Source: {{source}}.
