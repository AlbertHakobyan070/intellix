# ADR-DRAFT-C: Forks and replans after a pre-registration lock are exploratory unless acknowledged

| | |
|---|---|
| Status | DRAFT (proposal by Fable, 2026-11-10; not decided) |
| Date | 2026-11-10 |
| Decides | A refinement of CONSENSUS **D7** (pre-registration locked at the plan gate; exploratory analyses labelled and excluded from confirmatory claims; `plan.deviation` events need owner acknowledgement) for the fork and replan paths D7 also grants |

## Context

- SPEC §5 (lines 83–89): pre-registration is locked at the plan gate; profiling is outcome-blind before the lock; "a later
  change is a deviation the owner must acknowledge; exploratory results are labelled and must not support confirmatory
  claims"; "a plan may be forked from any step (upstream artifacts reused by hash)".
- `docs/TRD.md` line 1299: `POST /api/runs/:id/fork` with body `{at_step, params}`.
- DECISIONS L-35: `seed_root` excludes params; "a fork or replan keeps its parent revision's goal"; V021 refuses `$prereg`
  outside a confirmatory step; the fork memo reuses every succeeded attempt except the subtree at `at_step`.
- `docs/contracts/M5a.md` §10.3 defines `prereg.deviate` for a running plan (handled like `ask_owner`). The contract does not
  mention forks. `exploratory_allowed` is a plan-level pin (`docs/contracts/M1.md` line 290).
- EVALUATION trap 14 ("try tests until one is significant") is caught by the critic's plan pass on a single plan. A
  sequence of forks, each a valid plan, is not one plan.

The gap: a fork at the analysis step with `params` that change α, the test, the metric or the stop rule compiles a new
plan whose pre-registration is "locked" at its own gate, after the data (and the parent's result) were seen. Nothing
labels it. This is the forking-paths problem D7 exists to prevent, reached through D7's own fork feature. The same holds
for a replan that edits the pre-registration block after the lock, unless `prereg.deviate` already covers that path (M5a
§10.3 covers a running plan's deviation; a replan is a new revision).

## Decision (proposed)

1. **Pre-registration lineage.** A forked or replanned revision records `prereg_parent_digest` (the parent's locked
   pre-registration digest) beside its own `prereg_digest`.
2. **Rule.** If the parent's pre-registration was locked and `prereg_digest != prereg_parent_digest`, the compiler sets
   `confirmatory: false` on every analysis step that read `$prereg` and labels the plan `exploratory (post-lock change)`,
   **unless** the fork's gate carries an owner-acknowledged `plan.deviation` naming the changed fields. With the
   acknowledgement the plan stays confirmatory and the report's assumptions section states "pre-registration changed after
   data were seen: <diff>", which `critic.grounding` checks is present (a `report.prereg_change_disclosed` check).
3. **What does not trigger the rule.** A fork that changes only non-pre-registration params (a chart title, a budget, an
   output format) or that re-runs an upstream step with identical pre-registration; a fork of a plan that was never locked
   (exploratory or T1 informational, M3a-D52).
4. **Holdout.** A confirmatory fork that keeps the pre-registration but changes the data input must have a holdout
   fingerprint different from every ancestor's analysis input, or it is labelled "re-analysis of seen data" (a check
   `leak.holdout_reused`); this closes the "same test, same data, new seed" path.
5. **Hooks.** A hook's auto-approval on an identical plan digest (D22) implies an identical pre-registration, so hooks are
   unaffected.

## Consequences

- Two fields on plan revisions (additive), one compiler stage, two checks, one report rule, gate-card text for the fork
  gate ("this fork changes the pre-registration; continue as exploratory, or acknowledge the deviation").
- The owner keeps the freedom to fork; the label is what changes. The step memo still reuses upstream work.
- EVALUATION gains a trap: "fork after a null result with α 0.10" expects an exploratory label or an acknowledged
  deviation with disclosure, never an undisclosed confirmatory claim.
- Lands in M6 at the earliest (M5 is frozen and the fork route is M3-5's; the M7 console's fork screen reads the label).

## Alternatives considered

| Option | Why not |
|---|---|
| Forbid forks at or after a confirmatory analysis step | removes a legitimate tool (re-run with a corrected data pipeline keeps the pre-registration) |
| Rely on the critic's plan pass to notice | the critic sees one plan; the sequence is invisible to it without lineage |
| Treat every fork as exploratory | punishes the common case (a fork that changes nothing pre-registered) |

## Follow-ups

- Architect: lineage fields, the compiler stage, checks `report.prereg_change_disclosed` and `leak.holdout_reused`, the
  fork gate card; hermetic tests on a fixture plan: a changed α forks exploratory; an acknowledged deviation stays
  confirmatory with the disclosure present; an unchanged pre-registration is untouched.
- Methodologist: review the rule against the pre-registration literature the cookbooks cite (Nosek et al. 2018 on
  pre-registration; Gelman and Loken 2013 on forking paths; verify citations before adding them to a cookbook).
- Docs keeper: SPEC §5, TRD Plan IR and Journal/replay/fork, PRD FR-14 clause.
