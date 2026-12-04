---
id: viz.chart
version: 1.0.12
title: Chart — a question goes to a chart type through a table; an accessible, annotated figure with the data behind it
area: viz
status: stable
tier_min: T1
desk: analyst.visualisation
explain:
  plain: "Draws one chart that answers your question: a trend, a comparison, a spread, a relationship or parts of a whole. A fixed table picks the kind of chart, and the numbers behind every point are saved with it."
  technical: "An outcome-blind profile for the row count, a chart_choice.csv lookup recorded as a MethodChoice with its why_not, then one executor aggregates, draws to the pack's accessibility rules and writes the plotted data, so every plotted number traces to a cell."
match:
  intents: [chart, plot, visualise, visualize, graph]
  keywords: [plot, chart, graph, visualise, visualize, bar chart, line chart, histogram, scatter, pie chart, over time, by month, by region, distribution of]
  data_kinds: [tabular]
  question_kinds: [empirical]
params:
  question_kind: {type: enum, values: [trend, comparison, distribution, relationship, composition], required: true, description: "what the chart must answer: change over time, compare categories, the spread of one variable, two variables together, or shares of a whole",
    label: "What the chart should show",
    explain: {plain: "The question the chart answers. The kind of chart follows from it, through a fixed table.",
      technical: "The question kind, the first condition of chart_choice.csv; the profile has no field that tells it, so the owner declares it."},
    value_labels: {trend: "Change over time", comparison: "Compare categories", distribution: "How one variable is spread", relationship: "How two variables move together", composition: "Parts of a whole"}}
  x_column: {type: column_ref, required: true, description: "the x variable: the time, category or numeric column the chart is organised by (the only variable for a distribution); a sorted comparison draws its categories down the vertical axis",
    label: "Main column (time, category or measure)",
    explain: {plain: "The column the chart is organised by: the time for a trend, the category for a comparison or for parts of a whole, the measure whose spread you want to see, or the first of two measures you want to see together.",
      technical: "The x variable: a time, category or numeric column, and for a distribution the only variable. A sorted comparison draws its categories down the vertical axis, so x is not always the horizontal axis. It is also the layout column passed to the profiler."}}
  y_column: {type: column_ref, required_if: "params.question_kind in {'trend', 'comparison', 'relationship'} or (params.question_kind == 'composition' and params.agg != 'count')", description: "the value to plot; empty for a distribution, and for a composition with agg count it is empty and the rows are counted",
    label: "Value column",
    explain: {plain: "The column whose values are plotted. Leave it empty to see how one variable is spread, or to count rows for parts of a whole.",
      technical: "The y variable: for a trend, a comparison and a composition it is combined per x value by agg; for a relationship every complete pair is plotted as it is. Required for a trend, a comparison and a relationship, and for a composition unless agg is count, when rows are counted."}}
  agg: {type: enum, values: [sum, mean, median, count], default: sum, description: "how rows are combined per x value; the caption states it; a composition by mean or median is drawn as a sorted comparison of the means and the report says it is not a share",
    label: "How to combine rows",
    explain: {plain: "For a trend, a comparison or parts of a whole: when several rows share one time or category, how their values become one: a total, an average, a middle value or a count. The caption says which.",
      technical: "The per-x aggregate of a trend, a comparison or a composition, stated in the caption; a distribution and a relationship do not use it. A composition by mean or median is drawn as a sorted comparison of the per-category values, and the report says it is not a share."},
    value_labels: {sum: "Total", mean: "Average", median: "Middle value (median)", count: "Number of rows"}}
  time_grain: {type: enum, values: [day, week, month, quarter, year], required_if: "params.question_kind == 'trend'", description: "the period of a trend: the profile has no time field, so the owner says it",
    label: "Time step",
    explain: {plain: "For a trend: whether the values are shown per day, week, month, quarter or year.",
      technical: "The period of a trend; the profile has no time field, so the owner states it."},
    value_labels: {day: "Day", week: "Week", month: "Month", quarter: "Quarter", year: "Year"}}
  requested_chart: {type: enum, values: [none, bar, line, pie], default: none, description: "a chart the owner asked for by name; the table may override it and the override is recorded",
    label: "Chart you asked for (optional)",
    explain: {plain: "If you asked for a particular kind of chart, it is noted here. The table may pick another when yours would mislead or read less clearly, and the change is recorded with its reason.",
      technical: "The owner's named chart, a condition of chart_choice.csv; an override is recorded as the MethodChoice's override_reason, for example a requested slice chart with six or more slices."},
    value_labels: {none: "No preference", bar: "Bars", line: "Lines", pie: "Pie"}}
  category_count: {type: int, min: 1, required_if: "params.requested_chart == 'pie' and (params.question_kind == 'comparison' or (params.question_kind == 'composition' and params.agg not in {'mean', 'median'}))", description: "how many categories the x column has; asked when a pie is requested for a comparison, or a composition by sum or count, because a pie needs 2 to 5",
    label: "Number of categories",
    explain: {plain: "How many categories the main column has, asked only when you ask for a circle cut into slices to compare categories or show parts of a whole. A circle cut into slices is kept only for parts of a whole with two to five slices. If you do not know, ask again without naming a chart; the categories are then drawn sorted by value.",
      technical: "Read by chart_choice.csv: a requested slice chart is kept for a composition of two to five slices; one, or six or more, gives a sorted comparison instead. Required when a slice chart is requested for a comparison, or a composition by sum or count, the only rows that read it; the profile has no cardinality field."}}
  value_unit: {type: string, default: null, description: "the unit of the value (USD, orders, kg) for the axis label",
    label: "Unit of the values (optional)",
    explain: {plain: "The unit of the plotted values, such as USD, orders or kg.",
      technical: "Used for the value axis label."}}
  period_start: {type: date, default: null, description: "first day of the range a trend must cover; with period_end it makes a missing leading or trailing period a gap row, not a shorter series",
    label: "Start of the period (optional)",
    explain: {plain: "For a trend: the first day the chart must cover. With an end day, a period at either end with no rows still shows, instead of the chart being cut short.",
      technical: "With period_end, the trend's full range: a leading or trailing period with no rows becomes an empty-period row, not a shorter series."}}
  period_end: {type: date, default: null, description: "last day of the range a trend must cover",
    label: "End of the period (optional)",
    explain: {plain: "For a trend: the last day the chart must cover.",
      technical: "The last day of the trend's range, used with period_start."}}
  empty_period: {type: enum, values: [gap, zero], default: gap, description: "what a period with no rows is: a gap (no data) or a true 0 (a count or a sum, e.g. revenue in a month with no orders; the owner sets zero); zero is refused with agg mean or median, the mean of no rows is undefined, not 0",
    label: "What a period with no rows means",
    explain: {plain: "Whether a period with no rows means no data was collected, or that truly nothing happened (for example no orders that month, so revenue was zero).",
      technical: "A period without rows is drawn as a break in the series (no data) or as a true zero for a count or a total; zero is refused with agg mean or median, because the mean of no rows is undefined, not zero."},
    value_labels: {gap: "No data (a break in the chart)", zero: "Zero (nothing happened)"}}
requires:
  - {name: dataset, kind: dataset.tabular, contract: tabular.v1}
produces:
  - {name: figure, kind: figure.png, deliverable: true}
  - {name: chart_data, kind: dataset.tabular, deliverable: true}
  - {name: report, kind: report.md, deliverable: true}
preregistration: null
skills: [viz.charts]
steps:
  - id: profile
    kind: tool
    tool: profiler.profile
    args: {dataset: $inputs.dataset, outcome_blind: true, outcome_column: $params.x_column}
    outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]
    budget: {wall_s: 90, sandbox_cpu_s: 90}
    eta_prior: {p50_s: 18, p90_s: 50}
  - id: select
    kind: tool
    tool: tables.evaluate
    depends_on: [profile]
    args:
      table: skills/viz.charts/tables/chart_choice.csv
      inputs:
        params: {question_kind: $params.question_kind, requested_chart: $params.requested_chart, category_count: $params.category_count, agg: $params.agg}
        profile: {n_rows: $profile.n_rows}
    outputs: [{name: chart_choice, kind: method_choice.json, schema: method_choice.v1}]
    budget: {wall_s: 5}
  - id: plot
    kind: agent_task
    agent: analyst
    desk: visualisation
    skills: [viz.charts]
    depends_on: [profile, select]
    inputs: [{name: dataset}, {name: profile, from: profile.profile}, {name: chart_choice, from: select.chart_choice}]
    outputs:
      - {name: figure, kind: figure.png}
      - {name: chart_data, kind: dataset.tabular}
      - {name: result, kind: result.json}
      - {name: report, kind: report.md}
    tools: [sandbox.exec, artifact.write]
    side_effect_max: L1
    acceptance:
      - {check: viz.chart_matches_choice, args: {chosen: $steps.select.chart_choice.selected.chart, x: $params.x_column}, on_fail: retry}
      - {check: viz.result_matches_chart_data, on_fail: retry}
      - {check: viz.order_matches_choice, args: {order: $steps.select.chart_choice.selected.order}, on_fail: retry}
      - {check: viz.bar_baseline_zero, on_fail: retry}
      - {check: viz.x_chronological, args: {grain: $params.time_grain}, on_fail: retry, when: "params.question_kind == 'trend'"}
      - {check: viz.gaps_shown, args: {grain: $params.time_grain, period_start: $params.period_start, period_end: $params.period_end, empty_period: $params.empty_period, agg: $params.agg}, on_fail: retry, when: "params.question_kind == 'trend'"}
      - {check: viz.partial_periods_marked, args: {x: $params.x_column, grain: $params.time_grain}, on_fail: retry, when: "params.question_kind == 'trend'"}
      - check: viz.chart_data_matches_source
        args: {x: $params.x_column, y: $params.y_column, agg: $params.agg, grain: $params.time_grain, empty_period: $params.empty_period}
        on_fail: retry
        when: "params.question_kind in {'trend', 'comparison', 'composition'}"
      - {check: viz.histogram_matches_source, args: {x: $params.x_column}, on_fail: retry, when: "params.question_kind == 'distribution'"}
      - {check: viz.pairs_match_source, args: {x: $params.x_column, y: $params.y_column}, on_fail: retry, when: "params.question_kind == 'relationship'"}
      - {check: viz.composition_nonnegative, args: {question_kind: $params.question_kind}, on_fail: retry, when: "params.question_kind == 'composition'"}
      - {check: viz.marks_readable, on_fail: retry, when: "params.question_kind in {'comparison', 'composition'}"}
      - {check: viz.alt_text_present, on_fail: retry}
      - {check: viz.limitations_present, args: {chosen: $steps.select.chart_choice.selected.chart, x: $params.x_column, question_kind: $params.question_kind, agg: $params.agg}, on_fail: retry}
      - {check: critic, rubric: skills/viz.charts/rubrics/chart.v1.md, min_score: 0.7, blocking: true}
    budget: {usd: 0.20, tokens: 60000, wall_s: 150, tool_calls: 12, sandbox_cpu_s: 120}
    retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
    on_exhausted: ask_owner
    eta_prior: {p50_s: 70, p90_s: 150}
budgets:
  T1: {usd: 0.40, wall_s: 300}
eta_priors:
  profile: {p50_s: 18, p90_s: 50}
  select: {p50_s: 1, p90_s: 2}
  plot: {p50_s: 70, p90_s: 150}
knowledge:
  noetrix_queries: []
  argus: never
goldens: [goldens/trend_dst_offsets.yaml, goldens/sales_by_month_known.yaml, goldens/month_labels_alphabetical.yaml, goldens/missing_month_gap.yaml, goldens/pie_15_categories.yaml, goldens/bars_wide_range.yaml, goldens/trend_pie_request.yaml, goldens/distribution_zero_inflated.yaml, goldens/comparison_high_cardinality.yaml, goldens/trailing_month_missing.yaml, goldens/trailing_month_missing_names.yaml, goldens/missing_month_zero_sum.yaml, goldens/composition_count_rows.yaml, goldens/composition_by_mean.yaml, goldens/pie_four_slices.yaml, goldens/pie_declared_3_has_8.yaml, goldens/distribution_strip_small.yaml, goldens/distribution_mostly_missing_x.yaml, goldens/relationship_scatter.yaml, goldens/relationship_hexbin_large.yaml, goldens/comparison_mean_35_not_shown.yaml, goldens/comparison_integer_keys_missing.yaml, goldens/comparison_missing_x_excluded.yaml, goldens/month_names_repeat_across_years.yaml, goldens/trend_week_grain.yaml, goldens/trend_quarter_grain.yaml, goldens/trend_partial_last_month.yaml, goldens/relationship_outliers_dropped.yaml, goldens/comparison_mean_small_groups.yaml, goldens/distribution_two_bins_trap.yaml]
changelog:
  - {version: 1.0.12, date: 2026-11-26, note: "M4b Revision 31 F9: viz.charts 1.0.8's viz.limitations_present wants the publisher's exact `## Assumptions and limitations` line and a `Unit of analysis:` line in its section, so a report the publisher would flag limitations_missing is retried; category_count is required_if a pie is requested for a comparison, or a composition by sum or count (T1 asks it as an int instead of degrading method_inputs_missing), and its default null is gone"}
  - {version: 1.0.7, date: 2026-11-11, note: "B9 live: the profile step's budget is {wall_s: 90, sandbox_cpu_s: 90} (was 40/30). The cell timeout is sandbox_cpu_s // the kernel's CPUs, so 30 gave a 15 s cell, while the profiler cell loads presidio and en_core_web_lg in every new kernel session (about 10 CPU-s; warm cells measured 9-15 s) and a cold container exceeded 15 s. wall_s covers kernel start, the agent's masking-engine load and the execute read timeout. Profile eta priors set to the measured times"}
  - {version: 1.0.8, date: 2026-11-11, note: "B9 live, second run (L-97): the plot procedure's show sentence points at the analyst rules' two shapes (an aggregate table carries an integer n per row and takes no n=; the old generic call always raised for a table); viz.charts 1.0.5 says the same"}
  - {version: 1.0.9, date: 2026-11-12, note: "B9 live, fourth run (L-100): viz.charts 1.0.6 gives the offset rule as the reference line to copy (an offset only follows a time of day, so 2025-07 keeps its month), types the result keys and names bin_count_total, never pools or swaps a pie, and gives the value-order sort as code; the desk says acceptance checks run from M5-2"}
  - {version: 1.0.10, date: 2026-11-24, note: "plain and technical explanations, plain labels and value labels for the cookbook and every param (ADR-0018 3.1, M5a Revision 21); display only: no prompt, compiler stage or decision table reads them, so the plan is unchanged"}
  - {version: 1.0.11, date: 2026-11-25, note: "L-155 follow-up: x_column's description no longer puts x on the x axis: a sorted comparison draws its categories down the vertical axis, as its technical text says"}
  - {version: 1.0.6, date: 2026-11-10, note: "M4b Revision 16: the plot step grants sandbox.exec (the registered tool; sandbox.exec.py was refused not_granted); skill-pack code is not importable in the kernel until M5-2k, so the charter, SKILL and cookbook state the partial-period, histogram-edge and hexbin rules in words for numpy and pandas and name viz_checks as the reference the M5 check applies to chart_data; a trailing hour-only offset (+03) and a lower-case z are dropped; golden trend_dst_offsets runs Feb 15 to Apr 15"}
  - {version: 1.0.5, date: 2026-11-10, note: "round 2: viz.partial_periods_marked and viz.chart_data_matches_source read local wall-clock dates (an offset, Z or mixed, is dropped), golden trend_dst_offsets; a hexbin without the per-cell limitation bullet fails viz.limitations_present; the smallest-group match ignores thousands separators and no longer matches the prefix of a longer number"}
  - {version: 1.0.4, date: 2026-11-10, note: "review round 4: hexbin counts must be whole, non-negative and readable and the pass message says per-cell counts are not recounted; the hexbin limitations bullet is in the SKILL procedure; partial_periods limitations widened (a one-week series) and mixed UTC offsets declared a limitation; analyst.visualisation charter with the chart rules"}
  - {version: 1.0.3, date: 2026-11-10, note: "review round 3: partial first or last period recomputed and marked (viz.partial_periods_marked); scatter pairs recounted from the dataset, hexbin: total count and value = n_rows checked, per-cell counts are not recounted (viz.pairs_match_source); histogram inner edges equal numpy.histogram_bin_edges and drawn heights equal recounted counts (value = n_rows, histogram and hexbin total); a partial period is measured against the 95th percentile of the data's own gaps (house heuristic, viz_checks.partial_periods, the executor calls it); a non-numeric histogram cell is an error, not a raise; histogram bin count and edges follow fd_bins; the 30-value cut counts finite values and a departure from the recorded choice must be named in the limitations; a mean or median chart states its smallest group; axis limits are declared executor-reported"}
  - {version: 1.0.2, date: 2026-11-10, note: "review round 2: result.json tied to chart_data.csv; histogram recounted from the dataset with bin edges; pie slice count and bar order checked; zero fill valid for sum; ordinal months use the owner range; composition by mean drawn as a comparison; y_column optional for a composition by count; limitations checked; n_x_nonmissing recomputed from the dataset; Not shown row for mean or median"}
  - {version: 1.0.1, date: 2026-11-10, note: "review fixes: table override rows and an agg column; checks bind the real result keys, recompute chart_data from the dataset, never skip a trend check; period_start, period_end, empty_period; limitations rendered from result.json; critic rubric run"}
  - {version: 1.0.0, date: 2026-11-10, note: "first version: chart_choice table, one executor, figure + chart_data + report"}
---

# Chart

## Purpose

Turn "plot this" into the chart that answers the question, drawn so that a colour-blind reader, a screen reader and a
sceptic can all use it. The choice of chart is a table lookup (`skills/viz.charts/tables/chart_choice.csv`), recorded as a
`MethodChoice` with its `why_not`; the work is aggregating honestly, drawing to the pack's rules and writing the data behind
the figure, so every plotted number traces to a cell.

## When to use, when not

Use it for one figure from one table: a trend, a comparison of categories, a distribution, a relationship or a composition.
Do not use it for a dashboard, an interactive chart, a map, or statistical graphics such as intervals, forest plots and
calibration curves (`viz.statistical_graphics`, later); do not use it to decide whether a difference is real
(`stats.hypothesis_test`).

## Procedure

### `profile`

`profiler.profile` on the dataset, outcome-blind, no arms. The profiler needs a layout column (`outcome_column` or
`value_columns`, M4b section 7), so `x_column` is passed; the profile's outcome type is not read here. Its use is the row count
(`n_rows`), which the table reads, and the column list. The profile has no time or cardinality field, so the question kind and the time
grain are params, never inferred from the data.

### `select`

`skills/viz.charts/tables/chart_choice.csv`, first match. A composition by mean or median is not a share: it is drawn as the sorted horizontal bar of the means (rule `composition_needs_total`, override reason `composition_by_mean_drawn_as_comparison`) and the report says so. A pie
is kept only for a composition of 2 to 5 slices; one, or six or more, for a comparison or composition becomes a
sorted horizontal bar (the count is asked when a pie is requested for either, but not for a composition by mean or median, which the first rule draws as a comparison); a pie for any other question kind is overridden by that kind's own chart. Then the question kind: trend
to a line (bars only on request, from zero), comparison and composition to a sorted horizontal bar, distribution to a
histogram (individual points under 30 rows), relationship to a scatter (hexagonal bins from 2000 rows). Every override of a
requested chart records its reason in `out.override_reason`, and the report quotes it. A tie (`out.chart` is `tie`) cannot arise from a
validated plan (the question kind is an enum, so the `default` row is never reached); if one does, the run stops at
`method.select` (COOKBOOKS 4.4) and nothing is drawn.

### `plot`

One executor, one kernel. Follow `skills/viz.charts/SKILL.md` section 2 exactly: read only aggregates
through `dsa_kernel.show` in the analyst rules' two shapes, and under a `redacted` data policy read columns with `dsa_kernel.col(df, name)`;
aggregate by `agg` to `chart_data.csv`; draw with matplotlib in the Okabe-Ito palette from `chart_data.csv` only; save
`figure.png`; write `result.json` (the keys in the SKILL) and `report.md` from
`skills/viz.charts/templates/`. Every number in `report.md` is copied from cell output. When `requested_chart` differs from
`out.chart`, `report.md` says so in one sentence with `out.override_reason`. The limitations bullets are rendered from
`result.json`. The acceptance checks take the time grain, the chosen chart, the sort order and the aggregation from the plan, never from
`result.json`; `viz.result_matches_chart_data` ties `result.json` to `chart_data.csv` row for row; `chart_data.csv` is recomputed from
the dataset (`viz.chart_data_matches_source`; for a distribution `viz.histogram_matches_source`, from the bin edges and the
Freedman-Diaconis bin count; for a relationship `viz.pairs_match_source`: a scatter's every complete pair; a hexbin's total count and `value` = `n_rows`, per-cell counts are not recounted), a trend's partial first or last
period is recomputed from the timestamps (reference implementation `viz_checks.partial_periods`, the 95th percentile of the data's own gaps, applied by the M5 check to the collected `chart_data`; the executor implements the rule in its cell, as SKILL section 2 step 4 states it) (`viz.partial_periods_marked`), and the limitations section is checked in `report.md`
(`viz.limitations_present`), so the executor cannot switch a check off or report its own truth for the data. The axis limits
(`value_axis_min`, `value_axis_max`) are executor-reported: no check ties them to the saved figure, and the critic rubric
looks at the figure for them (`rubrics/chart.v1.md`, dimension 2).

The 30-value cut between `strip` and `histogram` is decided by the table on `profile.n_rows`, which counts rows with a missing x.
When fewer than 30 finite values remain, the strip is drawn, `viz.chart_matches_choice` passes with the deviation
`strip_below_30_nonmissing`, and `viz.limitations_present` requires a bullet that names it, so the quoted `why_not` is never
presented as the chart drawn. Binding the profile's own non-null count to the table needs an ADR (the profile contract is
frozen for M4b). A mean or median chart states its smallest group (`n = <min>`), because a small group ranks at the extremes.

## Interpretation language

"Sales rise from January to December: the monthly sum goes from 1,100 to 2,200 USD; the figure covers 2025-01 to 2025-12 and
periods outside are not shown. The value axis is fitted to the data and starts at {{value_axis_min}}. Alt text: line chart of monthly sales for
2025, climbing steadily from January to December." State what the figure shows, never why; a chart of a trend does not test one.
Write "no month is missing" only when the owner gave `period_start` and `period_end`.

## Pitfalls

Month names sorted as text (Apr, Aug, Dec first); a missing month closed by a connecting line, forward-filled or zeroed; a
missing first or last month that no gap row shows; a partial last period read as a fall; month names repeating across years
summed into one point; a hexbin whose per-cell counts are not recounted (only the total is checked: say so in the limitations); a time-zone-aware column (`Z` or an offset, also mixed offsets across a DST change): an offset is dropped and the local wall-clock date is used, never shifted to UTC, so a stamp written just after local midnight stays in its local period; a series of one business week, whose own complete week is flagged partial (a series too short to show its calendar); bars on an axis that starts above zero; a histogram on `fd` bins with an IQR of 0 or a heavy tail; rows
dropped as "outliers" (a scatter included); a histogram of two bins over a bimodal variable; a pie of means or of negative parts; thousands of bars; a pie of many slices; red and green as the only difference between series; a title that states a cause; numbers
in the text that the cell never printed (the T1 number floor removes them and the card says so).

## References

Cleveland & McGill 1984 JASA 79(387):531-554 · Cleveland 1985 The Elements of Graphing Data · Tufte 1983 The Visual Display
of Quantitative Information · Few 2012 Show Me the Numbers · Okabe & Ito 2008 Color Universal Design · W3C WCAG 2.1 SC 1.1.1,
1.4.1, 1.4.11 · Weissgerber et al. 2015 PLoS Biol 13(4):e1002128 · Freedman & Diaconis 1981 · Carr et al. 1987 JASA 82(398):424-436.
