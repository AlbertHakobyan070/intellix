# Fable review 2026-11-10 — area 03: cookbooks and skills

Proposals only. Nothing here is loaded by the orchestrator; `cookbooks/**` and `skills/**` are untouched.

| File | What it is |
|---|---|
| `catalogue-gaps.md` | the ranked gap analysis against what a personal DS team does, with evidence, the proposed checks, generators and traps, format weaknesses, methodologist items, open questions |
| `validation-log.md` | what was executed (table validation, goldens, pack tests, lint) and what was not |
| `drafts/cookbooks/research/insight_identification.md` | cookbook draft: results → tested, graded candidate insights (exploratory; feeds pre-registration) |
| `drafts/cookbooks/research/direction_development.md` | cookbook draft: vague question → typed sub-questions, falsifiable hypotheses, feasibility, priority, stop rules |
| `drafts/cookbooks/bi/metric_change_diagnosis.md` | cookbook draft: pipeline suspects first, exact decomposition, change vs history, accounting language |
| `drafts/cookbooks/stats/robustness_check.md` | cookbook draft: pre-registered specification curve, primary unchanged |
| `drafts/cookbooks/*/goldens/*.yaml` | one known-truth and one trap golden per cookbook (format COOKBOOKS.md §8.1) |
| `drafts/skills/research.insight/` | pack draft: `insight_test_ladder.csv`, `insight_grade.csv` + goldens, `insight_screens.py` (multiplicity, Simpson, RTM, practical threshold), registry, rubric, template, tests |
| `drafts/skills/research.framing/` | additions to the planned pack: `direction_feasibility.csv`, `voi_priority.csv` + goldens, `framing_checks.py`, registry, rubric, template, tests |
| `drafts/skills/bi.metrics/` | additions to the planned pack: `change_decomposition.csv` + golden, `decomposition.py` (additive, Kitagawa rate/mix, sum check, robust z), registry, rubric, template, tests |
| `drafts/skills/stats.robustness/` | pack draft: `robustness_family.csv` + golden, `robustness.py` (digest lock, redundancy, silent drop, curve summary), registry, rubric, template, tests |

Run the pack tests from the repo root with the project venv:

```
.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider docs/proposals/2026-11-10-fable/03-cookbooks-skills/drafts/skills
```

They import the live reference evaluator `skills/_shared/decision_table.py` read-only.
