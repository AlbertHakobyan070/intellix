# Derivation check

{{summary_line}}

## Verdicts

One block per claim, in this exact shape, the claim id and `verdict:` on one line (the golden `must_not` rules read it):

- `{{claim_id}}` ({{kind}}) verdict: {{verdict}}. {{claim_in_words}}
  - symbolic (sympy): {{symbolic_status}}; residual {{residual}}
  - numeric (mpmath, 50 digits): {{numeric_status}}, {{n_valid}} valid points, largest discrepancy {{max_discrepancy}}
  - {{reason}}; counterexample (refuted claims): {{counterexample}}

## Derivation

The analyst's own working, quoted and labelled as the analyst's, not as evidence. Each step names the rule it uses.

## Assumptions and limitations

- Unit of analysis: no dataset; each claim is judged on its stated domain
- Domain: {{domain}} ({{'stated' if domain_stated else 'not fully stated'}}); for each name in `domain_unstated`: {{name}} NOT stated: default window [-5, 5]; the verdict covers this window only
- Reproducibility: seed {{seed}}, {{n_points}} points per claim, sympy {{sympy_version}}, mpmath {{mpmath_version}}, 50 digits
- Numeric coverage per claim: {{n_valid}} valid, {{n_skipped}} skipped (singular or non-real)
- Re-judged on the host: {{'yes' if rejudged else 'NO: math.verdicts_consistent runs from M5-2; the verdicts are the kernel alone'}}
- What a verdict does not cover: an ODE solution with free constants is not proved general; a numeric match is not a proof; `inconclusive` is not 'probably true'
