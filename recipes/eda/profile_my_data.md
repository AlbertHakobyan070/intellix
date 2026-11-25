---
id: profile_my_data
title: "What is in this table, and what needs a closer look?"
cookbook: eda.profile
tier: T1
fit: great
good_for: [a new table before any analysis, missing values and duplicate rows, constant columns, columns that may hold personal data, the time range and gaps of dated rows, a first look before a model]
not_for: [whether a difference is real (use the group comparison or A/B test recipes), fitting a model, charts (use the chart recipe), cleaning or fixing the data, several files joined together]
attach: ["one CSV: the table to describe, one row per record"]
template: >-
  Profile the data in {dataset}: describe the dataset, missing values, duplicate rows, constant columns and a PII check.
slots:
  dataset:      {type: attachment, required: true}
  target:       {type: text, example: churned}
  time_column:  {type: text, example: signup_date}
  group_column: {type: text, example: customer_id}
you_get: [a short profile report whose every number traces to a computed value, the data profile (columns, kinds, missing counts, time and entity structure), a summary result.json, PII flags as entity types only, a leakage screen when you name a column to predict]
typical: {eta: "1-3 min", cost_usd: "0.05-0.25", gates: ["plan approval"]}
example_request: "Profile the data in customers.csv: describe the dataset, missing values, duplicate rows, constant columns and a PII check."
visual: {studio_clip: null, dag: auto, samples: []}
---
## When to use it

You have a table you have not looked at closely yet and want to know what is in it before anyone analyses or models it: the
columns and their kinds, how much is missing, which rows repeat, which columns never change, whether the rows are dated or
repeat for the same customer or device, and which columns may hold personal data. It describes the table; it runs no test and
fits no model.

## How to phrase it (good and bad examples)

- Good: "Profile the data in customers.csv: describe the dataset, missing values, duplicate rows, constant columns and a PII
  check." It names the file and what you want described.
- Good (with a later model in mind): "Profile the data in customers.csv; a later model would predict churned." Naming the
  column to predict adds its pooled shares and a screen for columns that give it away.
- Good (when you know them): name the column that orders the rows in time and the column that says who each row is about,
  for example "signup_date orders the rows, customer_id is the customer".
- Bad: "Is churn higher for premium users?" That asks whether a difference is real; use the group comparison recipe.
- Bad: "Clean this file." The profile tells you what to fix; it changes nothing.

## What the crew will ask you

Usually nothing. The time column and the entity column are detected when you do not name them, and the plan card marks a
detected column as detected so you can correct it at the plan gate.

## What you get, and how to read it

A short report: rows and columns, missing counts per column, exact duplicate rows (over all columns and with an id column left
out), constant columns, the time range and its gaps when the rows are dated, how entities repeat, and the PII flags as entity
types (never the values). Every count carries the rows behind it, and every number is one the run computed. When you named a
column to predict, a column that gives it away stops the run at a gate with the column's name and the statistic that flagged
it, never a cell value.

## Pitfalls

Reading "no leak flagged" as "no leakage": the screen has documented blind spots (a numeric leak inside a bin, id and free-text
columns are not assessed). The PII scan covers a sample of rows per column, so a flag-free column is not proven clean. Counts
describe this file only, not the population it came from.
