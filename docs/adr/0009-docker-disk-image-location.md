# ADR-0009: Where Docker's disk image lives on the owner's PC

| | |
|---|---|
| Status | Accepted by the owner (2026-11-03): option 1 |
| Date | 2026-11-03 |
| Decides | CONSENSUS D4, the clause "Docker disk image relocated to `A:\DS_Agents\runtime\docker-data` (C1)" |

## Context
D4 moves Docker's disk image under `A:\DS_Agents\runtime\docker-data` to honour C1 ("All files live under `A:/DS_Agents`",
`docs/research/context-pack.md:56`). The TRD (Volumes), `docs/TELEGRAM_PC_LINK.md` §2 row A and ADR-0002 Mode 1 step 1
repeat the move. The debate did not record what disk `A:` is.

Read on 2026-11-03 with read-only PowerShell (`Get-PhysicalDisk`, `Get-Disk`, `Get-VirtualDisk`, `Get-Volume`):

| Drive | Device | Free |
|---|---|---|
| `A:` | Storage Space "Space" (resiliency Simple) on one SATA HDD, Seagate ST4000DM004 4 TB (5400 rpm, SMR per retailer listings, not Seagate's datasheet) | 837 GB of 3,717 GB |
| `G:` | Samsung SSD 9100 PRO 2TB, NVMe | 743 GB of 1,863 GB |
| `C:` | Samsung SSD 860 EVO 250GB, SATA | 37 GB of 231 GB |

- Docker Desktop's disk image is already on `G:`: `CustomWslDistroDir` is `G:\DockerData\DockerDesktopWSL` (Docker Desktop
  `settings-store.json`, read the same day; only that key and `AutoStart` were read). `A:\DS_Agents\runtime` is empty.
- The image is global. `docker system df` the same day: images 29.94 GB, build cache 35.67 GB, local volumes 3.02 GB.
  Moving it moves every container and volume on the PC, not only DS Agents'.
- ADR-0003 therefore compared ext4 inside the image on the NVMe `G:` with an NTFS bind mount on the HDD `A:` (`ntfs_dir`
  `A:\DS_Agents\runtime\dsa_spike_cas_xopqiywc` in `docs/notes/M0-spikes/0003-cas_throughput.json`). Its ratios (6.9x
  blob, 6.2x small files) mix filesystem and disk. ext4 on `A:` was never measured.

## Decision
Accepted: option 1. The owner relaxed C1 for this PC on 2026-11-03: the PC is a development host, the "all under
`A:/DS_Agents`" rule may be broken for it, `G:` is not meant as long-term storage, and backups belong on `A:`. Storage
for the deployment (VPS, EC2, hybrid with this PC) is decided with that target (`docs/TELEGRAM_PC_LINK.md` §9).

The options as put to the owner:

1. **Keep the image on `G:`** (recommended). Postgres, the CAS, DuckDB, kernels and caches stay on the NVMe; everything
   DS Agents writes as files (workspace, inbox, logs, backups) stays under `DS_AGENTS_HOME` on `A:`. C1 then reads
   "every file DS Agents writes lives under `DS_AGENTS_HOME`; Docker's own disk image lives where the owner keeps Docker".
   Nothing moves, and backups on `A:` sit on a different physical disk from the live data.
2. **Follow D4 as written**: move the image to `A:\DS_Agents\runtime\docker-data`. C1 holds literally; live data and
   backups share one HDD in a Storage Space without redundancy, and so does every other container on the PC.
   Before accepting, re-run `scripts/spikes/cas_throughput.py` there and compare with ADR-0003.
3. **Move `DS_AGENTS_HOME` to `G:`** (for example `G:\DS_Agents`). C1 holds on the fast disk; `G:` has less free space,
   and live data and backups share one disk.

The image stays where it is. ADR-0002 measures both boot modes with their disks on `G:`.

## Consequences
- Option 1: annotate D4; edit the TRD Volumes paragraph and layout, TELEGRAM_PC_LINK §2 row A and §3, ADR-0002's owner
  steps and `docs/notes/M0-spikes/0002-boot.md` to the image on `G:`. ADR-0002 Mode 2 imports its distro on `G:` too, so
  both boot modes are measured on the same disk. ADR-0003's decision is unchanged: its ext4 runs already used this disk.
- Option 2: re-measure ADR-0003 on `A:`; ADR-0002 Mode 1 is measured after the move.
- Option 3: `DS_AGENTS_HOME` changes in `.env`; workspace and backups move to `G:`.

## Alternatives considered
| Option | Evidence |
|---|---|
| 1 image stays on `G:` | the disk ADR-0003's ext4 runs used; no move |
| 2 image moves to `A:` | HDD; ext4 on `A:` not measured |
| 3 `DS_AGENTS_HOME` on `G:` | NVMe; 743 GB free; backups on the same disk |

## Follow-ups
- Owner pick: done 2026-11-03, option 1.
- The option-1 doc edits under Consequences; the contract row `boot` in `docs/contracts/M0.md` section 9 stays as frozen, and
  `docs/notes/M0.md` records the deviation.
- ADR-0003's open follow-up (blob backup of `dsa_cas`) should target a disk other than the one holding the image.
