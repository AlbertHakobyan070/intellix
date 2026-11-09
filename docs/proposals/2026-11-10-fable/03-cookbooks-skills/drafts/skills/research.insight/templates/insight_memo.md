# Insight memo — {{ project }} (exploratory)

## Result

This memo lists **candidate** insights harvested from {{ n_results }} result artifacts. None is a
confirmed finding: every candidate below was examined after the data were seen, so its evidence grade
says how it survived the standard alternative explanations, not that it is true.
{{ n_candidates }} candidates were examined; multiplicity was adjusted over all of them
({{ multiplicity_method }}, alpha {{ alpha }}).

### Exploratory candidates, ranked

| # | Candidate | Type | Grade | Survives chance (adj. p) | Practical | Open alternatives | Decision linked |
|---|---|---|---|---|---|---|---|
{% for c in candidates %}| {{ loop.index }} | {{ c.claim }}[^{{ c.id }}] | {{ c.type }} | {{ c.grade }} | {{ c.adjusted_p }} | {{ c.practical }} | {{ c.alternatives_open }} | {{ c.decision_linked }} |
{% endfor %}

{% for c in candidates %}
### {{ loop.index }}. {{ c.claim }} — {{ c.grade }}

- Rests on: {{ c.anchors | join(", ") }}
- Uncertainty: {{ c.uncertainty }} → {{ c.estimate }} [{{ c.ci_low }}, {{ c.ci_high }}][^{{ c.id }}]
- Screens: {% for s in c.screens %}{{ s.name }} = {{ s.status }}{% if not loop.last %}; {% endif %}{% endfor %}
- Alternatives addressed in prose: {{ c.prose_alternatives }}
- What would confirm it: `{{ c.confirmatory_path }}` with the hypothesis "{{ c.hypothesis }}" and practical threshold {{ c.practical_threshold }}.
{% endfor %}

## Assumptions and limitations

- Design: {{ design_kind }}. {{ causal_language_note }}
- Screens that could not run: {{ screens_not_run }}.
- Practical threshold source: {{ practical_threshold_source }}.
- Data-quality caveats: {{ dq_caveats }}.

{% for c in candidates %}[^{{ c.id }}]: {{ c.anchor_citation }}
{% endfor %}
