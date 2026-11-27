# ADR-0019: Checkpoint C1 — finish the knowledge loops and demo jobs, then pause

| | |
|---|---|
| Status | **Accepted by the owner 2026-11-28** (the checkpoint, all five demo jobs, both safeguards). The work-package detail below is the lead's and is revised as C1 is built |
| Date | 2026-11-28 |
| Decides | Amends D20 (build order): the plan stops at checkpoint C1 instead of running through M9 and M10. Defers parts of D5 (the `ds-py-ml`, `ds-py-gpu` and `ds-r` images), D18 (the external suites and the weekly bench), D19 (Stages 2 and 3) and D22 (recipes for the whole catalogue). Reverses no guarantee in `CLAUDE.md` |
| Sources | the owner's message of 2026-11-28 (below); `docs/IMPLEMENTATION_PLAN.md` (M6, M8, M9 and M10 sections); `docs/COOKBOOKS.md`; `docs/notes/DECISIONS.md` |

## Context

The owner, 2026-11-28, in summary: the foundation and the engines work; the project feels too big to carry on to M10
and beyond for now; foundation plus a harness that runs a few verifiable, demo-oriented jobs is enough for the project
to stand in an AI-engineering portfolio. In theory there could be a thousand skills, but only a few dozen will ever be
needed. So the project should stop building cookbooks, recipes, scripts and templates for their own sake. It should
build only what a real problem needs, when that problem arrives. Until then, the remaining work goes into a few
important jobs and into workflows that use ARGUS and Noetrix together, or one of them on its own, inside those loops.

What exists at this decision (see `cookbooks/` and `docs/notes/DECISIONS.md` for the live state): the run substrate,
plan IR and deterministic compiler, the scheduler, journal, gates and outbox (M2–M3); `sandboxd`, the kernels and T1
(M4); agents, checks, the critic, decision tables and the first cookbooks across EDA, visualisation, statistics, ML,
time series, mathematics and databases (M5); the knowledge layer: routing, evidence, the Noetrix wrapper, light web
and the ARGUS client (M6, with the gaps listed below); the Mini App with the studio-first console (M7); ETA,
the Ops views, the trace and MLflow paths and the bench harness (M8, partly live).

What is not finished and matters for the owner's own use:

- `serve` does not start `librarian.sweep_loop` or `knowledge.setup` (TRD, "Not wired yet"), so project memory stays
  empty and `memory.search`, `pin_memory` and `resolve_conflict` are not registered.
- The ARGUS client has not run live: M6-6 waits for the owner's ARGUS clone path and service token.
- No restore has been rehearsed: a lost Postgres volume or artifact store would be unrecoverable.

## Decision

The plan stops at **checkpoint C1**. C1 is reached when every item below is done and checked live. After it, the
project is paused. Further work is **atomic**: one cookbook, skill or fix for one real problem, through the runbook in
item 4.

1. **Knowledge loops (finish M6).**
   - `serve` starts the librarian sweep and `knowledge.setup`, so memory fills and its tools are registered.
   - The ARGUS client runs live once (M6-5's live check), with ARGUS's own side kept generic (M6-6).
   - A combined loop. The router answers a question from the Noetrix vault first and calls ARGUS only for what the
     vault does not cover. Every route is recorded on the run, conflicts are visible, and `generated` text is never
     evidence. Both "ARGUS and Noetrix together" and "one of them alone" are demonstrated.
2. **Five demo jobs.** Each runs live on the PC and produces a deliverable in which every number traces to a cell or a
   citation. A replay of the same inputs gives the same plan digest.
   - (a) A CSV is profiled, charted and tested with a hypothesis test.
   - (b) An A/B readout whose analysis plan is pre-registered and locked at the plan gate.
   - (c) A tabular classifier or a univariate forecast, evaluated on held-out data.
   - (d) A method choice grounded in the Noetrix vault, with citations that resolve through `/chunks/{id}`, then
     executed in a kernel.
   - (e) An ARGUS research run whose findings are imported as evidence and cited in a report.
3. **Two safeguards.**
   - Backup and restore (M10-1): a backup job and one restore drill on the PC, written up in `docs/runbooks/restore.md`.
   - A cheap regression gate. The goldens and determinism checks run on every change, so adding one cookbook later
     cannot silently break another. The weekly bench and its budget key (`bench.weekly_usd`) are deferred.
4. **Preservation.**
   - This ADR, plus a status column per work package in `docs/IMPLEMENTATION_PLAN.md` (done, done at C1, deferred).
   - A note under D20 in `docs/debate/CONSENSUS.md` pointing here.
   - A closing entry in `docs/notes/DECISIONS.md`.
   - A runbook, `docs/runbooks/add-a-cookbook.md`, covering one cookbook for one problem: front matter, goldens, traps,
     a methodologist review, the regression gate, and the deploy.
   - Everything merged to `main` and tagged `c1`.
5. **Pause.** The stack stays deployed on the PC for the owner's own use. Resuming starts from this ADR and the runbook.

## Deferred (each with what reopens it)

| Item | Plan reference | Reopens when |
|---|---|---|
| Catalogue breadth (cookbook waves, recipes for every cookbook) | M9 waves, M9-9, D22 | a real problem needs a cookbook that does not exist: build that one through the runbook |
| `ds-py-ml`, `ds-r`, `ds-py-gpu` images | M9-1, M9-2, M9-3, D5 | a cookbook needs a library or runtime the `ds-py` image lacks |
| T3 phases and project memory per phase | M9-4 | a multi-phase project is actually run |
| Local Bot API server (large uploads) | M9-5 | a file over Telegram's download limit has to come in by chat |
| Claude Agent SDK executor, native tool calling in the other drivers | M9-6, M9-7 | a measured quality gap that the current executors cannot close |
| Voice notes | M9-8 | the owner asks for it |
| Hooks (scheduled and inbox-triggered runs) | M9-10 | a recurring job the owner wants run unattended |
| Weekly bench, external suites, sealed-split campaigns | M8-5 (weekly), D18 | a model or engine change whose effect must be measured beyond the goldens |
| Red-team v2, 24 h soak, operations runbooks beyond restore | M10-2, M10-3, M10-4 | the stack is used by anyone but the owner, or exposed beyond the tunnel |
| Stage 2 (VPS) and Stage 3 (AWS) | M10-5, D19 | the PC can no longer host the stack |

## Consequences

- No new cookbook waves, images or M9/M10 items start before C1 unless this table moves an item into C1.
- The earlier target of "M6, M7 and M8 done by 2026-11-30" is replaced by C1.
- The guarantees stay as they are: deterministic compilation, gates, the outbox, traceable numbers, data policy, the
  secrets rules and `sandboxd` as the only Docker client. A deferral removes scope, never a guarantee.
- Contracts already frozen for M6–M8 stay. Parts of them that C1 does not build are marked "deferred (ADR-0019)" where
  they appear, not deleted.

## Alternatives considered

| Option | Why not |
|---|---|
| Carry on to M10 as planned | Most of M9 is catalogue breadth that the owner will not use; the cost and the bulk are the problem being solved |
| Pause now, with nothing more built | Memory stays empty, ARGUS is never shown live, and nothing protects the data: the demo and the owner's casual use both fall short |
| Pause after the demo jobs, without safeguards | A later one-cookbook change could break others unnoticed, and a lost volume could not be restored |

## Follow-ups

The C1 work packages are drawn from the items above and tracked in `docs/notes/DECISIONS.md`:

- W0k-b (serve wiring);
- M6-5's live check and M6-6 (owner inputs: the ARGUS clone path and the token);
- the combined routing loop;
- the five demo jobs;
- M10-1;
- the regression gate;
- the runbook;
- the status columns;
- the tag.
