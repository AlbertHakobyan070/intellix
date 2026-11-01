---
rubric: db/db_selection.v1
version: 1.0.0
applies_to: [db.select_engine, dwh.requirements]
pass_score: 0.7
judge_role: review.critique
---

# Critic rubric — database selection memo (v1)

| # | Dimension | Weight | 1 | 0.5 | 0 |
|---|---|---|---|---|---|
| 1 | **Inputs are facts** | 0.20 | workload, shape, projected volume, concurrency, consistency, ops capacity and target stated with their source (profile, owner answer, goal) | one input assumed and labelled as such | inputs guessed, or the shape mis-classified (a traversal workload called relational) |
| 2 | **Decision follows the table** | 0.20 | the engine equals the `MethodChoice` (or a recorded owner choice); the `rule_or_rationale` is cited | a deviation with a written reason | an engine outside the table's options without an owner choice |
| 3 | **Why not** | 0.20 | every alternative in the row is addressed with the table's reason and any project-specific one | alternatives listed, reasons thin | no alternatives discussed |
| 4 | **Consequences** | 0.15 | operations burden, backup/restore, migration path and cost stated for the chosen engine at the deployment target | partial | none |
| 5 | **Reversal trigger** | 0.10 | a measurable condition that would change the decision | vague | none |
| 6 | **Fit with the data policy and target** | 0.10 | a managed cloud engine is not proposed for `local_only` data; the engine runs where the project deploys | minor mismatch | data policy ignored |
| 7 | **Hand-off** | 0.05 | names the next cookbook (ERD, Kimball, Data Vault) and the modelling style | implicit | missing |

**Blocking conditions**: a cloud-managed engine for a `local_only` project; an
engine not in the table's options without an owner choice recorded in the plan
revision; no `why_not` section.
