---
id: ab_test_readout
title: "Is my A/B test result real?"
cookbook: stats.ab_test
tier: T2
fit: great
good_for: [a finished randomised test with two variants split equally (50/50), one primary metric per unit (converted or a value), checking the traffic split (SRM), an effect with its confidence interval]
not_for: [tests still running (peeking breaks a fixed-horizon test), more than two variants, "an unequal planned split such as 90/10 (not supported yet: the traffic check assumes equal groups and would stop the run)", several primary metrics at once (pick one), observational comparisons without random assignment, marketplaces or social products where units affect each other, planning a new test (ask for an A/B test design instead)]
attach: ["one CSV with one row per randomised unit: the unit id, the variant it was assigned, its metric (converted 0 or 1, or a value) and, if you have it, the day the unit entered the test"]
template: >-
  Analyse the A/B test in {events}. The randomised unit is {unit_column}, the variants are in {arm_column} with {control_arm}
  as the control, and the primary metric is {metric}. Significance level {alpha}.
slots:
  events:      {type: attachment, required: true}
  mode:        {type: enum, values: [analyze], default: analyze}
  unit_column: {type: text, required: true, example: user_id}
  arm_column:  {type: text, required: true, example: variant}
  control_arm: {type: text, required: true, example: control}
  metric:      {type: text, required: true, example: converted}
  alpha:       {type: number, default: 0.05}
  sided:       {type: enum, values: [two, one_greater, one_less], default: two}
  time_column:  {type: text, example: day}
  planned_days: {type: number, example: 14}
you_get: [a decision memo with the effect and its confidence interval first (95 % at the default significance level 0.05), the sample ratio (SRM) and stop-rule checks, the pre-registration locked before the outcomes are read, result.json]
typical: {eta: "10-20 min", cost_usd: "0.30-1.20", gates: ["plan approval (shows the pre-registration)", "report approval"]}
example_request: "Analyse the A/B test in experiment.csv. The randomised unit is user_id, the variants are in variant with control as the control, and the primary metric is converted. Significance level 0.05."
visual: {studio_clip: null, dag: auto, samples: []}
---
## When to use it

Your system randomly assigned units (users, sessions, devices) to a control and a treatment, the test has ended, and you want
to know whether the change made a difference on one primary metric, how big it is and how sure you can be. The analysis plan
is fixed and locked at the plan gate before the outcomes are read.

## How to phrase it (good and bad examples)

- Good: "Analyse the A/B test in experiment.csv. The randomised unit is user_id, the variants are in variant with control as the
  control, and the primary metric is converted." It names the file, the unit that was randomised, the variant column, the
  control and one metric.
- Good: add "one-sided, treatment greater" only if you decided that before the test started.
- Good: say how many days the test was planned to run and which column holds the day, so the crew can check it was not
  stopped early.
- Bad: "Which of my metrics improved?" Headlining the best of several metrics inflates false positives; pick one primary metric.
- Bad: "Is it significant yet?" on a running test. A fixed-horizon test read early is a peek; wait for the planned end.

## What the crew will ask you

Only what the request leaves out: the randomised unit column, the variant column, the name of the control, and the primary
metric column. At the plan gate you see the pre-registration (hypothesis, metric, test family, alpha, sidedness) and approve it
before anything reads the outcomes; changing it later is a recorded deviation you acknowledge.

## What you get, and how to read it

A decision memo that opens with the effect and its confidence interval (95 % at the default level), for example "treatment converted 1.2 points more
than control (95 % CI 0.4 to 2.0)", then the test the decision table chose and its p value. The sample ratio check runs first: a
traffic split far from the planned one stops the run at a gate, because the comparison may not be fair. An interval that
includes zero means "no evidence of a difference at this sample size", not "no effect". Every number in the memo traces to the
run's result.

## Pitfalls

An unequal split by design (90/10) is read as a broken split; this recipe supports equal splits only. Peeking at a
fixed-horizon test; switching to a one-sided test after seeing the direction; headlining the best of several
metrics; mixing ramp-up days into the analysis window; analysing sessions when users were randomised (a unit mismatch makes
results look more certain than they are); reading a non-significant interval as "no effect".
