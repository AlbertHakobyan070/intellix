# Spike 0006: WSL2 VM memory footprint
- **Question:** How much memory does the WSL2 VM use idle, with `postgres`, and with Noetrix running, to size `.wslconfig` and decide what may run alongside?
- **Method:** `python scripts/spikes/wsl_memory.py --state idle|postgres|noetrix --json` (reads `wsl -e free -m` used MB and the Windows `vmmem*` working set; one JSON entry per state). Host: Windows 11 build 10.0.26300, Docker Engine 29.9.2, WSL 3.0.3.0. Only the idle state was measured so far; the other two need the services started first.
- **Measurements:** [0006-wsl_memory.json](0006-wsl_memory.json)

  | state | free -m used MB | vmmem MB |
  |---|---|---|
  | idle | 995 | 3552.8 |
  | postgres | not measured | not measured |
  | noetrix | not measured | not measured |

- **Acceptance:** OPEN: postgres and noetrix states not measured (needs `DSA_PG_ADMIN_PASSWORD` in `.env`, then `docker compose up -d postgres`, and Noetrix running).
- **Decision:** open. Idle shows `vmmem` (about 3.5 GB) far above the guest's used memory (about 1 GB), so the VM caches reclaimable memory; cap it in `.wslconfig` once the postgres and Noetrix states are measured. Run the two missing states and decide the cap from them.
