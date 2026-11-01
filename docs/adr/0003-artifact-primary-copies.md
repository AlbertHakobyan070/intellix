# ADR-0003: Artifact primary copies on an ext4 named volume

| | |
|---|---|
| Status | Proposed |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (CAS location) |

## Context
Spike: `docs/notes/M0-spikes/0003-cas-throughput.md`, data `docs/notes/M0-spikes/0003-cas_throughput.json`
(reduced run: 256 MB blob, 500 small files, 3 repetitions).

| target | big blob MB/s | small files/s |
|---|---|---|
| ext4 named volume | 331.7 | 354.4 |
| NTFS bind mount | 42.9 | 12.5 |

The full workload (1 GB, 10 000 files) did not finish in 35 min on NTFS and was not run on ext4.

## Decision
The content-addressed store's primary copy lives on an ext4 Docker named volume (about 7.7x faster for blobs, about 28x
for small files). NTFS under `A:\DS_Agents` holds only owner-visible exports, copied out on demand.

## Consequences
TRD storage layout: CAS on a named volume; workspace and exports on NTFS. Backups must read the volume.
The full-size run on ext4 is still owed.

## Alternatives considered
| Option | Result |
|---|---|
| ext4 named volume | chosen, measured above |
| NTFS bind mount | 7.7x / 28x slower; 10 000-file run incomplete after 35 min |

## Follow-ups
Run the contract-size workload once on the ext4 volume to confirm the commit budget.
