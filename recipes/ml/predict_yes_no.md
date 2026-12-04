---
id: predict_yes_no
title: "Can we predict this yes/no outcome, and how well on new rows?"
cookbook: ml.tabular_classification
tier: T2
fit: with_care
good_for: [predicting a yes/no or a few-class outcome from a table (churn, default, fraud, response), an honest score on rows the model never saw, a probability per row with a stated cut-off, a model card for the result]
not_for: [a numeric outcome (use a regression recipe), what happens next period in a time series, a rare class below 2 % of rows needing cost-sensitive thresholds, deep learning or images and text alone, a fast answer in a minute (this builds, tunes and scores a model)]
attach: ["one CSV: one row per unit, the outcome column, and the columns you would know before the outcome happens"]
template: >-
  Build a classifier on the data in {dataset} and tell me how well it will work on new rows. The target is {target}. Observation
  time is in {time_column}, and rows of the same entity share {group_column}. Choose the cut-off by {threshold_rule}.
slots:
  dataset:        {type: attachment, required: true}
  target:         {type: text, required: true, example: churned}
  time_column:    {type: text, example: signup_date}
  group_column:   {type: text, example: customer_id}
  threshold_rule: {type: enum, values: [f1_max, youden, cost], default: f1_max, example: f1_max}
you_get: [a model card with the score on untouched held-out rows and its interval next to simple baselines, a calibrated probability and the cut-off with what it trades, which columns the model relies on, the slices where it is weakest, the model file, result.json]
typical: {eta: "20-60 min", cost_usd: "1.50-3.00", gates: ["plan approval (shows the validation scheme and the locked split)", "a column that looks like a leak, if one is found"]}
example_request: "Build a classifier on the data in customers.csv and tell me how well it will work on new rows. The target is churned. Observation time is in signup_date, and rows of the same entity share customer_id. Choose the cut-off by f1_max."
visual: {studio_clip: null, dag: auto, samples: []}
---

## When to use it

You have a table with a yes/no outcome and want a model plus an honest estimate of how it will do on new rows. The test rows are chosen and locked before any model is fitted and scored exactly once, so the score is not tuned to.

## How to phrase it (good and bad examples)

- Good: "Build a classifier on the data in customers.csv and tell me how well it will work. The target is churned." Add the date column or the entity column when you have them: they change how the rows are split.
- Good: "...choose the cut-off by cost, a missed churner costs 5 times a false alarm." Name the cost ratio when the two mistakes differ.
- Bad: "Get the accuracy as high as possible." Accuracy misleads on a rare class; the crew reports a precision-recall score and says what the cut-off trades.
- Bad: "Use all the columns, including the cancellation reason." A column recorded after the outcome is a leak; the crew stops and asks.

## What the crew will ask you

Which column is the outcome. When a column looks like it is recorded after the outcome, or a feature predicts it almost perfectly, the run pauses and asks whether it will exist at prediction time. Identifier columns (one distinct value per row) are dropped from the features and listed on the card.

## What you get, and how to read it

The card opens with the score on the held-out rows and its interval, set beside a dummy model, logistic regression and untuned boosting: a gain inside the interval is not a gain. It then gives the calibrated probability, the cut-off chosen on validation data by the rule you picked, and the slices. Read its limitations section: the steps before scoring see the whole table, and the held-out rows are kept out by recorded keys that are checked by fingerprint, not by a platform wall.

## Pitfalls

A near-perfect score (the run gates it as a leak symptom until you confirm); rows of one customer on both sides of the split (name the entity column); a time-ordered table split at random (name the date column); reading the cut-off as the model's fixed property when it depends on the rule and the cost ratio.
