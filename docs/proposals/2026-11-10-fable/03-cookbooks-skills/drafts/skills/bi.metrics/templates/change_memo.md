# Metric change — {{ metric }} ({{ base_period }} → {{ current_period }})

## Result

{{ metric }} moved from {{ base_value }} to {{ current_value }} ({{ total_change }}, {{ total_change_pct }})[^total].
{% if robust_z is not none %}This is {{ robust_z }} robust-z units from the usual period-over-period change ({{ noise_verdict }})[^noise].{% else %}History is too short to say whether this is unusual (banner: `noise_reference_unavailable`).{% endif %}

### Pipeline screen

| Suspect | Status | Note |
|---|---|---|
{% for s in pipeline %}| {{ s.name }} | {{ s.status }} | {{ s.note }} |
{% endfor %}

### Where the change is

{% if metric_kind == "ratio" %}Rate term: {{ rate_effect_total }} ({{ rate_share }} of the change); mix term: {{ mix_effect_total }} ({{ mix_share }})[^decomp].{% endif %}

| Slice | Base | Current | Contribution | Share of change | Share of base | Surprise |
|---|---|---|---|---|---|---|
{% for s in slices %}| {{ s.name }} | {{ s.base }} | {{ s.current }} | {{ s.contribution }} | {{ s.share_of_change }} | {{ s.base_share }} | {{ s.surprise }} |
{% endfor %}

Contributions sum to the total change (gap {{ decomposition_gap }})[^decomp].
Simpson screen on {{ top_slice }}: {{ simpson_status }}.

## Assumptions and limitations

- Periods: {{ comparability_note }}.
- This is an accounting of where the change sits, not a cause. A slice that accounts
  for most of the change may itself be moved by something outside the data.
- Slices not shown: {{ other_share }} of the change in {{ n_other }} smaller slices.

[^total]: {{ total_citation }}
[^decomp]: {{ decomp_citation }}
{% if robust_z is not none %}[^noise]: {{ noise_citation }}{% endif %}
