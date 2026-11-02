# Spike 0004: reaching host services from containers
- **Question:** Can containers on `dsa_core` reach Noetrix (:8051), ARGUS (:8787) and FreeLLMAPI (:3001) on the Windows host through `host.docker.internal`, and how does Noetrix `allowed_hosts` behave?
- **Method:** `uv run python scripts/spikes/host_reach.py --json`. A `python:3.12-slim` container joins `dsagents_dsa_core` (the script fails with a "run `docker compose up -d` first" error if that network is missing; no fallback network) and issues unauthenticated `GET /`; only status and latency are recorded. Noetrix is also probed with `Host: 127.0.0.1:8051`. Host: Windows 11 build 10.0.26300, Docker Engine 29.9.2.
- **Measurements:** [0004-host_reach.json](0004-host_reach.json), commit 7f60852 (an earlier run, 22bebf8, gave the same statuses), measured 2026-11-01T23:58:53+00:00. Volume-subpath probe: [volume_subpath.json](volume_subpath.json) (commit 963c423; Engine 29.9.2, `subpath_supported: true`).

  | target | Host header | status | latency ms |
  |---|---|---|---|
  | noetrix | default (`host.docker.internal`) | 400 | 117.1 |
  | argus | default | 200 | 91.7 |
  | freellmapi | default | 200 | 72.3 |
  | noetrix | 127.0.0.1:8051 | 404 | 106.9 |

- **Reading:** From the brief (the guard source was not read by the writer): Noetrix's guard (`src/utils/http_guard.py`) compares the Host name without port against loopback names plus `security.allowed_hosts` and answers 400 otherwise. The 404 with `127.0.0.1:8051` suggests the Host was accepted (no route at `/`). The 400 with the default Host is therefore most likely the guard, not a network failure.
- **State:** Owner's report (`config.yaml` not read by the writer): `host.docker.internal` was added to `security.allowed_hosts` in `A:\DS_Vault\DS Main Vault\rag_project\config.yaml`. Noetrix had not been restarted when this probe ran, so the 400 is expected. It is not measured as fixed.
- **Acceptance:** ARGUS and FreeLLMAPI: passed (HTTP 200 on `dsagents_dsa_core`). Noetrix: pending one owner verification. Restart both Noetrix services, then from `A:\DS_Agents\app` run `uv run python scripts/spikes/host_reach.py --json` (needs `docker compose up -d` once `DSA_PG_ADMIN_PASSWORD` is in `.env`). The script rewrites `0004-host_reach.json` with all four rows; commit it and update the table, `measured_at` and commit hash from it. Expect Noetrix default Host not 400 (404 is expected). Still 400 after a confirmed restart: reopen ADR-0004 and use `adr-panel`.
- **Decision:** [ADR-0004](../../adr/0004-host-services-from-containers.md), Proposed - pending owner. Accepted for ARGUS, FreeLLMAPI (`host.docker.internal`) and volume-subpath. The Noetrix part (needs `host.docker.internal` in `security.allowed_hosts`) stays pending until the post-restart probe is committed.
