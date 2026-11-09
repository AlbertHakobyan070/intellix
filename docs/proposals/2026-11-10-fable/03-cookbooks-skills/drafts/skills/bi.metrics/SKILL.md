---
name: bi.metrics
version: 0.2.0-draft
description: Explain a metric change as an exact accounting over slices (additive contributions, or rate and mix terms for a ratio), sized against the metric's own history, after the pipeline suspects are cleared; attribution language, never causal language.
provides:
  tables: [tables/change_decomposition.csv]
  checks: [checks/decomposition.py]
  rubrics: [rubrics/diagnosis.v1.md]
  templates: [templates/change_memo.md]
loads_for: [bi.metric_change_diagnosis, bi.kpi_tree_dashboard, ts.anomaly_detection]
desk: analyst.eda
---

# bi.metrics

**Status: DRAFT proposal (Fable review 2026-11-10).** `bi.metrics` is the pack the
catalogue already names for `bi.kpi_tree_dashboard` (COOKBOOKS.md §10, W2); this
draft adds the decomposition table and checks to it.

## 1. Vocabulary

- **Additive metric**: a sum or count; the change is the sum of slice changes.
- **Ratio metric**: numerator over denominator (conversion rate, average order
  value). Its change splits exactly into a **rate term** (each slice's own ratio
  moved) and a **mix term** (the slices' weights moved), Kitagawa 1955.
- **Comparable periods**: equal length and the same weekday composition, or
  per-day rates. Otherwise there is no "change" to explain.
- **Pipeline suspects**: the non-business causes that explain most apparent
  metric changes: row counts by period, schema or tracking changes, duplicate
  fan-out from a join, late-arriving data. Cleared *before* decomposition.
- **Robust z**: the change divided by the scaled median absolute deviation of
  past period-over-period changes (×1.4826); needs at least 8 past changes.

## 2. Inputs the table reads

`metric.kind` (`additive`, `ratio`), `dimensions.count`, `history.periods`,
`periods.comparable` (from `diag.periods_comparable`).

## 3. Procedure

1. Pipeline screen first; a failed suspect gates the run (`diag.pipeline_suspects_first`).
2. Comparability (`diag.periods_comparable`); normalise or stop.
3. Table lookup → decomposition method and noise reference.
4. Decompose; the contributions must sum to the total within 1e-9 relative
   (`diag.decomposition_sums_to_total`). For ratios the convention is current-period
   weights for the rate term and base-period rates for the mix term
   (`convention: current_weights`); the symmetric Kitagawa form is the alternative.
5. Rank slices by `|contribution|` and by *surprise* (share of change minus share
   of base), and run the Simpson screen on the top slice.
6. Size the change against history (`diag.change_vs_noise`).
7. Memo in accounting language: "X accounts for 60 % of the change", "the mix term
   explains the fall; no slice's rate moved". Never "X caused the drop"
   (`diag.no_causal_language`).

## 4. Allowed language

"accounts for", "contributes", "of the change is in", "the rate term", "the mix
term", "within the usual period-to-period variation", "N robust-z units outside
the usual variation". Forbidden: "caused", "because of", "drove", "is the reason".

## 5. For the methodologist

1. The mix/rate convention (current weights for rate, base rates for mix) is one of
   two exact orderings; the symmetric form is order-free. Confirm the default.
2. The 8-period floor for the robust z is a convention.
