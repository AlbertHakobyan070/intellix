# ADR-0004: Reaching host services from containers

| | |
|---|---|
| Status | Proposed - pending owner (Noetrix after restart). Partly settled: ARGUS, FreeLLMAPI and volume-subpath are accepted. The Noetrix part is not. |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (host reach); TRD volume-subpath check |

## Context
Spike: `docs/notes/M0-spikes/0004-host-reach.md`. Data: `docs/notes/M0-spikes/0004-host_reach.json`
(commit 7f60852; an earlier run, 22bebf8, gave the same statuses), measured 2026-11-01T23:58:53+00:00 on network
`dsagents_dsa_core`. Volume-subpath probe: `docs/notes/M0-spikes/volume_subpath.json` (commit 963c423).

| target | Host header | status | latency ms |
|---|---|---|---|
| noetrix :8051 | default (`host.docker.internal`) | 400 | 117.1 |
| argus :8787 | default | 200 | 91.7 |
| freellmapi :3001 | default | 200 | 72.3 |
| noetrix :8051 | `127.0.0.1:8051` | 404 | 106.9 |

Reading the Noetrix rows:
- From the brief (not read from source by the writer): Noetrix's guard (`src/utils/http_guard.py`) compares the Host
  name, without the port, against the loopback names plus `security.allowed_hosts`, and answers 400 for any other name.
- 404 with `Host: 127.0.0.1:8051` suggests the Host was accepted and there is no route at `/`.
- So the 400 with the default Host is most likely the guard, not a network fault. The container does get an HTTP answer
  from Noetrix.

Owner's report (not verified: `config.yaml` was not read): the owner added `host.docker.internal` to
`security.allowed_hosts` in `A:\DS_Vault\DS Main Vault\rag_project\config.yaml`. Noetrix had not been restarted when the
last probe ran, so the 400 is expected. No committed measurement shows it fixed.

Volume subpath: `volume_subpath.json` (commit 963c423; 2026-11-01T18:41:32+00:00) shows Docker Engine 29.9.2 and `subpath_supported: true`.

## Decision
Accepted now:
- Containers reach ARGUS and FreeLLMAPI through `host.docker.internal` (HTTP 200, 0004-host_reach.json, 7f60852).
- The `volume-subpath` mount works on the measured Engine, so `dsa_projects` is mounted per project by subpath. The
  per-project-volume fallback is not needed.

Pending (Proposed):
- Containers reach Noetrix through `host.docker.internal`, which needs `host.docker.internal` in
  `security.allowed_hosts`. The only committed Noetrix measurement with the default Host is 400.

No CONSENSUS decision changes.

## Consequences
- TRD: the volume-subpath item is closed. The Noetrix re-measure stays open, which matches the TRD as it stands.
- Deployment note: any other hostname used to reach Noetrix must also be added to `security.allowed_hosts`.
- Until the owner verification below passes, Noetrix reach from containers is not measured.

## Pending owner verification
Run in this order. Windows PowerShell or any shell.

1. Restart both Noetrix services so they re-read `config.yaml`.
2. Make sure the stack network exists. Once `DSA_PG_ADMIN_PASSWORD` is set in `.env`:
   `docker compose up -d` (from `A:\DS_Agents\app`).
3. From `A:\DS_Agents\app`:
   `uv run python scripts/spikes/host_reach.py --json`
   The script rewrites `docs/notes/M0-spikes/0004-host_reach.json` with all four rows and a new `measured_at`.
4. Commit that rewritten `0004-host_reach.json`. Then update both tables, the `measured_at` and the commit hash in this
   ADR and in the spike report from it. Do not edit single rows by hand.

Decision rule:
- Noetrix default-Host status is not 400 (a 404 is the expected result): set this ADR to Accepted.
- Still 400: check that the edit is in the `config.yaml` Noetrix actually loads, and that both services restarted. If it
  stays 400 after that, reopen this ADR and escalate to `adr-panel`.
- Connection failure: Noetrix is not running; start it and repeat.

## Alternatives considered
| Option | Result |
|---|---|
| `host.docker.internal` + Noetrix `allowed_hosts` entry | ARGUS and FreeLLMAPI 200 (measured); Noetrix answers with 400 (default Host) vs 404 (`127.0.0.1:8051`), consistent with a Host guard; not yet measured as fixed |
| Send `Host: 127.0.0.1:8051` from the client | 404 measured (Host not rejected), but forges the Host header in every client; rejected as a workaround |
| Published ports on a LAN IP | Not measured; wider exposure |

## Follow-ups
- Owner verification above.
- Consider guarding the Noetrix probe in `host_reach.py` so that 400 is reported as "Host rejected by allowed_hosts".
