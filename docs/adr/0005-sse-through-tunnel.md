# ADR-0005: SSE through the Cloudflare tunnel in mobile WebViews

| | |
|---|---|
| Status | Proposed - pending owner |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (SSE through the tunnel) |

## Context
Spike: `docs/notes/M0-spikes/0005-sse-tunnel.md`; prototype `prototypes/sse_tunnel/`. Only the hermetic suite
(`prototypes/sse_tunnel/tests`) exists. There is no committed measurement JSON for this spike:
`prototypes/sse_tunnel/results/reports.jsonl` does not exist. The live run needs the owner (Cloudflare login, tunnel token,
three clients), so the question is not settled.

The server now treats a `/stream` with no `Last-Event-ID` as id 0 (contract section 10): it replays from n=1 if the latest
tick is within the replay window (3600 ticks), otherwise it sends `event: reset` and goes live. An earlier version started a
fresh stream at the current tick, which made `test_gapless_ids_and_headers` flaky (one failure seen before the fix). That
test is now deterministic.

The review fixes changed the prototype. The client now has a stall watchdog (30 s with no bytes aborts and counts a
reconnect), treats 401 as terminal, and counts a `reset` event as a gap. The server caps `/report` (2 KiB body, 2000 lines,
429 after) and `/stream` (8 open). The token travels only in the URL fragment and the Bearer header. There is no server-side
`initData` check; the spike is owner-only and the token is rotated afterwards.

## Decision
Undecided. Decision rule to apply to the owner's `reports.jsonl`:

The transport is accepted when, on iOS, Android and Desktop:
1. `gaps` is 0 in the last report taken before the server restart, including after the background/foreground cycle. This holds
   only if the first page load happens within 3600 s of the server start. A later first load gets a `reset` and `gaps` = 1
   from the start; if that happens, restart the server and reopen the clients;
2. `max_gap_s` <= 20 in the last report taken before the background cycle (the client measures time between ticks, so a
   backgrounded period legitimately raises it later; record it, do not count it against the rule);
3. after the server restart the page reconnects on its own, `gaps` rises by exactly 1 (the server's `event: reset`; the
   restart resets the tick clock, so this is expected), and ticks keep arriving.

If any client fails, the Mini App uses polling on that client with a declared degradation (event + banner), never silently.
If the evidence argues for changing the CONSENSUS transport choice, that is a follow-up ADR.

## Consequences
The Mini App live feed (M7) keeps SSE with Last-Event-ID resume as designed; the transport is unconfirmed until measured.

## Alternatives considered
| Option | Result |
|---|---|
| fetch-stream SSE with resume | hermetic pass: `uv run pytest -q prototypes/sse_tunnel` run three times on 2026-11-02, 35 passed each time (uncommitted working tree on top of 9a8f753; it is committed right after this workflow). Live unmeasured |
| Polling | not measured; declared fallback |

## Follow-ups
Outstanding: `docs/contracts/M0.md` section 11 requires each ADR to cite a results file. This ADR cites none until
`prototypes/sse_tunnel/results/reports.jsonl` is committed.

Owner steps (full commands in the spike report):
1. Create a named Cloudflare tunnel; set `DSA_CF_TUNNEL_TOKEN`; route its hostname to `http://localhost:8795`.
2. Set `DSA_SSE_SPIKE_TOKEN`, start the server, start `cloudflared`.
3. Set the menu button for the owner's chat only, with URL `https://<hostname>/#t=<DSA_SSE_SPIKE_TOKEN>`.
4. Run >= 10 min on each of iOS, Android and Desktop; background once; restart the server once with all three clients open, and record the reconnect result for each.
   Open all three clients within an hour of starting the server (see rule 1).
   Read `max_gap_s` for rule 2 from the first report where `visibility_changes` is 1. Read `gaps` for rule 1 from the last
   report before the restart.
5. Copy the rows from `prototypes/sse_tunnel/results/reports.jsonl` into the table, commit, set this ADR to Accepted or
   open the fallback. Then rotate `DSA_SSE_SPIKE_TOKEN`.
