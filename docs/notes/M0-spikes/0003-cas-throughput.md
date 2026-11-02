# Spike 0003: CAS commit throughput, ext4 named volume vs NTFS bind mount
- **Question:** Should the content-addressed artifact store live on a Docker named volume (ext4 inside the WSL2 VM) or on an NTFS bind mount under `A:\DS_Agents`?
- **Method:** `python scripts/spikes/cas_throughput.py --json`. The NTFS target is a temp dir under `DS_AGENTS_HOME/runtime` (recorded as `ntfs_dir` in the JSON). One throw-away `python:3.12-slim` container per target; each commit is write + fsync + rename + sha256; median and nearest-rank p95. Host: Windows 11 build 10.0.26300, Docker Engine 29.9.2, WSL 3.0.3.0 (both runs). Two runs:
  - Reduced: 256 MB blob, 500 files, 3 repetitions, 2026-11-01, commit 963c423 (`git show 963c423:docs/notes/M0-spikes/0003-cas_throughput.json`).
  - Full contract size: 1 GB blob, 10 000 files, 1 repetition, 2026-11-02, commit b44cd00 (current file).
  - Confounder: the two runs differ in workload (1 GB vs 256 MB; 10 000 vs 500 files). Host load during the full run is an unmeasured observation (no committed log or JSON records it). The ratio is the signal, not the absolute numbers.
- **Measurements:**

  Full run, [0003-cas_throughput.json](0003-cas_throughput.json), commit b44cd00:

  | target | big blob MB/s | big s | small files/s | small s |
  |---|---|---|---|---|
  | ext4 named volume | 91.7 | 11.17 | 75.2 | 132.945 |
  | NTFS bind mount | 16.4 | 62.321 | 6.0 | 1659.06 |
  | ratio ext4 / NTFS | 5.6x (91.7 / 16.4) | 5.6x (62.321 / 11.17) | 12.5x (75.2 / 6.0) | 12.5x (1659.06 / 132.945) |

  One repetition, so median and p95 are the same value.

  Reduced run, commit 963c423:

  | target | big blob MB/s (median) | big s median / p95 | small files/s (median) | small s median / p95 |
  |---|---|---|---|---|
  | ext4 named volume | 331.7 | 0.772 / 0.883 | 354.4 | 1.411 / 1.459 |
  | NTFS bind mount | 42.9 | 5.966 / 6.081 | 12.5 | 39.855 / 39.99 |
  | ratio ext4 / NTFS | 7.7x (331.7 / 42.9) | | 28.4x (354.4 / 12.5) | |

- **Commit budget check:** CONSENSUS, `docs/TRD.md`, `docs/contracts/M0.md` and `docs/IMPLEMENTATION_PLAN.md` set no commit-time budget for CAS writes. Nothing to miss. The full-run ext4 figures are the baseline.
- **Acceptance:** PARTIAL: the contract-size workload ran, but 1 of 3 required repetitions (`docs/contracts/M0.md` section 9). No p95 for the full run. No threshold exists to meet. The NTFS small-file leg alone took 1659.06 s.
- **Decision:** Proposed: ext4 named volume, pending owner acceptance, see `docs/adr/0003-artifact-primary-copies.md`. Evidence so far: 5.6x faster for the blob, 12.5x for 10 000 small files in the full run; 7.7x and 28.4x in the reduced run (3 repetitions). Deliverables are published write-once to `A:\DS_Agents\workspace` (D4 default). This keeps the CONSENSUS D4 default.
- **Open:** owner re-runs at contract size with 3 repetitions; steps and decision rule are in the ADR Follow-ups. Blob backup of `dsa_cas` is not covered by the TRD (the nightly job writes a CAS manifest only).
