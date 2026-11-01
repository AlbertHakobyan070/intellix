# ADR-0004: Reaching host services from containers

| | |
|---|---|
| Status | Proposed |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (host reach); TRD volume-subpath check |

## Context
Spike: `docs/notes/M0-spikes/0004-host-reach.md`, data `docs/notes/M0-spikes/0004-host_reach.json`;
volume-subpath probe `docs/notes/M0-spikes/volume_subpath.json`.

| target | Host header | status |
|---|---|---|
| noetrix :8051 | default and 127.0.0.1:8051 | connection failed (Noetrix was not running) |
| argus :8787 | default | 200 |
| freellmapi :3001 | default | 200 |

The run used a temporary bridge network, not `dsa_core`. `volume_subpath.json`: Docker Engine 29.9.2, `subpath_supported: true`.

## Decision
Containers reach ARGUS and FreeLLMAPI through `host.docker.internal` (proven). Noetrix is **undecided**: re-run
`host_reach.py --json` on `dsa_core` with Noetrix running; if the default-Host probe is rejected while `127.0.0.1` is
not, add `host.docker.internal` to Noetrix `security.allowed_hosts`. The `volume-subpath` mount works (Engine >= 26), so
`dsa_projects` is mounted per project by subpath and the per-project-volume fallback is not needed.

## Consequences
TRD: the volume-subpath item is closed; Noetrix reach stays open. Escalate to `adr-panel` only if Noetrix rejects both Host headers.

## Alternatives considered
| Option | Result |
|---|---|
| `host.docker.internal` | works for 2 of 3 targets |
| Published ports on a LAN IP | not measured; wider exposure |

## Follow-ups
Re-measure with Noetrix running on `dsa_core`.
