# ADR-0001: Run substrate

| | |
|---|---|
| Status | Proposed |
| Date | 2026-11-02 |
| Decides | CONSENSUS D1 (run substrate, M0 bake-off) |

## Context
CONSENSUS D1 settles the substrate by a bake-off of DBOS Transact against a LangGraph kernel on one 7-step plan
(`prototypes/bakeoff/plan.yaml`), judged by `harness.results.decide(dbos, langgraph)`.

Evidence on disk:
- `prototypes/bakeoff/results/langgraph.json` (committed, time_scale 1.0, 313 LOC).
- `prototypes/bakeoff/results/dbos.json` does **not exist**. Only per-criterion logs exist for DBOS:
  `prototypes/bakeoff/results/logs/dbos/c1.log` to `c6.log` (all pass); `c7.log` is empty and there is no log for 8-11.

Criterion table (1-6 are the scripted tests; 7-11 are DBOS-only):

| # | Criterion | DBOS (logs) | LangGraph (json) |
|---|---|---|---|
| 1 | dependent_starts | pass, s3 0.499 s after s1 | **fail**, s3 840.041 s after s1 (limit 5 s) |
| 2 | branch_independent | pass | **fail**, s5 unfinished, s6 not started while s4 gate waited |
| 3 | kill_after_call_3 | pass, 0 double charges | pass |
| 4 | replan_no_stale | pass | pass |
| 5 | offline_replay | pass | pass |
| 6 | single_driver | pass | pass |
| 7-11 | DBOS-only | not recorded (c7 empty, 8-11 absent) | n/a |

Output of `decide(dbos.json, langgraph.json)`: **cannot be computed**, because `dbos.json` is missing.
Applying D1 by hand on the logs is not a substitute: D1 needs criteria 7, 8 and 10 for DBOS.
What the logs do establish: LangGraph fails 1 and 2, so it cannot win on D1's second clause; DBOS passes 1-6.
DBOS gaps on 9 and 11: unknown (not recorded); D1 allows them to fail.

## Decision
No substrate is chosen by this ADR. The D1 result is **undecided until `dbos.json` is produced**. Action: run the DBOS
prototype to completion (criteria 7-11) and commit `results/dbos.json`, then re-run `decide()` and apply its output
verbatim. If the output is `undecided`, run the `adr-panel` workflow rather than choosing. Plan A (DBOS) remains the
working assumption only as CONSENSUS already states; this ADR does not confirm it.

## Consequences
- TRD "Run substrate" and M2 work depend on the final choice; the `RunSubstrate` interface is unaffected.
- No CONSENSUS guarantee is weakened.

## Alternatives considered
| Option | Result |
|---|---|
| DBOS Transact | passes 1-6 per logs; 7-11 unmeasured |
| LangGraph kernel | fails 1 and 2 (840 s start lag; branch blocked by gate) |
| In-house reconciler | only if neither passes 3 and 6; LangGraph passes both, so not triggered |

## Follow-ups
- Complete the DBOS run and commit `prototypes/bakeoff/results/dbos.json` (also record the image digests, `unrecorded` in langgraph.json).
- Re-run `decide()`, then update this ADR to Accepted or call `adr-panel`.
