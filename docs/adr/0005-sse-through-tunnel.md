# ADR-0005: SSE through the Cloudflare tunnel in mobile WebViews

| | |
|---|---|
| Status | Proposed |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (SSE through the tunnel) |

## Context
Spike: `docs/notes/M0-spikes/0005-sse-tunnel.md`; prototype `prototypes/sse_tunnel/`. Only the hermetic suite ran (green:
401 without token, gapless ids, heartbeat, resume, `event: reset` outside the window). The live iOS, Android and Desktop
table is all "pending"; `prototypes/sse_tunnel/results/reports.jsonl` does not exist.

## Decision
Undecided. Proposed threshold for the live run: 0 gaps after resume, max gap <= 20 s on all three clients, and reconnect
after a server restart. If a client fails, the Mini App falls back to polling with a declared degradation (event + banner), never silently.

## Consequences
The Mini App live feed (M7) keeps SSE with Last-Event-ID resume as designed; the transport is unconfirmed until measured.

## Alternatives considered
| Option | Result |
|---|---|
| fetch-stream SSE with resume | hermetic pass; live unmeasured |
| Polling | not measured; declared fallback |

## Follow-ups
Owner runs the prototype behind the named tunnel on three clients and fills the table.
