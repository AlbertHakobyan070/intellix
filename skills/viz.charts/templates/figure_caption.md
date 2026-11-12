---
template: figure_caption
version: 1.0.1
---
# {{title}}

![{{alt_text}}](figure.png)

Figure: {{agg_phrase}} of {{value_name}}{{unit_phrase}} by {{x_name}}. {{pattern_sentence}}

Alt text: {{alt_text}}

## Chart choice

Chart: {{chart}} (table rule `{{rule_id}}`). {{override_sentence}}

## What the figure shows

- Marks plotted: {{n_points}}; periods or categories with no data: {{gap_rows}}{{gap_list}}.
- Lowest value {{y_min}}, highest value {{y_max}}; the value axis runs from {{value_axis_min}} to {{value_axis_max}}.
- {{extra_observation}}

## Assumptions and limitations

Unit of analysis: {{unit_of_analysis}}. Every bullet is rendered from `result.json` and none is empty (write `none`). `{{deviation_sentence}}` is "Deviation: <token> (<n> usable values)." when `viz.chart_matches_choice` reports a deviation (`strip_below_30_nonmissing`), else "No deviation from the table's choice." `{{not_shown_sentence}}` is "Every category is shown." unless the last row is `Not shown (k categories)`, then it names k.

- Rows used {{n_source_rows}} of {{n_rows_profile}}; excluded {{n_excluded}}: {{exclusion_reasons}}.
- Each mark is the {{agg_phrase}} of {{min_n_per_mark}} to {{max_n_per_mark}} rows (smallest group n = {{min_n_per_mark}}); the chart does not show spread within a mark. {{not_shown_sentence}}
- Periods with no data: {{gap_list}}; partial periods: {{partial_periods}}; {{range_sentence}}.
- {{bins_rule_sentence}} {{deviation_sentence}}
- Descriptive only: no test was run and the chart shows no cause.
