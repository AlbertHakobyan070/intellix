# ADR-0003: Artifact primary copies on an ext4 named volume

| | |
|---|---|
| Status | Proposed - pending owner |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (CAS location); D4 default kept |

## Context
Spike: `docs/notes/M0-spikes/0003-cas-throughput.md`, data `docs/notes/M0-spikes/0003-cas_throughput.json`.
Each commit is write + fsync + rename + sha256.

Full contract size (1 GB blob, 10 000 small files, 1 repetition), commit b44cd00, measured 2026-11-02:

| target | big blob MB/s | blob s | small files/s | small files s |
|---|---|---|---|---|
| ext4 named volume | 91.7 | 11.17 | 75.2 | 132.945 |
| NTFS bind mount | 16.4 | 62.321 | 6.0 | 1659.06 |
| ratio ext4 / NTFS | 91.7 / 16.4 = 5.6x | 62.321 / 11.17 = 5.6x | 75.2 / 6.0 = 12.5x | 1659.06 / 132.945 = 12.5x |

Reduced run (256 MB, 500 files, 3 repetitions), commit 963c423, measured 2026-11-01 (same file, earlier version):

| target | big blob MB/s | small files/s |
|---|---|---|
| ext4 named volume | 331.7 | 354.4 |
| NTFS bind mount | 42.9 | 12.5 |
| ratio ext4 / NTFS | 331.7 / 42.9 = 7.7x | 354.4 / 12.5 = 28.4x |

The two runs differ in workload, and that is a confounder: 1 GB vs 256 MB blob, and 10 000 files vs 500 files. The drop
in ext4 small files from 354.4 to 75.2 files/s may come from the larger workload. The host may also have been busy with
other agents and a bake-off during the full run. That is an unmeasured observation: no committed JSON or log records
host load. Do not use it to explain the absolute numbers. Both runs agree on the direction: ext4 is faster for blobs
and for small files. The ratios (5.6x and 12.5x full; 7.7x and 28.4x reduced) are the signal.

CONSENSUS D4, `docs/TRD.md`, `docs/contracts/M0.md` and `docs/IMPLEMENTATION_PLAN.md` set no commit-time budget
(no seconds, MB/s or files/s target for CAS commits). So no budget is missed. The full-run ext4 figures are recorded
as the baseline, not judged against a threshold.

## Decision
The content-addressed store's primary copy lives on an ext4 Docker named volume (`dsa_cas`). In the full run it is 5.6x
faster for the 1 GB blob and 12.5x faster for 10 000 small files than the NTFS bind mount. NTFS under `A:\DS_Agents`
holds deliverables, published write-once to `A:\DS_Agents\workspace` (D4 default), including `events.jsonl` at run end.

This keeps the D4 default. It changes no CONSENSUS decision.

## Consequences
TRD storage layout stands: CAS on a named volume; workspace and exports on NTFS. The nightly job in the TRD
writes a CAS manifest (JSON) next to `pg_dump`. It is not a backup of blob contents. Blob backup of `dsa_cas` is not
covered by the TRD and needs its own decision.

Limits of the evidence:
- The full run is 1 repetition, not the 3 in `docs/contracts/M0.md` section 9. There is no p95 spread for it (median = p95 = the single value).
- Host load during the full run is unmeasured. The full and reduced runs also differ in workload size (see Context).
  Treat absolute numbers as a baseline for this workload only.
- No commit-time budget exists. If M1-3 or a later milestone adds one, compare it with the full-run ext4 figures above
  and re-measure on an idle host.

## Alternatives considered
| Option | Result |
|---|---|
| ext4 named volume | chosen, measured above |
| NTFS bind mount | 5.6x slower for the blob and 12.5x slower for small files in the full run; slower in the reduced run as well |

## Follow-ups
Owner steps to accept (the contract needs 3 repetitions; the full run has 1):
1. Copy the current evidence first, because the script overwrites it:
   `copy docs\notes\M0-spikes\0003-cas_throughput.json docs\notes\M0-spikes\0003-cas_throughput.full-1rep.json`
2. Run `python scripts/spikes/cas_throughput.py --json` with 3 repetitions at contract size. Check the script's options
   for the repetition flag (`python scripts/spikes/cas_throughput.py --help`). This overwrites
   `docs/notes/M0-spikes/0003-cas_throughput.json`.
3. Commit the new JSON and record the commit hash here and in the spike report.
4. Decision rule: accept if ext4 beats NTFS on median MB/s and median files/s in the 3-repetition run. No absolute
   threshold exists (none is set by CONSENSUS, TRD, contract or plan). If the ratio reverses, write a follow-up ADR.
5. Set Status to Accepted and date it.
