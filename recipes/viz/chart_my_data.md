---
id: chart_my_data
title: "Plot this for me: one clear chart from a table"
cookbook: viz.chart
tier: T1
fit: great
good_for: [sales by month, comparing categories, the spread of one column, two columns against each other, shares of a total]
not_for: [dashboards, interactive or animated charts, maps, whether a difference is statistically real (ask for a hypothesis test), charts of several files at once]
attach: ["one CSV with the columns to plot (a date or category column and, usually, a number column)"]
template: >-
  Plot {y_column} by {x_column} from {dataset}. The question is a {question_kind}. The unit is {value_unit}.
slots:
  dataset:         {type: attachment, required: true}
  question_kind:   {type: enum, values: [trend, comparison, distribution, relationship, composition], required: true, example: trend}
  x_column:        {type: text, required: true, example: order_date}
  y_column:        {type: text, example: amount}
  agg:             {type: enum, values: [sum, mean, median, count], default: sum}
  time_grain:      {type: enum, values: [day, week, month, quarter, year], example: month}
  requested_chart: {type: enum, values: [none, bar, line, pie], default: none}
  category_count:  {type: number, example: 15}
  value_unit:      {type: text, example: USD}
  empty_period:    {type: enum, values: [gap, zero], default: gap}
you_get: [a PNG figure that reads on a phone and for colour-blind readers, the aggregated data behind it as a CSV, a short report with alt text and the chart choice with the reason]
typical: {eta: "1-3 min", cost_usd: "0.05-0.25", gates: ["params card, only for what is missing"]}
example_request: "Plot sales by month from sales.csv. The question is a trend: group by month, sum of the amount column, in USD."
visual: {studio_clip: null, dag: auto, samples: []}
---
## When to use it

You have one table and one question that a picture answers: how something changes over time, how categories compare, how a
column is spread, how two columns move together, or what share each part has of a total. One request gives one figure.

## How to phrase it (good and bad examples)

- Good: "Plot sales by month from sales.csv: x is order_date, value is amount, sum, in USD." It names the file, the columns, how
  to combine rows and the unit, so the crew asks nothing.
- Good: for a total or a count, say "a month with no orders is zero"; otherwise an empty month is drawn as missing data.
- Good: "Compare revenue across regions in revenue.csv as a bar chart." A comparison becomes a sorted horizontal bar.
- Bad: "Make it look nice." It gives no question and no columns; the crew will ask which kind of question it is.
- Bad: "Show that the promotion caused the jump." A chart shows a pattern, not a cause; ask for an analysis recipe instead.

## What the crew will ask you

Only what is missing: the question kind (trend, comparison, distribution, relationship or composition), the column on the
x axis, the value column, and for a trend the period (day, week, month, quarter or year), and, if you ask for a pie, how many categories the column has. If you name a chart type the crew
may change it, and it tells you why.

## What you get, and how to read it

A figure, `chart_data.csv` with the numbers behind it, and a short report. Bars always start at zero. Time runs left to right
in calendar order even when your months are written as names. A period with no data stays a visible gap in the line, and the
report counts the gaps; nothing is filled in unless you said an empty period is zero. A pie is kept only for parts of a whole
with 2 to 5 slices you state; otherwise it comes back as a sorted bar, with the reason. Every number in the report is one the run printed.

## Pitfalls

A date column that is text in several formats; two rows for one month that should be added (say `sum`, or `mean` for a rate);
asking for a pie of many categories; expecting a trend line or a forecast (this recipe draws what is in the file and nothing
else).
