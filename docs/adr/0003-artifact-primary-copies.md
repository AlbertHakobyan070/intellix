# ADR-0003: Artifact primary copies on an ext4 named volume

| | |
|---|---|
| Status | Accepted by the owner (2026-11-02), after the decision rule below was met by the 3-repetition contract-size run (commit 6f07261) |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (CAS location); D4 default kept |

## Context
Spike: `docs/notes/M0-spikes/0003-cas-throughput.md`, data `docs/notes/M0-spikes/0003-cas_throughput.json`.
Each commit is write + fsync + rename + sha256.

Contract size (1 GB blob, 10 000 small files, 3 repetitions, `docs/contracts/M0.md` section 9), commit 6f07261,
measured 2026-11-02T13:18:48Z. Medians, with p95 of the times:

| target | big blob MB/s | blob s median / p95 | small files/s | small files s median / p95 |
|---|---|---|---|---|
| ext4 named volume | 140.8 | 7.271 / 10.203 | 58.2 | 171.949 / 225.6 |
| NTFS bind mount | 20.5 | 49.993 / 53.819 | 9.4 | 1065.052 / 1068.521 |
| ratio ext4 / NTFS | 140.8 / 20.5 = 6.9x | | 58.2 / 9.4 = 6.2x | |

Earlier runs, same direction:
- Full size, 1 repetition, commit b44cd00: 5.6x blob, 12.5x small files.
- Reduced (256 MB, 500 files, 3 repetitions), commit 963c423: 7.7x blob, 28.4x small files.

Host load during the runs is unmeasured (other agents and a bake-off container were running). The ext4 spread is wider
than NTFS's (small files 143-226 s across repetitions). Treat absolute numbers as a baseline for this workload only;
the ratios are the signal.

Disk note (2026-11-03, ADR-0009): the two targets sat on different disks. The ext4 volume lives in Docker Desktop's disk
image on `G:` (NVMe SSD); the NTFS bind mount was on `A:` (`ntfs_dir` in the JSON; a Storage Space on one HDD). Each
ratio therefore measures filesystem and disk together, not ext4 alone. The decision below holds while the image stays
on `G:`; if ADR-0009 moves it to `A:`, re-measure there.

CONSENSUS D4, `docs/TRD.md`, `docs/contracts/M0.md` and `docs/IMPLEMENTATION_PLAN.md` set no commit-time budget
(no seconds, MB/s or files/s target for CAS commits). So no budget is missed.

## Decision
The content-addressed store's primary copy lives on an ext4 Docker named volume (`dsa_cas`). In the 3-repetition
contract-size run it is 6.9x faster for the 1 GB blob and 6.2x faster for 10 000 small files than the NTFS bind mount.
NTFS under `A:\DS_Agents` holds deliverables, published write-once to `A:\DS_Agents\workspace` (D4 default), including
`events.jsonl` at run end.

This keeps the D4 default. It changes no CONSENSUS decision.

The rule set before the run, "accept if ext4 beats NTFS on median MB/s and median files/s in the 3-repetition run",
is met. The owner accepted this ADR on 2026-11-02 (the M0 contract keeps an ADR `proposed` until the owner accepts).

## Consequences
TRD storage layout stands: CAS on a named volume; workspace and exports on NTFS. The nightly job in the TRD
writes a CAS manifest (JSON) next to `pg_dump`. It is not a backup of blob contents. Blob backup of `dsa_cas` is not
covered by the TRD and needs its own decision.

If M1-3 or a later milestone adds a commit-time budget, compare it with the ext4 figures above and re-measure on an
idle host.

## Alternatives considered
| Option | Result |
|---|---|
| ext4 named volume | chosen, measured above |
| NTFS bind mount | 6.9x slower for the blob and 6.2x slower for small files (3 repetitions); slower in every earlier run as well |

## Follow-ups
- Blob backup of `dsa_cas` (open; not in the TRD).
