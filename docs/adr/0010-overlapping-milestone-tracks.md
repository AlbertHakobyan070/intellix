# ADR-0010: Overlapping milestone tracks for the November 2026 dates

| | |
|---|---|
| Status | Accepted by the lead under the owner's delegation (2026-11-03); owner review open |
| Date | 2026-11-03 |
| Decides | CONSENSUS D20 (Build): the strict milestone sequence |

## Context
D20 orders the milestones as a chain (M0 → M1 → … → M10) and freezes contracts per milestone. On 2026-11-03 the owner
set two dates: a basic version (M0-M4) by Sunday 2026-11-08 10:00 local (UTC+4) and a great prototype (M5-M7) by
2026-11-13. They also delegated decisions, asking that each one be registered (`docs/notes/DECISIONS.md`).
`docs/blueprints/SCHEDULE.md` (architect, 2026-11-03) shows the strict chain cannot meet Sunday. The real gates are
two 24 h runs: ADR-0001's confirming reconciler run before M2's substrate work, and M3's gate-timeout run. Most work in
M2, M3 and M4 does not depend on either run.

## Decision
A milestone may run as two tracks, named `M<n>a` and `M<n>b` in SCHEDULE.md. A track starts as soon as every contract it
consumes is frozen and committed. These D20 invariants stay unchanged:
- contracts first, and frozen per milestone;
- one work package per subagent, with disjoint files;
- the model assignments;
- every guarantee in `CLAUDE.md`.

M6 and M7 may still run in parallel, as before. A milestone is signed off only when both its tracks pass review and the
live acceptance table.

## Consequences
- Up to three build sessions share the PC, the dev database, `cli.py`, `compose.yaml` and migration numbers. SCHEDULE.md's
  rules cover this:
  - throwaway databases per test session;
  - `cli_*.py` modules loaded by `cli.py`;
  - per-milestone migration ranges.

  If the RAM watcher fires, drop to two sessions.
- Merges get more frequent. The lead merges M0 into later branches whenever M0 docs change.

## Alternatives considered
| Option | Result |
|---|---|
| Strict D20 chain | misses Sunday by about two days (SCHEDULE.md) |
| Cut scope instead of overlapping | still blocked by the two 24 h runs; cuts stay a fallback (SCHEDULE.md cut lines) |

## Follow-ups
- Annotate D20 in CONSENSUS once the M0 docs update lands.
- The owner reviews this ADR. To reverse it, return to the strict chain and keep the split tracks' commits.
