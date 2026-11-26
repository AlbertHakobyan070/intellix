---
name: viz.charts
version: 1.0.8
description: Choose a chart type from the question kind through a decision table, then draw an accessible, annotated figure with matplotlib and write the aggregated data behind it, so every plotted number traces to a cell.
provides:
  tables: [tables/chart_choice.csv]
  checks: [checks/checks.yaml]
  rubrics: [rubrics/chart.v1.md]
  templates: [templates/figure_caption.md, templates/data_note.md]
loads_for: [viz.chart, bi.kpi_tree_dashboard, report.analysis_or_slides, viz.statistical_graphics]
desk: analyst.visualisation
---

# viz.charts

A chart is a claim. Its type decides what the reader can compare accurately, its axes decide whether the claim is honest,
and its colours and text decide who can read it. This pack makes the type a table lookup and the rest a short list of rules
that each have a check or a rubric line.

## 1. The decision and the inputs

`tables/chart_choice.csv` reads only `params.question_kind` (trend, comparison, distribution, relationship, composition),
`params.requested_chart`, `params.category_count`, `params.agg` and `profile.n_rows`. It reads nothing else of the profile. `data_profile.v1` has no time field, and its
columns do carry `n_non_null` and `n_unique` (`ColumnProfile`), but the plan's binding grammar cannot index a column by name, so
the question kind, the time grain and the category count are cookbook params. The output is `out.chart` (`line`, `bar`, `hbar`, `pie`, `histogram`, `strip`,
`scatter`, `hexbin`, or `tie`), `out.order` (`chronological`, `value_desc`, `value_asc`, `bins_fd`, `none`),
`out.baseline` (`zero` or `data_range`, `none` for a pie) and `out.override_reason`. When `requested_chart` differs
from `out.chart`, the report says so in one sentence with the reason (`out.override_reason`); a request the table changed is never
silent (a pie asked for a time series, a bar or line asked for a distribution, a pie asked for two variables, a vertical bar asked
for a comparison). A composition by mean or median is not a share of a whole: the table draws the means as a sorted horizontal bar (override reason
`composition_by_mean_drawn_as_comparison`) and the report says that the bars are means, not parts. `tie` (the `default` row, an
unknown question kind) cannot arise from a validated plan; it stops the run at `method.select`. `viz.chart_matches_choice` fails a
figure that is not the chosen chart, and `viz.order_matches_choice` one whose marks are not in the chosen order.

## 2. Procedure for the executor (one kernel, one pass)

1. **See only aggregates.** Read the data from `DSA_INPUTS["<name>"]` into a frame and see it only through `dsa_kernel.show`
   in the analyst rules' two shapes: aggregates as a table whose every row has an integer column `n`, with no `n=` argument (a
   group under the small-cell limit shows as `<` and the limit); to show `chart_data` (step 2), pass
   `chart_data.rename(columns={"n_rows": "n"})`. Never print raw rows beyond the project's `data_policy`. Under
   `redacted`, a column known only as `col_<hash>` is read with `dsa_kernel.col(df, name)`.
2. **Aggregate to `chart_data.csv`.** One row per plotted mark, with the columns `key` (the period key or the category), `label`
   (human), `value` and `n_rows` (source rows in the mark). Aggregation is the param `agg` (sum, mean, median, count). A trend is
   grouped to `time_grain`; a comparison or composition to the category (with `agg` count and no `y_column`, the rows are
   counted); a distribution to histogram bins (the extra columns `bin_left` and `bin_right`, contiguous, the last bin closed on the
   right as `numpy.histogram` does; `value` and `n_rows` are the bin count) or, for `strip`, the sorted values (`n_rows` 1 each); a
   relationship to the pairs (`scatter`: one row per complete pair, `key` = x, `value` = y, `n_rows` 1) or, for `hexbin`, one row per bin
   (`key` = the bin id, `value` = `n_rows` = the count). `result.json` `x_values` and `values` are the `key` and `value`
   columns of this file, row for row and in order (`viz.result_matches_chart_data`). Rules at the edges:
   - **Rows used.** Exclude only rows with a missing x (or y, unless `agg` is count); write `n_source_rows`, `n_excluded` and
     `exclusion_reasons` to `result.json`. Never drop an outlier or a negative amount: `viz.chart_data_matches_source` recomputes every aggregate of a trend,
     comparison or composition from the dataset, and `viz.pairs_match_source` recounts every complete pair of a relationship (an "outlier" pair is never dropped),
     and `viz.histogram_matches_source` recounts a distribution from the bin edges (the
     bins must cover every finite value, their number and edges are those of `fd_bins` over [min, max]; a strip needs `sum(n_rows) + n_excluded` equal to the dataset rows); either fails a dropped
     row. Ask the owner instead.
   - **Composition** has no negative part (`viz.composition_nonnegative`); stop and say so otherwise. With `agg` mean or median the
     bars are means, not shares: the report says so.
   - **Many categories.** A bar or hbar (never a pie) has at most 30 marks (`viz.marks_readable`): keep the top 29 by value and add one last row
     labelled `Other (k categories)` that holds the sum (or count) of the k others (Few 2012). Means and medians cannot be pooled:
     keep the top 29 and add one last row `Not shown (k categories)` with an empty value and `n_rows` equal to the rows of the k
     others; the limitations bullets say how many categories are not shown. A pie is never pooled, cut or swapped for a bar: `chart_data.csv` has one row per
     category. A pie with more than 5 slices (counted from `chart_data.csv`, whatever `category_count` the owner declared) is still written in full, one
     limitations bullet states the declared and the counted categories, and `viz.marks_readable` fails it so that the owner decides.
   - **Empty period.** With `empty_period: gap` (default) a period without rows is an empty row; with `zero` (the owner sets it, for
     a count or a sum such as revenue in a month with no orders) it is a true 0; `zero` is refused with `agg` mean or median, whose value
     over no rows is undefined, not 0.
   - **Distribution bins.** Compute the bin count before building any edges: `numpy.histogram_bin_edges(bins="fd")` gives one
     bin when the IQR is 0 and tens of millions when a heavy tail meets a small IQR (the kernel runs out of memory). Write
     this function in the cell (the pack code `viz_checks.fd_bins` is the reference implementation, not importable in the kernel until M5-2k); it never gives more bins than values (`cap = min(cap, n)`) (Freedman & Diaconis 1981; Wand 1997 Am. Stat. 51(1):59-64):

     ```python
     def fd_bins(x, cap=100):
         x = x[np.isfinite(x)]; cap = min(cap, x.size); rng = x.max() - x.min()
         if rng == 0: return 1, "constant"
         iqr = np.subtract(*np.percentile(x, [75, 25]))
         if iqr == 0: return int(np.ceil(np.log2(x.size) + 1)), "sturges_iqr0"         # Sturges fallback
         bins = int(np.ceil(rng / (2 * iqr * x.size ** (-1 / 3))))
         return (cap, "fd_capped") if bins > cap else (bins, "fd")
     ```

     Write `bins_rule` (`fd`, `sturges_iqr0`, `fd_capped`, or `constant` for one value) and `n_bins` to `result.json`; the report
     names the rule; the edges are `numpy.histogram_bin_edges(x, bins=n_bins)` over [min, max] (equal width, the last bin closed on the right), with `value` = `n_rows` = the count of each bin, so two bins over a bimodal
     variable, or unequal inner edges, fail `viz.histogram_matches_source`, which also requires `value` = `n_rows` (the drawn height is the recounted count). For a hexbin, `viz.pairs_match_source` checks the total count and `value` = `n_rows`; per-cell counts are not recounted. When every value is above 0 and max / p99 is above 10, also recommend a log x axis (`log_x_recommended`).
     The 30-row cut between `strip` and `histogram` uses the count of finite numeric x (a missing, `inf` or non-numeric value is not
     counted), recounted from the dataset by `viz.chart_matches_choice` (also written as `n_x_nonmissing`), not `profile.n_rows`,
     which is what the table reads. When the two disagree the strip is drawn, the check reports the deviation
     `strip_below_30_nonmissing`, and one limitations bullet names it (`viz.limitations_present`); the report does not present the
     table's `why_not` as the chart drawn.
   - **Ordinal month names.** Month names with no year are mapped to 1 to 12 only when each name occurs once. A name that repeats
     (several years in one column) is not summed: stop and ask the owner for the year.
3. **Order** per `out.order`. A time axis is sorted by the parsed date, never by the label text. Labels that carry only a month
   name (Apr, Aug, Dec) are mapped to the month number 1 to 12 and sorted by it; the file's `key` holds that number
   and `result.json` gets `grain: "ordinal"` (accepted only when `time_grain` is month; the owner's `period_start` to `period_end`
   must then lie within one calendar year, and the months of that range, not only those between the first and last name, are
   the expected range). Bars follow `out.order` (a time order for a trend, bin order for `bins_fd`, value order otherwise),
   and an `Other (k categories)` or `Not shown (k categories)` row is always last. Only when `out.order` is `value_desc` or
   `value_asc` (never for `bins_fd` or a time order), sort `chart_data` with
   `cd = cd.sort_values(["value", "key"], ascending=[order == "value_asc", True]).reset_index(drop=True)` and then move the
   `Other` or `Not shown` row last. `chart_data.csv` is in reading order (row 0 is the top bar); draw an hbar with
   `ax.barh(cd.label, cd.value); ax.invert_yaxis()`. Compute `order_violations` from `chart_data` as `viz_checks.check_order_matches_choice`
   does (the adjacent pairs of ranked marks out of the chosen order; an `Other` or `Not shown` row and an empty value are skipped), never by assuming it is 0.
4. **Keep gaps.** Build the full range of periods (`pandas.period_range`) from `period_start` to `period_end` when the owner gave
   them, else from the first to the last period of the data, and write one row for each, with an empty value where the data has none. Never fill, interpolate, forward-fill or zero a missing period;
   matplotlib breaks a line at a NaN, so the gap stays visible (matplotlib documentation). Say in `report.md` how many
   periods have no data and which. Gap detection cannot see outside the range: without `period_start` and `period_end` the report
   says "covers <first> to <last>; periods outside are not shown" and never "no month missing". Also write `partial_periods`: the
   first or last period that the data's minimum and maximum timestamp do not fully cover (data through mid-month); the report
   marks it, because a partial sum plots as a drop. `viz.partial_periods_marked` recomputes it from the dataset and fails a
   list that differs or a report that does not name it.
   Compute it in the cell with pandas and numpy; `viz_checks.partial_periods(data, x, grain)` is the reference implementation that the M5 check applies to the collected `chart_data` (the kernel cannot import pack code until M5-2k). Rule: parse every stamp of a dated column with these two lines (the rule of `viz_checks._OFFSET`: an offset only follows a time of day, so the `-07` of `2025-07` and the `-14` of `2025-07-14` are not offsets):

   ```python
   OFFSET = r"(?:[Zz]|(?<=:\d\d)[+-]\d{2}|[+-]\d{2}:?\d{2})$"
   local = pd.to_datetime(xs.astype(str).str.strip().str.replace(OFFSET, "", regex=True), format="ISO8601")
   ```

   Use `local` for every period key (`chart_data`, gaps, `partial_periods`) of dated stamps, whatever the grain (`week`, `quarter` and `month` group dates;
   a week is Monday to Sunday as `pandas.Period` says). A period's `key` text is `viz_checks._label`'s: a week is its Monday's date (`p.start_time.strftime("%Y-%m-%d")`, never `str(p)`), a day `%Y-%m-%d`, a month `%Y-%m`, a quarter `%YQ%q`, a year `%Y`. Month names with no year are not dates: they keep step 3's ordinal mapping and their `key` is the month number.
   Then take the dates, and call the series finer than its grain when some period holds more than one distinct date (otherwise there is no partial period); `step` = the 95th percentile (`numpy.percentile(gaps, 95)`) of the gaps in days between the sorted distinct dates; the first period is partial when the days from its first day to the first date are at least `step`, the last when the days from the last date to its last day are at least `step`.
   A period is partial when the days it has uncovered at its start or end are at least the 95th percentile of the gaps between
   the data's distinct dates (the previous observation would have fallen inside it); sparse events, business days, payroll dates
   or monthly stamps at a coarser grain are not partial. This is a house heuristic, not a published rule: for Poisson arrivals the
   time from the last event to a complete period's end is exponential (memorylessness; Ross, Introduction to Probability Models,
   ch. 5), so a median threshold would flag half of all complete periods and the 95th percentile flags about 5% per end.
   For a hexbin, compute the counts with numpy (`numpy.histogram2d` or the hexagon binning you draw) so that the counts are whole, non-negative and sum to the complete pairs; the check does not recount per cell, so the limitations say so.
   Limitations: very sparse data (mean gap about a week or more), or a series too short to show its calendar (a single week of
   business days), cannot be resolved; a real cut may go unflagged, or a complete edge period may be flagged. A timestamp offset
   (after a time of day: `Z`, `±hh:mm`, `±hhmm`, or `±hh` after `hh:mm`, including a DST change from -05:00 to -04:00) is dropped by the `OFFSET` line above and the local wall-clock date is used, never shifted
   to UTC, by `partial_periods` and by `viz.chart_data_matches_source`; use the same local dates in `chart_data.csv`.
5. **Draw** from `chart_data.csv` only, with the rules of section 3, in a figure of 1200 by 700 pixels at 150 dpi,
   `matplotlib.use("Agg")`, and save `figure.png`.
6. **Write `result.json`** (every number it holds is a number of the figure): `chart_used`, `grain` (the `time_grain` of a trend,
   or `"ordinal"` for month names; `null` only when the question is not a trend: a trend that writes `null` fails its checks),
   `x_values` (the period keys, in plotted order), `values` (the plotted values, `null` for a gap), `observed_values` (the
   aggregates of the periods that have data, before any display rounding), `n_points`, `order_violations` (an integer: the adjacent marks out of
   the intended order, by date for a trend, by value for sorted bars), `gap_rows` (an integer: the number of rows of `chart_data.csv` with an empty value; 0 under `empty_period: zero`), `value_axis_min` and `value_axis_max` (the
   limits the value axis actually has: the y axis, or the x axis for an `hbar`), `y_min`, `y_max`, `y_first`, `y_last` (the first
   and last plotted values), `n_source_rows`, `n_excluded`, `exclusion_reasons`, `n_x_nonmissing`, `min_n_per_mark`,
   `max_n_per_mark`, `partial_periods`, and for a distribution `bins_rule`, `n_bins`, `bin_count_total` (an integer: the sum of `n_rows` over the bins, equal to `n_x_nonmissing`),
   `log_x_recommended`. Every count in `result.json` is a JSON integer, never a list.
7. **Write `report.md`** from `templates/figure_caption.md` and `templates/data_note.md`. The "Assumptions and limitations"
   bullets are rendered from `result.json`, never written free-hand and never empty (write `none` for an empty list);
   `viz.limitations_present` needs at least four filled bullets, one of them `Descriptive only`; the section starts at the exact line `## Assumptions and limitations` and has a `Unit of analysis:` line before the next `## ` heading (the publisher's rule, M4b Revision 31 F9); for `agg` mean or median, one of them
   states the smallest group (`n = <min_n_per_mark>`), because a group of one ranks at the extremes (Weissgerber et al. 2015). For a `hexbin`, one bullet says `Hexbin: per-cell counts
   are not recounted; only the total of complete pairs and value = n_rows are checked`. A `null` value is written `no data`, never `None`. Copy every number from a cell's
   printed output; a number that no cell printed is removed by the T1 number floor and the card says so (M4b section 6.3). Print the
   values the report will quote in the same cell, formatted as the report will show them.
8. Until the acceptance checks run in the step (M5-2), none of them can tell you; follow the recipes above exactly. If a check names a failure (`viz.chart_matches_choice`, `viz.result_matches_chart_data`, `viz.order_matches_choice`,
   `viz.bar_baseline_zero`, `viz.x_chronological`, `viz.gaps_shown`, `viz.chart_data_matches_source`,
   `viz.histogram_matches_source`, `viz.composition_nonnegative`, `viz.marks_readable`, `viz.alt_text_present`,
   `viz.limitations_present`, `viz.partial_periods_marked`, `viz.pairs_match_source`), fix the figure and
   `chart_data.csv`; do not edit `result.json` to match.

## 3. Rules the figure obeys (and their sources)

| Rule | What it means in code | Source |
|---|---|---|
| **Colour-blind-safe palette** | use the Okabe-Ito colours: `#0072B2` (blue), `#E69F00` (orange), `#009E73` (green), `#D55E00` (vermillion), `#CC79A7` (purple), `#56B4E9` (sky blue), `#F0E442` (yellow), `#000000`; one series is `#0072B2` | Okabe & Ito 2008 Color Universal Design |
| **Colour is never the only code** | add direct labels, different line styles or markers when there is more than one series | W3C WCAG 2.1 SC 1.4.1 Use of Colour |
| **Contrast** | marks and text at least 3:1 against the background (dark text on white, no pale yellow lines on white) | WCAG 2.1 SC 1.4.11 Non-text Contrast |
| **Labelled axes with units** | both axes named; the unit from `value_unit` in the label (`Sales (USD)`); no unlabelled axis | Cleveland 1985 The Elements of Graphing Data |
| **Alt text** | `report.md` has a line `Alt text:` of at least one sentence that states the chart type, the axes and the main pattern | WCAG 2.1 SC 1.1.1 Non-text Content |
| **Bars start at zero** | the value axis includes 0: `ax.set_ylim(bottom=0)` for bar and histogram, `ax.set_xlim(left=0)` for hbar (`top=0` / `right=0` for an all-negative series); a line may fit the data range | Cleveland 1985; Huff 1954 How to Lie with Statistics |
| **Chronological order** | time on x, earliest left; calendar order, not label order | Tufte 1983 The Visual Display of Quantitative Information |
| **Gaps are shown** | an empty row and a break in the line, not a straight line across the missing period | matplotlib documentation (NaN) |
| **No chartjunk, no 3D** | no 3D, no gradient, light grid, no legend when direct labels do the job | Tufte 1983; Few 2012 Show Me the Numbers |
| **A title that states what, not why** | "Monthly sales, 2025", not "Sales boomed because of the promotion" | the chart shows no cause |
| **Few pie slices** | the table picks a pie only for 2 to 5 declared categories, no negative part; the executor never pools a pie or swaps it for a bar; more slices fail `viz.marks_readable` and the owner decides | Cleveland & McGill 1984; Few 2007 |
| **Bar labels carry n for means** | a bar or point of a mean or median shows its group size (`n_rows`) in the label or the limitations; a descriptive mean with hidden n is the practice criticised | Weissgerber et al. 2015 PLoS Biol 13(4):e1002128 |
| **Few bars** | at most 30 marks: the top 29 and an `Other (k categories)` bucket | Few 2012 Show Me the Numbers |
| **Individual points for small samples** | fewer than 30 values: `strip`, not a histogram | Weissgerber et al. 2015 PLoS Biol 13(4):e1002128 |

The axis limits in `result.json` are what the executor reports; no check reads them from the saved figure. Print
`ax.get_xlim()` and `ax.get_ylim()` after `savefig` in the same cell and copy `value_axis_min` and `value_axis_max` from that output.

Fonts at 12 pt or larger on the saved figure so it stays legible on a phone in a Telegram card.

## 4. Interpretation language

Describe what is on the figure: the direction, the extremes, the number of marks, the gaps; add "the chart shows an
association in the data, not a cause" when the question was a relationship. Do not say "significant" about a chart. A gap
is "no data for July", not "sales were zero". The chart is descriptive: no test was run and it shows no cause. Say "no month is
missing" only when the owner gave `period_start` and `period_end`; otherwise say which range the figure covers.

## 5. Pitfalls

Alphabetical months; a gap closed by a line or filled with zero or the mean; a truncated bar axis; a dual axis that
manufactures a correlation; a pie of many slices; a rainbow colormap; a legend that colour alone decodes; rounding the
displayed value on the axis but plotting the rounded value; plotting from the raw frame instead of `chart_data.csv`, so
a number on the figure has no row behind it.

## 6. References

Cleveland & McGill 1984 JASA 79(387):531-554 · Cleveland 1985 The Elements of Graphing Data · Tufte 1983 The Visual
Display of Quantitative Information · Huff 1954 How to Lie with Statistics · Few 2007 Save the Pies for Dessert · Few 2012
Show Me the Numbers 2nd ed. · Okabe & Ito 2008 Color Universal Design (jfly.uni-koeln.de/color) · Wilke 2019 Fundamentals of
Data Visualization · Weissgerber et al. 2015 PLoS Biol 13(4):e1002128 · Freedman & Diaconis 1981 Z. Wahrscheinlichkeitstheorie
verw. Gebiete 57:453-476 · Carr et al. 1987 JASA 82(398):424-436 · W3C WCAG 2.1 SC 1.1.1, 1.4.1, 1.4.11 · matplotlib documentation.
