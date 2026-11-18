# ADR-0005: SSE through the Cloudflare tunnel in mobile WebViews

| | |
|---|---|
| Status | **Accepted 2026-11-05** for Android and Desktop (with Desktop's limits); on iOS the Mini App polls, with a named degradation and a banner. The owner chose this over an iOS test (DECISIONS L-59) |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (SSE through the tunnel) |

## Context
Spike: `docs/notes/M0-spikes/0005-sse-tunnel.md`; prototype `prototypes/sse_tunnel/`. The hermetic suite
(`prototypes/sse_tunnel/tests`) exists. The live run needs the owner (Cloudflare login, tunnel token, three clients). On
2026-11-03 the Android part ran (the owner's Samsung S25 Ultra, Telegram Android); its data is
`prototypes/sse_tunnel/results/reports.jsonl`. The same day the lead ran Telegram Desktop (Windows 11) on the PC. iOS is
not run, so the question is not settled.

The server now treats a `/stream` with no `Last-Event-ID` as id 0 (contract section 10): it replays from n=1 if the latest
tick is within the replay window (3600 ticks), otherwise it sends `event: reset` and goes live. An earlier version started a
fresh stream at the current tick, which made `test_gapless_ids_and_headers` flaky (one failure seen before the fix). That
test is now deterministic.

The review fixes changed the prototype. The client now has a stall watchdog (30 s with no bytes aborts and counts a
reconnect), treats 401 as terminal, and counts a `reset` event as a gap. The server caps `/report` (2 KiB body, 2000 lines,
429 after) and `/stream` (8 open). The token travels only in the URL fragment and the Bearer header. There is no server-side
`initData` check; the spike is owner-only and the token is rotated afterwards.

## Decision
Undecided. Android passes. Desktop passes rules 1 and 3, with rule 2 read at the switch-away point (see its evidence). iOS
is still to run. Decision rule to apply to `reports.jsonl`:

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
  `Last-Event-ID` resume was not exercised live on Android (hermetic tests only). The Desktop run exercised it live.

### Evidence: Desktop (2026-11-03)
Telegram Desktop on Windows 11, driven by the lead session in the bot's chat only, through the same named tunnel. Data: the
`desktop` lines of `reports.jsonl` (lines 43-114, one page instance). The method and the full reading are in the spike report.

| Rule | Reading | Result |
|---|---|---|
| 1 | last report before the restart (15:58:53Z): gaps 0, received 5768, after 26 reconnects in that one page instance | pass |
| 2 | no hidden-switch report exists on Desktop. Read at the last report before the switch-away was tried (15:03:53Z, 899.994 s in the foreground, 0 reconnects): max_gap_s 1.113 | pass, with the limits below |
| 3 | report after the restart (16:00:53Z): gaps 0 -> 1, reconnects 26 -> 31; ticks then arrive at 60 a minute with no further reconnects (5924, 5984, 6044) | pass |

Limits of this evidence:
- Desktop's Mini App window cannot be hidden: it has no minimise control and ignores Win+Down, and it stays on screen when
  the main window is minimised. It never fires `visibilitychange`, so the client cannot rely on that event there.
- From 15:11:53Z, with the page still visible, stalls of up to 38.122 s and 26 reconnects occurred while the PC was at its
  commit limit (`docs/notes/DECISIONS.md` L-15 has the earlier incident; commit was 41-42 of 48 GB, and the supervising
  session stalled). The cause is not proven. `gaps` stayed 0, so every one of these was a live `Last-Event-ID` resume
  without loss, but rule 2's 20 s would not hold under that load.
- iOS is not measured.

## Consequences
The Mini App live feed (M7) keeps SSE with Last-Event-ID resume as designed. The transport is confirmed on Android and,
with the limits above, on Desktop (2026-11-03); it is unconfirmed on iOS until measured. M7a must not depend on
`visibilitychange` on Desktop. The stall timer and resume carry the feed there, as the Desktop run shows.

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
and the rotation in step 5) by the supervising Claude session; step 4 on the owner's phone. Done for Telegram Desktop on
2026-11-03 by the lead session, with a new token, about 75 min. Still to run, with steps 2-5 again: iOS, if a device
exists. If no iOS device is available, the owner decides whether to accept the transport with iOS on the declared polling
fallback.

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

## Amendment (2026-11-18, M7 freeze)
Adopted by the lead on 2026-11-17 (`docs/contracts/M7.md` section 16.22, on finding F21 and ruling LR5) and appended with the
commit that freezes that contract. It amends one phrase of the Decision. No CONSENSUS decision changes (M7 section 17).

### What changes
The Decision says: "If any client fails, the Mini App uses polling on that client with a declared degradation (event +
banner), never silently." For the console's live channel, the "event" of that sentence is not a row in a run's event log.
The record of a polling client is a counter in the `api` service's heartbeat, `live_polling:<reason>`, with `<reason>` one
of `ios`, `quick_tunnel` and `failures` (M7-D12; M7 sections 2.7 and 5.5):

- every polling request carries `poll=<reason>`, on each polling route (a run's events, Home and the studio), and adds 1 to
  that counter; any other value is refused with 400 (M7 section 5.2);
- the api's own health item names each non-zero counter on Home and in `/api/ops` (M7 section 3.3), so the owner sees the
  degradation outside the view that degraded;
- the view that degraded shows the banner, with the texts of M7 section 5.5.

The counters restart from 0 with the api, and its heartbeat says since when. The client asserts them, so they record a named
degradation and are not an audit (M7 section 2.7).

### Why
- A client's transport state belongs to no run, and `core.events.run_id` is NOT NULL (`0001_core_tables.sql:88`): there is
  no run whose log such an event could join.
- The `api` service is the internet-facing role. Its grants allow inserts on `commands` and `sessions` only, and M7 adds no
  event kind and appends no event (M7-D26). An event written for a client state would widen that role's rights.
- A banner alone is seen only in the view that degraded. The counter named by the health item is the record outside it,
  which is the condition under which the lead adopted this amendment (LR5; M7 section 16.22).

### What stays
- The transport: SSE with `Last-Event-ID` resume, as the Consequences say, and the three acceptance rules with their
  evidence.
- The Status line: on iOS the Mini App polls "with a named degradation and a banner". That line already asks for no event.
- "Never silently": each polling mode keeps its name, its banner and a server-side record the owner can see. Only the place
  of the record changes, from the event log to the api's heartbeat.
- The client rules: the stall watchdog and 401 as terminal (the Context), and no reliance on `visibilitychange` on Desktop
  (the Consequences).
- Nothing else changes: this amendment covers the live channel's client state only, and every other degradation keeps the
  record its own decision gives it. `live_offline`, the client's state after three failed polls, is shown by the
  Connection panel and is recorded on the client only (M7 section 5.5).
