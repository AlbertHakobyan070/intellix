# Spike 0003: CAS commit throughput, ext4 named volume vs NTFS bind mount
- **Question:** Should the content-addressed artifact store live on a Docker named volume (ext4 inside the WSL2 VM) or on an NTFS bind mount under `A:\DS_Agents`?
- **Method:** `python scripts/spikes/cas_throughput.py --json --reps 3 --big-mb 256 --small 500`. The NTFS target is a temp dir under `DS_AGENTS_HOME/runtime` (recorded as `ntfs_dir` in the JSON). One throw-away `python:3.12-slim` container per target; each commit is write + fsync + rename + sha256; 3 repetitions, median and nearest-rank p95. Host: Windows 11 build 10.0.26300, Docker Engine 29.9.2, WSL 3.0.3.0. The full contract workload (1 GB, 10 000 files) did not finish in 35 minutes on the NTFS bind mount, so the recorded run is reduced to 256 MB and 500 files; the ratio is what matters.
- **Measurements:** [0003-cas_throughput.json](0003-cas_throughput.json)

  | target | big blob MB/s (median) | big s median / p95 | small files/s (median) | small s median / p95 |
  |---|---|---|---|---|
  | ext4 named volume | 331.7 | 0.772 / 0.883 | 354.4 | 1.411 / 1.459 |
  | NTFS bind mount | 42.9 | 5.966 / 6.081 | 12.5 | 39.855 / 39.99 |

- **Acceptance:** OPEN: the contract size (1 GB, 10 000 files) has not been run on the ext4 volume; the table is the reduced run, regenerated with the committed script (`--json` output).
- **Decision:** the CAS lives on an ext4 named volume. It is about 7.7x faster for large blobs and about 28x faster for small files; the NTFS bind mount did not complete the 10 000-file workload in 35 minutes. Keep NTFS only for owner-visible exports (copy out on demand). Re-run the full-size workload on the ext4 volume once to confirm it meets the commit budget.
