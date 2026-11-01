# ADR-0006: WSL2 memory budget

| | |
|---|---|
| Status | Proposed |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (WSL2 memory) |

## Context
Spike: `docs/notes/M0-spikes/0006-wsl-memory.md`, data `docs/notes/M0-spikes/0006-wsl_memory.json`. Only idle was measured:
guest used 995 MB, `vmmem` 3552.8 MB. The postgres and noetrix states are not measured.

## Decision
Undecided; no `.wslconfig` cap is set. Idle `vmmem` is about 3.5x the guest's use (reclaimable cache), so a cap is expected;
choose it after measuring the postgres and noetrix states.

## Consequences
TRD resource sizing stays provisional.

## Alternatives considered
| Option | Result |
|---|---|
| Uncapped VM | idle `vmmem` 3.5 GB |
| Capped via `.wslconfig` | value pending the two states |

## Follow-ups
Set `DSA_PG_ADMIN_PASSWORD`, start postgres and Noetrix, run `wsl_memory.py --state postgres|noetrix --json`.
