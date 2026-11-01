# Spike 0004: reaching host services from containers
- **Question:** Can containers on `dsa_core` reach Noetrix (:8051), ARGUS (:8787) and FreeLLMAPI (:3001) on the Windows host through `host.docker.internal`, and how does Noetrix `allowed_hosts` behave?
- **Method:** `python scripts/spikes/host_reach.py --json`. A `python:3.12-slim` container joins `dsagents_dsa_core` (the script fails with a "run `docker compose up -d` first" error if that network is missing; no fallback network) and issues unauthenticated `GET /`; only status and latency are recorded. Noetrix is also probed with `Host: 127.0.0.1:8051`. Host: Windows 11 build 10.0.26300, Docker Engine 29.9.2. Volume-subpath probe: see [volume_subpath.json](volume_subpath.json) (Docker Engine 29.9.2; `volume-subpath` mount worked).
- **Measurements:** [0004-host_reach.json](0004-host_reach.json)

  | target | Host header | status | latency ms |
  |---|---|---|---|
  | noetrix | default | URLError (connection failed) | 60.1 |
  | argus | default | 200 | 139.5 |
  | freellmapi | default | 200 | 45.4 |
  | noetrix | 127.0.0.1:8051 | URLError (connection failed) | 27.1 |

- **Acceptance:** OPEN: the committed run used a temporary bridge (old script) and Noetrix was down; re-run after `docker compose up -d` with Noetrix running.
- **Decision:** `host.docker.internal` works for ARGUS and FreeLLMAPI (HTTP 200). Noetrix was not running during the measurement, so its reachability and `allowed_hosts` behaviour are open: start Noetrix, re-run `host_reach.py --json`, and add `host.docker.internal` to its `security.allowed_hosts` if the default-Host probe is rejected while the `127.0.0.1` probe is not. Until then: open → re-measure (no adr-panel needed unless Noetrix rejects both).
