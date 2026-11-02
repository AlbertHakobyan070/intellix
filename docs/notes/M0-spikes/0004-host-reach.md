# Spike 0004: reaching host services from containers
- **Question:** Can containers on `dsa_core` reach Noetrix (:8051), ARGUS (:8787) and FreeLLMAPI (:3001) on the Windows host through `host.docker.internal`, and how does Noetrix `allowed_hosts` behave?
- **Method:** `uv run python scripts/spikes/host_reach.py --json`. A `python:3.12-slim` container joins `dsagents_dsa_core` (the script fails with a "run `docker compose up -d` first" error if that network is missing; no fallback network) and issues unauthenticated `GET /`; only status and latency are recorded. Noetrix is also probed with `Host: 127.0.0.1:8051`. Host: Windows 11 build 10.0.26300, Docker Engine 29.9.2.
- **Measurements:** [0004-host_reach.json](0004-host_reach.json), commit 43c5a09, measured 2026-11-02T13:54:59+00:00, after the owner reported adding `host.docker.internal` to `security.allowed_hosts` in `A:\DS_Vault\DS Main Vault\rag_project\config.yaml` (not read by the writer) and restarted Noetrix. Volume-subpath probe: [volume_subpath.json](volume_subpath.json) (commit 963c423; Engine 29.9.2, `subpath_supported: true`).

  | target | Host header | status | latency ms |
  |---|---|---|---|
  | noetrix | default (`host.docker.internal`) | 404 | 189.8 |
  | argus | default | 200 | 366.1 |
  | freellmapi | default | 200 | 45.3 |
  | noetrix | 127.0.0.1:8051 | 404 | 24.9 |

  Before the restart (commits 22bebf8 and 7f60852) the Noetrix default-Host row was 400; the other rows had the same statuses.

- **Reading:** From the brief (the guard source was not read by the writer): Noetrix's guard (`src/utils/http_guard.py`) compares the Host name without port against loopback names plus `security.allowed_hosts` and answers 400 otherwise. Both Noetrix rows now return 404 (no route at `/`), so the guard accepts `host.docker.internal`.
- **Acceptance:** PASS: all three host services answer from `dsagents_dsa_core`; Noetrix default Host is not 400.
- **Decision:** [ADR-0004](../../adr/0004-host-services-from-containers.md), Accepted by the owner (2026-11-02): `host.docker.internal` for Noetrix, ARGUS and FreeLLMAPI (Noetrix with the `allowed_hosts` entry); volume-subpath mounts.
