---
id: compare_groups
title: "Do these groups really differ?"
cookbook: stats.hypothesis_test
tier: T1
fit: great
good_for: [two or more groups on one outcome, before and after on the same units, a Likert or rating item, small samples, counts of events per unit]
not_for: [a randomised experiment with a stop rule and guardrails (use the A/B test recipe), survival or time-to-event outcomes, several outcomes at once, repeated measurements of one unit inside an unpaired design (clustered data), "try tests until one is significant"]
attach: ["one CSV: either one row per observation (a group column and an outcome column, plus a unit id for before-and-after data) or one column per group"]
template: >-
  Compare the groups in {files}: is the difference between groups significant? The outcome is {outcome_column}
  ({outcome_type}), the groups are in {arm_column}. The same {unit_column} is measured in every group: {paired}.
  The file is laid out as {layout}. Significance level {alpha}.
slots:
  files:          {type: attachment, required: true}
  outcome_type:   {type: enum, values: [continuous, ordinal, binary, count], required: true, example: "ordinal for a 1 to 5 rating"}
  paired:         {type: bool, required: true, example: "true for before and after, false for separate groups"}
  layout:         {type: enum, values: [long, wide], required: true, example: "long: one row per observation; wide: one column per group"}
  outcome_column: {type: text, example: "score", description: "long layout only"}
  arm_column:     {type: text, example: "group", description: "long layout only"}
  unit_column:    {type: text, example: "user_id", description: "long layout; required when paired"}
  value_columns:  {type: text, example: "before, after", description: "wide layout only: one column per group, second minus first"}
  alpha:          {type: text, default: "0.05"}
you_get: [report.md with the effect and its confidence interval first, the test the decision table chose and why not the others, the diagnostics, the assumptions and the unit of analysis, the smallest effect the sample could detect, result.json]
typical: {eta: "2-5 min", cost_usd: "0.05-0.20", gates: ["plan approval (shows the chosen test)"]}
example_request: "Compare the groups in scores.csv: is the difference between groups significant? The outcome is score (ordinal), the groups are in group. The same user is not measured in every group (paired: false). The file is laid out as long: arm column group, outcome column score. Significance level 0.05."
visual: {studio_clip: null, dag: auto, samples: []}
---

## When to use it

You have one outcome and a few groups, or one group measured twice, and you want to know how big the difference is and how sure you can be. It answers with an estimate and an interval first, then the test.

## How to phrase it (good and bad examples)

- Good: "Compare the groups in trial.csv: is the difference between groups significant? The outcome is satisfaction (ordinal), the groups are in site, paired: false, long layout, outcome column satisfaction, arm column site."
- Good (before and after): "Paired comparison in visits.csv, wide layout, columns before and after, continuous outcome, unit column patient."
- Bad: "Run a t-test on this." The crew chooses the test from the data and your design facts; it tells you why when your request names another one, and you can still override at the plan gate. Say what the outcome is and how the file is laid out instead.
- Bad: "Try tests until one is significant." One test is chosen before the outcome is looked at; trying several inflates false positives.

## What the crew will ask you

Three design facts the data cannot show: whether the same unit is measured in every group (paired), whether the file is long or wide, and what the outcome is (continuous, ordinal such as a rating, binary, or a count). For a long file: which column holds the group and which the outcome, and the unit id when paired.

## What you get, and how to read it

`report.md` opens with the effect and its interval, for example "B scored 4.3 points higher than A (mean difference, 95 % CI 3.8 to 4.9)", then the test and its p; for a mean comparison the standardized effect (for example Hedges' g) follows as a companion. A confidence interval that includes zero means "no evidence of a difference at this sample", not "no difference"; the report states the smallest effect the sample could detect so a null result can be read against it. It never reports observed power.

## Pitfalls

Repeated rows for one unit analysed as independent rows (name the unit column, and the crew refuses to treat them as independent); a rating treated as a measurement (it is ordinal: the table uses a rank-based test that does not assume equal spreads); small skewed samples (the table switches by the group size and skewness before the outcome is seen); three or more groups with small skewed samples (a reviewed exception: the report shows each group's spread).
