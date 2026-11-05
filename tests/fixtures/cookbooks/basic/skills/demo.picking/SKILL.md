---
name: demo.picking
version: 1.0.0
description: A tiny pack for the loader's tests, with one table, one check registry, one rubric and one schema template.
provides:
  tables: [tables/pick.csv]
  checks: [checks/checks.yaml]
  rubrics: [rubrics/pick.v1.md]
  templates: [templates/pick_result.schema.json]
loads_for: [demo.pick_method]
desk: analyst.statistics
applies_when: "profile.n_rows >= 10"
---

# demo.picking

Pick a method from `tables/pick.csv`. This pack is a test fixture, not content.
