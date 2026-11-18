---
name: ml.validation_design
version: 1.0.0
description: A fixture copy of the validation design pack's leakage checks, for M5-2's runner tests (M5a 6.2 and 6.3).
provides:
  checks: [checks/checks.yaml, checks/leakage.py]
---

# ml.validation_design (fixture)

The floor checks `leak.temporal_split` (Revision 3's `skip_when`), `leak.split_disjoint` (Revisions 6 and 7's `cv_choice`
binding) and `leak.feature_after_label`, a non-floor check whose `skip_when` reads an output, and an estimator. No kernel runs
them in M5a; the runner's tests run them through a fake `KernelChecks`.
