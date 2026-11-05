---
name: cmp.core
version: 1.0.0
description: The compile fixture's main pack, with two tables, a check registry, a rubric and a schema template.
provides:
  tables: [tables/select.csv, tables/engine.csv]
  checks: [checks/checks.yaml]
  rubrics: [rubrics/r.v1.md]
  templates: [templates/cmp_result.schema.json]
loads_for: [stats.ab_test, db.select_engine, ml.tabular_classification]
desk: analyst.statistics
---

# cmp.core

A test fixture, not content.
