---
rubric: viz/chart.v1
version: 1.0.2
applies_to: [viz.chart]
pass_score: 0.7
judge_role: review.critique
---

# Critic rubric — one chart and its data (v1)

| # | Dimension | Weight | 1 | 0.5 | 0 |
|---|---|---|---|---|---|
| 1 | **Chart follows the table** | 0.15 | `chart_used` equals the `MethodChoice`'s `out.chart`, and a requested chart that was changed says so with the table's reason | a deviation with a written reason | a different chart without a word, or a pie of more than five slices |
| 2 | **Honest axes** | 0.15 | bars and histograms start at zero; the time axis is chronological; both axes labelled with units; the printed `ax.get_xlim()` / `ax.get_ylim()` match `value_axis_min` and `value_axis_max` (no check ties them to the saved figure); a hexbin states in the limitations that per-cell counts are not recounted (only the total is checked) | one weakness, stated | a truncated bar axis, alphabetical months, an unlabelled axis |
| 3 | **Gaps and data** | 0.20 | missing periods are empty rows and a visible break; `chart_data.csv` is the only source of the marks | the gap is shown but not mentioned in the text | a gap filled, interpolated or zeroed |
| 4 | **Accessibility** | 0.15 | colour-blind-safe palette, colour never the only code, alt text of a sentence naming type, axes and pattern | alt text present but generic | red and green as the only code, no alt text |
| 5 | **Traceable text** | 0.15 | every number in the caption and the note is a cell output | one number rounded differently from the cell | a number no cell printed |
| 6 | **Claims** | 0.10 | the text states what the figure shows and no cause | a mild causal word | a causal claim or "significant" about a chart |
| 7 | **Limitations** | 0.10 | all five limitation bullets are filled from `result.json`: rows used and excluded with reasons, rows per mark, gaps, partial periods and range, the bins rule, "descriptive only" | one bullet is thin but true | a bullet is empty or contradicts `result.json` |

**Blocking conditions**: `chart_used` differs from the `MethodChoice`'s `out.chart`; a bar-like chart whose value axis excludes
zero; a trend whose x order is not chronological; a missing period absent from `chart_data.csv`; a pie of six or more slices; an
unlabelled axis; red and green as the only code; no alt text; any limitations bullet empty.
