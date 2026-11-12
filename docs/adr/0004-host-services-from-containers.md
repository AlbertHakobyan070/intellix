# ADR-0004: Reaching host services from containers

| | |
|---|---|
| Status | Accepted by the owner (2026-11-02), after the decision rule below was met by the post-restart probe (commit 43c5a09) |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (host reach); TRD volume-subpath check |

## Context
Spike: `docs/notes/M0-spikes/0004-host-reach.md`. Data: `docs/notes/M0-spikes/0004-host_reach.json`
(commit 43c5a09), measured 2026-11-02T13:54:59+00:00 on network `dsagents_dsa_core`, after the owner reported adding
`host.docker.internal` to `security.allowed_hosts` in `A:\DS_Vault\DS Main Vault\rag_project\config.yaml` (not read
here) and restarted Noetrix. Volume-subpath probe:
`docs/notes/M0-spikes/volume_subpath.json` (commit 963c423).

| target | Host header | status | latency ms |
|---|---|---|---|
| noetrix | default (`host.docker.internal`) | 404 | 189.8 |
| argus | default | 200 | 366.1 |
| freellmapi | default | 200 | 45.3 |
| noetrix | 127.0.0.1:8051 | 404 | 24.9 |

Reading the Noetrix rows:
- Before the restart (commits 22bebf8 and 7f60852) the default Host got 400 from Noetrix's Host guard, while
  `Host: 127.0.0.1:8051` got 404. Now both get 404: the guard accepts `host.docker.internal`, and 404 means there is
  no route at `/` (the probe sends an unauthenticated `GET /`). The client uses Noetrix's API routes, not `/`.
- The guard behaviour (Noetrix `src/utils/http_guard.py`) comes from the brief and the measured statuses; Noetrix's
  source and `config.yaml` were not read.

Volume subpath: `volume_subpath.json` (commit 963c423; 2026-11-01T18:41:32+00:00) shows Docker Engine 29.9.2 and `subpath_supported: true`.

## Decision
- Containers reach Noetrix, ARGUS and FreeLLMAPI on the Windows host through `host.docker.internal`.
- Noetrix needs `host.docker.internal` in `security.allowed_hosts` (set by the owner in Noetrix's `config.yaml`, per
  the owner's report). Clients send the normal
  Host header; forging `Host: 127.0.0.1` is not used.
- The `volume-subpath` mount works on the measured Engine, so `dsa_projects` is mounted per project by subpath. The
  per-project-volume fallback is not needed.

The rule set before the probe, "Noetrix default-Host status is not 400 (a 404 is the expected result)", is met. The
owner accepted this ADR on 2026-11-02 (the M0 contract keeps an ADR `proposed` until the owner accepts).

No CONSENSUS decision changes.

## Consequences
- TRD: the volume-subpath item and the Noetrix re-measure are closed.
- Deployment note: any other hostname used to reach Noetrix (a VPS name, a second Docker host) must also be added to
  `security.allowed_hosts` in that `config.yaml`, and the Noetrix services restarted, or Noetrix answers 400.
- Latency here is one unauthenticated request per target, not a benchmark.

## Alternatives considered
| Option | Result |
|---|---|
| `host.docker.internal` + Noetrix `allowed_hosts` entry | chosen: all three services answer (measured above) |
| Send `Host: 127.0.0.1:8051` from the client | not rejected by the guard (404), but forges the Host header in every client; rejected |
| Published ports on a LAN IP | not measured; wider exposure |

## Follow-ups
- Consider making `host_reach.py` report a 400 from Noetrix as "Host rejected by allowed_hosts".
