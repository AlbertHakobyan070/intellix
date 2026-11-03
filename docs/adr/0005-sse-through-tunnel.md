# ADR-0005: SSE through the Cloudflare tunnel in mobile WebViews

| | |
|---|---|
| Status | Proposed - pending owner |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (SSE through the tunnel) |

## Context
Spike: `docs/notes/M0-spikes/0005-sse-tunnel.md`; prototype `prototypes/sse_tunnel/`. The hermetic suite
(`prototypes/sse_tunnel/tests`) exists. The live run needs the owner (Cloudflare login, tunnel token, three clients). On
2026-11-03 the Android part ran (the owner's Samsung S25 Ultra, Telegram Android); its data is
`prototypes/sse_tunnel/results/reports.jsonl`. iOS and Desktop are not run, so the question is not settled.

The server now treats a `/stream` with no `Last-Event-ID` as id 0 (contract section 10): it replays from n=1 if the latest
tick is within the replay window (3600 ticks), otherwise it sends `event: reset` and goes live. An earlier version started a
fresh stream at the current tick, which made `test_gapless_ids_and_headers` flaky (one failure seen before the fix). That
test is now deterministic.

The review fixes changed the prototype. The client now has a stall watchdog (30 s with no bytes aborts and counts a
reconnect), treats 401 as terminal, and counts a `reset` event as a gap. The server caps `/report` (2 KiB body, 2000 lines,
429 after) and `/stream` (8 open). The token travels only in the URL fragment and the Bearer header. There is no server-side
`initData` check; the spike is owner-only and the token is rotated afterwards.

## Decision
Undecided: Android is in and passes; iOS and Desktop are still to run. Decision rule to apply to `reports.jsonl`:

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
If no iOS device is available, the owner decides whether to accept the transport with iOS on the declared polling fallback.

### Evidence so far: Android (2026-11-03)
The owner's Samsung S25 Ultra, Telegram Android, through the named tunnel `ds-agents`. Data: the `android` lines of
`prototypes/sse_tunnel/results/reports.jsonl` (times UTC, from `received_at`). Method and the full reading are in the spike report.

| Rule | Reading | Result |
|---|---|---|
| 1 | last report before the restart (01:01:55Z): gaps 0, received 2637, reconnects 0 | pass |
| 2 | hidden-switch report (00:59:52Z, `visibility_changes` 1, after 978.651 s in the foreground): max_gap_s 1.525; no report before the restart is above 1.629 | pass |
| 3 | report after the restart (01:02:55Z): gaps 0 -> 1, reconnects 0 -> 4, max_gap_s 18.33; ticks continue (received 2680, then 2740 at 01:03:55Z and 2800 at 01:04:55Z) | pass |

Limits of this evidence:
- The file holds three page instances (`duration_s` restarts twice). After each switch-away the page came back as a new
  instance, 14.2 s and 2.4 s later, and replayed from n=1 with no `reset`. So rule 1's `gaps` 0 after the background cycle
  shows a reopened page catching up inside the replay window, not one page instance resuming its stream. The in-window
  `Last-Event-ID` resume was not exercised live (hermetic tests only).
- Android only: iOS and Desktop WebViews may behave differently.

## Consequences
The Mini App live feed (M7) keeps SSE with Last-Event-ID resume as designed; the transport is confirmed on Android only
(2026-11-03) and unconfirmed on iOS and Desktop until measured.

## Alternatives considered
| Option | Result |
|---|---|
| fetch-stream SSE with resume | hermetic pass: `uv run pytest -q prototypes/sse_tunnel` run three times on 2026-11-02, 35 passed each time (uncommitted working tree on top of 9a8f753; it is committed right after this workflow). Live: Android passes rules 1-3 (2026-11-03, `prototypes/sse_tunnel/results/reports.jsonl`); iOS and Desktop unmeasured |
| Polling | not measured; declared fallback |

## Follow-ups
`docs/contracts/M0.md` section 11 requires each ADR to cite a results file. This ADR now cites
`prototypes/sse_tunnel/results/reports.jsonl` (the Android lines; later runs append to the same file). The lead commits the
file.

Done for Android on 2026-11-03: the tunnel, server, owner-only menu button, the restart and the token rotation (steps 1-3
and the rotation in step 5) by the supervising Claude session; step 4 on the owner's phone. Still to run, with steps 2-5
again (the tunnel exists; use a new token): Telegram Desktop (about 15 min), and iOS if a device exists. If no iOS device
is available, the owner decides whether to accept the transport with iOS on the declared polling fallback.

Owner steps (full commands in the spike report):
1. Create a named Cloudflare tunnel; set `DSA_CF_TUNNEL_TOKEN`; route its hostname to `http://localhost:8795`.
2. Set `DSA_SSE_SPIKE_TOKEN`, start the server, start `cloudflared`.
3. Set the menu button for the owner's chat only, with URL `https://<hostname>/#t=<DSA_SSE_SPIKE_TOKEN>`.
4. Run >= 10 min on each of iOS, Android and Desktop; background once; restart the server once with all three clients open, and record the reconnect result for each.
   Open all three clients within an hour of starting the server (see rule 1).
   Read `max_gap_s` for rule 2 from the first report where `visibility_changes` is 1, taken per page instance (a new page
   instance restarts the counters), from the instance that had run >= 10 min. Read `gaps` for rule 1 from the last
   report before the restart.
5. Copy the rows from `prototypes/sse_tunnel/results/reports.jsonl` into the table, commit, set this ADR to Accepted or
   open the fallback. Then rotate `DSA_SSE_SPIKE_TOKEN`.
