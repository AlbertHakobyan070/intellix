# Spike 0003: CAS commit throughput, ext4 named volume vs NTFS bind mount
- **Question:** Should the content-addressed artifact store live on a Docker named volume (ext4 inside the WSL2 VM) or on an NTFS bind mount under `A:\DS_Agents`?
- **Method:** `python scripts/spikes/cas_throughput.py --json --reps 3 --big-mb 1024 --small 10000`. The NTFS target is a temp dir under `DS_AGENTS_HOME/runtime` (recorded as `ntfs_dir` in the JSON). One throw-away `python:3.12-slim` container per target; each commit is write + fsync + rename + sha256; median and nearest-rank p95. Host: Windows 11 build 10.0.26300, Docker Engine 29.9.2, WSL 3.0.3.0 (all runs). Three runs:
  - Contract size: 1 GB blob, 10 000 files, 3 repetitions, 2026-11-02T13:18:48Z, commit 6f07261 (current file).
  - Full size, 1 repetition, 2026-11-02, commit b44cd00 (`git show b44cd00:docs/notes/M0-spikes/0003-cas_throughput.json`).
  - Reduced: 256 MB blob, 500 files, 3 repetitions, 2026-11-01, commit 963c423 (`git show 963c423:docs/notes/M0-spikes/0003-cas_throughput.json`).
  - Confounder: host load during the runs is unmeasured (no committed log or JSON records it). The ratio is the signal, not the absolute numbers.
- **Measurements:**

  Contract-size run, [0003-cas_throughput.json](0003-cas_throughput.json), commit 6f07261:

  | target | big blob MB/s (median) | big s median / p95 | small files/s (median) | small s median / p95 |
  |---|---|---|---|---|
  | ext4 named volume | 140.8 | 7.271 / 10.203 | 58.2 | 171.949 / 225.6 |
  | NTFS bind mount | 20.5 | 49.993 / 53.819 | 9.4 | 1065.052 / 1068.521 |
  | ratio ext4 / NTFS | 6.9x (140.8 / 20.5) | | 6.2x (58.2 / 9.4) | |

  Full size, 1 repetition, commit b44cd00: ext4 91.7 MB/s and 75.2 files/s; NTFS 16.4 MB/s and 6.0 files/s (5.6x, 12.5x).

  Reduced run, commit 963c423: ext4 331.7 MB/s and 354.4 files/s; NTFS 42.9 MB/s and 12.5 files/s (7.7x, 28.4x).

- **Commit budget check:** CONSENSUS, `docs/TRD.md`, `docs/contracts/M0.md` and `docs/IMPLEMENTATION_PLAN.md` set no commit-time budget for CAS writes. Nothing to miss. The contract-size ext4 figures are the baseline.
- **Acceptance:** PASS: contract-size workload with the 3 repetitions `docs/contracts/M0.md` section 9 requires. No threshold exists to meet.
- **Decision:** Accepted by the owner (2026-11-02): ext4 named volume, see `docs/adr/0003-artifact-primary-copies.md`. 6.9x faster for the blob and 6.2x for 10 000 small files. Deliverables are published write-once to `A:\DS_Agents\workspace` (D4 default). This keeps the CONSENSUS D4 default.
- **Open:** blob backup of `dsa_cas` is not covered by the TRD (the nightly job writes a CAS manifest only).
