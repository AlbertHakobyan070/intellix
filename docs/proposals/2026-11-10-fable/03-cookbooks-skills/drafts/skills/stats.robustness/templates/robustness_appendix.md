## Robustness (pre-registered specification curve)

The primary, pre-registered estimate is **{{ primary_estimate }}** [{{ primary_ci_low }}, {{ primary_ci_high }}][^primary].
{{ n_specs }} specifications were locked before any ran (digest `{{ locked_digest }}`)[^lock]; {{ n_estimated }} produced an
estimate and {{ n_failed }} failed with a recorded reason.

Across the {{ n_estimated }} specifications, {{ same_sign_share }} share the primary's sign and {{ ci_excludes_zero_share }}
exclude zero; the median estimate is {{ median_estimate }} and the primary ranks {{ primary_rank }} of {{ n_estimated }}[^curve].
{% if inference == "joint_permutation_under_the_null" %}Under {{ n_permutations }} re-randomisations of the assignment, {{ perm_share }} of curves were at least as extreme[^perm].{% endif %}

![Specification curve]({{ curve_figure }})

| Spec | Estimator | Sample | Covariates | Outliers | SE | Estimate | Interval |
|---|---|---|---|---|---|---|---|
{% for s in specs %}| {{ s.id }}{% if s.is_primary %} (primary){% endif %} | {{ s.estimator }} | {{ s.sample }} | {{ s.covariates }} | {{ s.outliers }} | {{ s.se }} | {{ s.estimate }} | [{{ s.ci_low }}, {{ s.ci_high }}] |
{% endfor %}

Variants that change the estimand (trimming, winsorising): {{ estimand_changing_specs }}.
{% if failed %}Failed: {% for f in failed %}{{ f.id }} ({{ f.reason }}){% if not loop.last %}; {% endif %}{% endfor %}.{% endif %}

[^primary]: {{ primary_citation }}
[^lock]: {{ lock_citation }}
[^curve]: {{ curve_citation }}
{% if inference == "joint_permutation_under_the_null" %}[^perm]: {{ perm_citation }}{% endif %}
