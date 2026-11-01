# ADR-0002: Boot mode, Docker Desktop vs WSL2 Docker Engine

| | |
|---|---|
| Status | Proposed |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (boot mode) |

## Context
Spike: `docs/notes/M0-spikes/0002-boot.md`. The result file `0002-boot.json` does not exist: the two reboots (one per mode)
were not done. Only the host facts are recorded (Docker Engine 29.9.2, WSL 3.0.3.0, Windows 11 build 10.0.26300).

## Decision
Undecided; no boot mode is chosen. The spike's rule: the faster mode to `postgres` healthy wins unless within 10 s, then
Docker Desktop (tooling). It needs the owner to run `scripts/spikes/boot.py --mode ... --json` after a reboot in each mode.

## Consequences
Unattended-start wiring (autostart task, service dependencies) cannot be finalized. Escalate to `adr-panel` only if
unattended start fails in either mode.

## Alternatives considered
| Option | Result |
|---|---|
| Docker Desktop, data under `A:\DS_Agents\runtime\docker-data` | not measured |
| WSL2 Docker Engine distro | not measured |

## Follow-ups
Owner performs two reboots; record `0002-boot.json`; update this ADR.
