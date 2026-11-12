# {{question}}

## Result

{{effect_name}} = **{{estimate}}** ({{ci_level_percent}} % CI {{ci_low}} to {{ci_high}}), method `{{method_used}}` (rule `{{rule_id}}`).
{{interpretation_sentence}}  <!-- ci_level_percent is 100 * ci_level (result.json holds 0.95, the report prints 95); the estimate first, then the test; never "no difference": "no evidence of a difference at this sample" -->

Test: {{test_name}}, p = {{p}} ({{alternative}}).
<!-- p appears only as `p = x` or `p < b`. On a tie or a constant sample write: "No test was run: {{reason}}." and no p. -->

Smallest effect the sample could detect: {{mde_value}} {{mde_scale}} at alpha {{alpha}} and {{power_target}} power, n {{n_by_arm}}. This is the minimum detectable effect, not the power the observed result implies.

## Diagnostics

{{#diagnostics}}- {{name}}: {{value}}
{{/diagnostics}}
<!-- the diagnostics listed in out.report, printed, never used to switch the test; a diagnostic's p is written as <diagnostic>_p in result.json -->

## Assumptions and limitations

Unit of analysis: {{unit_of_analysis}}
<!-- one row is one <unit>. With no unit_column: "rows are assumed independent; clustering by an unseen unit would make the interval too narrow (Kish 1965)." -->

{{#limitations}}- {{.}}
{{/limitations}}
<!-- a sign_test under cont2_paired_small_skew: the estimand is the median difference. Under ord2_paired: the test compares P(B > A) with P(B < A), zero differences dropped; report matched_pairs_dominance. -->
