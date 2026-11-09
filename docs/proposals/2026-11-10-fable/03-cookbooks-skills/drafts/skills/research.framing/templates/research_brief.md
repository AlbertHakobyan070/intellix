# Research brief — {{ project }}

## Result

**Decision:** {{ decision }} (reversible: {{ decision_reversible }}; owner's current belief: "{{ prior_belief }}", confidence {{ prior_uncertainty }}).

**Question as asked:** "{{ owner_question }}"

### Directions, by priority

| Priority | Direction | Hypothesis | Refuted if | First cookbook | Feasibility | Stop when |
|---|---|---|---|---|---|---|
{% for d in directions %}| {{ d.priority }} | {{ d.title }} | {{ d.hypothesis }}[^{{ d.id }}] | {{ d.refuted_if }} | `{{ d.first_cookbook }}` | {{ d.verdict }}{% if d.blocker %} ({{ d.blocker }}){% endif %} | {{ d.inquiry_stop_criterion }} |
{% endfor %}

Generation stopped because: {{ generation_stop_rule }}.

### Question tree

{{ question_tree_rendered }}

### Prior work

{% for p in prior_work %}- **{{ p.leaf }}** — {{ p.summary }} [{{ p.provenance }}]{% if p.label %} ({{ p.label }}){% endif %}[^{{ p.id }}]
{% endfor %}

## Assumptions and limitations

- Priorities are ordinal (P1 now … P4 drop) from the pack's table; no monetary value of information was computed{% if evpi %} except: {{ evpi }}{% endif %}.
- Leaves answered from knowledge, not data: {{ knowledge_leaves }}.
- Out of scope: {{ out_of_scope }}.

{% for d in directions %}[^{{ d.id }}]: {{ d.citation }}
{% endfor %}{% for p in prior_work %}[^{{ p.id }}]: {{ p.citation }}
{% endfor %}
