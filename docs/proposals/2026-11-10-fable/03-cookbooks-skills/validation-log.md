# Validation log — area 03 drafts (2026-11-10)

What was actually executed on the owner's PC, with the project venv
(`A:/DS_Agents/app/.venv`, Python 3.12; numpy 2.5.4, scipy 1.18.1, pandas 3.1.0 present).
No Docker, no network, no LLM, no git write. Read-only use of the live
`skills/_shared/decision_table.py`.

## 1. Decision tables and their goldens

Script: a scratchpad copy of the live evaluator's entry points
(`DecisionTable.load`, `validate`, `run_goldens`) plus an assertion that every row
is reached by at least one golden case (COOKBOOKS.md §4.5 rule). Result of the
final run (after the two `dq_screen` additions to the ladder):

```
ok  bi.metrics/tables/change_decomposition.csv:        8 rows,  8 golden cases, digest 9dc469566d93
ok  research.framing/tables/direction_feasibility.csv: 15 rows, 15 golden cases, digest 751ffdc7ed25
ok  research.framing/tables/voi_priority.csv:          10 rows, 10 golden cases, digest 8790e9807058
ok  research.insight/tables/insight_grade.csv:         10 rows, 10 golden cases, digest 7e78c8f1d096
ok  research.insight/tables/insight_test_ladder.csv:   12 rows, 12 golden cases, digest d288e26dcb72
ok  stats.robustness/tables/robustness_family.csv:     11 rows, 12 golden cases, digest f8f74a73065a
ALL OK
```

One defect found and fixed on the way: range cells `[0,2]` and `[1,2]` in
`insight_grade.csv` must be CSV-quoted because they contain a comma (the
evaluator reported "row 3: 15 cells, header has 14").

## 2. Pack checks and tests

```
.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider docs/proposals/2026-11-10-fable/03-cookbooks-skills/drafts/skills
52 passed
```

Covers: Holm and BH against textbook values; a 40-segment fishing trap failing and
a real effect passing multiplicity; Simpson reversal, attenuation and agreement;
regression-to-the-mean trap (no intervention, worst decile "improves") warning
and a planted 0.8 effect passing; practical-threshold effect and null claims;
additive and ratio decompositions summing exactly under both conventions; the
pure mix-shift trap having a zero rate term; robust z with and without history;
spec-list digest stability, post-lock edit detection, duplicate specifications,
silent drops, the fragile-curve summary; question-tree typing, cycles and bound,
falsifiability, stop rules, generated-evidence refusal; plus the structural
table assertions (causal language only on the randomised row, every ladder row
screens multiplicity and data quality, only `strong_linked` reaches grade A, joint
inference only under randomisation, every robustness row forbids dropping the
primary).

Two test defects fixed during the run: the RTM screen originally used a bare
`beyond > 0`, which is a coin flip under the null; it now requires the excess over
the expected regression to clear `z_margin` (2) standard errors of the selected
group's mean change. The curve-summary test expected 5/8 same-sign; the correct
value is 4/8 (a 0.00 estimate has no sign); the code was right, the test was wrong.

## 3. Lint

```
ruff check --line-length 130 --select E,F,W,I,B,UP docs/proposals/.../drafts/skills   → All checks passed!
```
(after `ruff format --line-length 130` on the nine draft Python files).

## 4. Not executed

- `dsa cookbook compile` / `dsa cookbook test` / `dsa plan compile` on the four
  cookbook drafts: the CLI's availability and its behaviour on `map` steps and on
  the `$item` reference were not checked; the front matter was written against
  `contracts/schemas/cookbook.v1.json` (top-level required keys, `PreregSpec`
  required `confirmatory_when` and a string `primary_metric`, `preregistration`
  nullable, StepSpec fields incl. `over`/`item`/`requires_lock`) but not validated
  by a schema validator run.
- The check functions were run under pytest on the host, not inside a `checks`
  kernel through `checks.run`; the `checks.yaml` bindings (`$artifact.<name>.<path>`)
  were not resolved against real artifacts.
- The cookbook goldens (`drafts/cookbooks/*/goldens/*.yaml`) are specifications of
  expected behaviour; their generators (`rtm_selection`, `segment_fishing`,
  `metric_step_logging`, `ratio_mix_shift`, `spec_curve_fragile`, `noetrix_hits`,
  `inventory_churn`, `ab_continuous`, `ab_result_from_data`, `ols_result_from_data`)
  do not exist yet.
- Library availability inside `images/ds-py/requirements.lock` for the analyst
  steps (statsmodels for HAC standard errors, lifelines) was not checked.
