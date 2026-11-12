# Spike 0005: SSE through a named Cloudflare tunnel into a Telegram WebView
- **Question:** Does a fetch-stream SSE feed (1 tick/s, 15 s heartbeat, Last-Event-ID resume) stay gapless through a named
  Cloudflare tunnel in the Telegram Mini App WebView on iOS, Android and Desktop, and does it recover after a server restart
  and after the app is backgrounded?
- **Method:** `prototypes/sse_tunnel/` (aiohttp `web.StreamResponse` with `prepare()`/`write()`, exercised by the hermetic
  test `prototypes/sse_tunnel/tests/test_sse_tunnel.py`). Run per the README behind `cloudflare/cloudflared` with a named
  tunnel, opened from the bot menu button with `#t=<token>`. >= 10 min per client, one background/foreground cycle, one
  server restart.
- **Status:** hermetic suite green (`uv run pytest -q prototypes/sse_tunnel`: 35 passed in each of three runs on 2026-11-02,
  uncommitted working tree on top of 9a8f753). Live: the Android run of 2026-11-03 (the owner's Samsung S25 Ultra, Telegram
  Android) passes rules 1-3; its data is `prototypes/sse_tunnel/results/reports.jsonl` (the lead commits the file). iOS and
  Desktop are not run.

## What the page counts (current code)
- `received`: tick events. `gaps`: a tick id that is not last+1, plus every `event: reset`. `max_gap_s`: longest time between
  two ticks (so a backgrounded period raises it). `reconnects`: stream ends, errors and 30 s stalls.
- `unauthorized` on a 401 stops the retries. `report_fail` counts reports that did not reach the server.
- The page posts a report every 60 s and on every `visibilitychange`. The server appends one line per report.
- A fresh stream (no `Last-Event-ID`) is id 0: the server replays from n=1 if the latest tick is within the 3600-tick window,
  else it sends `event: reset` and goes live. Open the clients within an hour of the server start, or the first load
  counts one gap.
- Server restart: the tick clock restarts, so the resumed id is outside the replay window, the server sends `event: reset`,
  and `gaps` and `resets` each rise by 1. This is expected.

## Owner steps
Bash (Git Bash) shown; replace the `<...>` values. Do not paste tokens into files that are committed.

1. Cloudflare: Zero Trust dashboard -> Networks -> Tunnels -> Create a tunnel (cloudflared). Copy the tunnel token. Under
   Public Hostname, add a hostname with service `http://localhost:8795`. On Docker Desktop for Windows use
   `http://host.docker.internal:8795` instead and drop `--network host` below.
2. Environment (same shell for the next two commands):
   ```bash
   export DSA_SSE_SPIKE_TOKEN="$(uv run python -c 'import secrets; print(secrets.token_urlsafe(32))')"
   export DSA_CF_TUNNEL_TOKEN=<tunnel token from step 1>
   ```
3. Server, from `A:/DS_Agents/app` (listens on 127.0.0.1:8795):
   ```bash
   (cd prototypes && uv run python -m sse_tunnel.app)
   ```
4. Tunnel, in a second terminal with the same variables. Pick a released tag from Docker Hub for `<pinned-tag>`, not `latest`:
   ```bash
   TUNNEL_TOKEN="$DSA_CF_TUNNEL_TOKEN" docker run --rm --network host -e TUNNEL_TOKEN cloudflare/cloudflared:<pinned-tag> tunnel --no-autoupdate run
   ```
   Check: `curl https://<hostname>/healthz` returns `{"ok": true}`.
5. Menu button for the owner's chat only (not BotFather `/setmenubutton`, which is global). `BOT_TOKEN` is the bot's token,
   set in the shell from your secret store:
   ```bash
   curl -s "https://api.telegram.org/bot${BOT_TOKEN}/setChatMenuButton" -H 'Content-Type: application/json' \
     -d "{\"chat_id\": <owner chat id>, \"menu_button\": {\"type\": \"web_app\", \"text\": \"SSE\", \"web_app\": {\"url\": \"https://<hostname>/#t=${DSA_SSE_SPIKE_TOKEN}\"}}}"
   ```
6. On each client (iOS, Android, Telegram Desktop) open the chat with the bot and tap the menu button. The page shows
   `received=... gaps=... max_gap_s=... reconnects=...`. If it says `unauthorized`, the token in the URL is wrong; redo step 5.
7. Per client: leave it open and in the foreground >= 10 min. Then background the app (switch away) for about 1 minute and
   return. Note `max_gap_s` and `gaps` just before this step (a report is posted on the switch).
8. Do the single restart with all three clients open at once (the cap of 8 streams allows it): stop the server (Ctrl+C),
   wait about 10 s, start it again (step 3). Watch each page: it shows `reconnecting`, then ticks resume. Record yes/no
   for each of iOS, Android and Desktop. (If you cannot have all three open, restart once per client instead.)
9. Read the results: `prototypes/sse_tunnel/results/reports.jsonl` (one JSON line per report with `client`, `duration_s`,
   `received`, `gaps`, `max_gap_s`, `reconnects`, `visibility_changes`, `received_at`). For each client:
   - Take `max_gap_s` (rule 2 only) from the first report line where `visibility_changes` is 1 (the
     hidden-switch report, before the background period is counted). Do not take it from later lines: the next 60 s report
     and the last line before the restart include the backgrounded gap (about 60 s) and would fail the 20 s rule for no
     real reason.
   - Take the other columns (duration, received, gaps for rule 1, reconnects, visibility changes) from the last line
     before the restart.
   - Add the post-restart line in the notes.
10. Rotate: change `DSA_SSE_SPIKE_TOKEN`, restart, or stop the server and tunnel. Commit the JSONL file.

## Measurements
| Client | Duration (s) | Received | Gaps | Max gap (s) | Reconnects | Visibility changes | Reconnects after server restart |
|---|---|---|---|---|---|---|---|
| iOS | not run | not run | not run | not run | not run | not run | not run |
| Android | 120.001 | 2637 | 0 | 1.525 | 0 | 0 | yes: gaps 0 -> 1, reconnects 0 -> 4, ticks resumed |
| Desktop | 4199.937 | 5768 | 0 | 1.113 (see the Desktop row notes) | 26 | 0 | yes: gaps 0 -> 1, reconnects 26 -> 31, ticks resumed |

Android row, read by the step-9 rules (data: `prototypes/sse_tunnel/results/reports.jsonl`; times are UTC, from `received_at`):
- Max gap (rule 2) is 1.525 s, from the report at 00:59:52Z: the first with `visibility_changes` 1 after 978.651 s in the
  foreground (received 2515, gaps 0, reconnects 0).
- The other columns come from the last report before the restart, at 01:01:55Z. They belong to the page instance that was
  open at the restart, which is a new instance (see "Page instances"), so its `duration_s` is 120.001 and its
  `visibility_changes` is 0. Its own `max_gap_s` is 1.551.
- After the restart, at 01:02:55Z: gaps 1, max_gap_s 18.33, reconnects 4, received 2680. Ticks continue: 2740 at 01:03:55Z
  and 2800 at 01:04:55Z, the last report in the file.
- Reading convention: a new page instance restarts every counter, so "the first report where `visibility_changes` is 1" is
  taken per page instance, from the instance that had run >= 10 min. The instance before it has its own
  `visibility_changes` 1 report at 24.589 s (max_gap_s 1.139), too early to count. No report before the restart has a
  `max_gap_s` above 1.629, so rule 2 passes under either reading.
- Rules 1-3 pass on Android. Desktop: see below. iOS is not run.

Desktop row, read by the step-9 rules (the `desktop` lines, 43-114 of `reports.jsonl`, one page instance: first report
14:49:53Z at `duration_s` 60.004, last 16:03:53Z at 4499.939):
- The page was first opened at about 14:39Z (it showed received 1012). That load posted no report, and the instance in the
  file started at 14:48:53Z; why the first one was replaced is not known.
- Foreground: 0 reconnects through 15:09:53Z (1259.98 s). `max_gap_s` was 1.113 at 15:03:53Z (899.994 s, received 2468),
  the last report before the switch-away was tried, and 4.336 at 15:09:53Z.
- Switch-away (step 7) cannot be done as written on Desktop. The Mini App window has no minimise control and ignores
  Win+Down. It stays on screen when Telegram's main window is minimised, and being covered by another window does not hide
  the page. `visibility_changes` stays 0 in every line, so there is no hidden-switch report. Rule 2 is read at 15:03:53Z
  instead: 1.113.
- From 15:11:53Z, with the page still visible, `max_gap_s` reached 38.065 and reconnects rose to 6, then to 26 by
  15:58:53Z, the last report before the restart. That stretch coincides with the PC at its commit limit: commit was 41-42 of
  48 GB, and the supervising session stalled for about 40 minutes. The cause is not proven. `gaps` stayed 0 throughout, so
  the in-window `Last-Event-ID` resume, which the Android run never exercised live, worked live on all 26 reconnects.
- Restart (step 8) at 15:59:49Z, Desktop alone: at 16:00:53Z gaps 1 and reconnects 31. Ticks then arrive at 60 a minute
  with no further reconnects (5924, 5984 and 6044 at 16:01:53Z, 16:02:53Z and 16:03:53Z).
- Rules 1 and 3 pass on Desktop. Rule 2 passes at the switch-away point, but stalls of up to 38 s occurred later, while
  visible, under the PC's load.

## Android run (2026-11-03)
**Method.**
- A supervising Claude session ran the PC side. It generated `DSA_SSE_SPIKE_TOKEN` in memory only (never in `.env` or any
  log), started the server, and set the owner-only menu button with `setChatMenuButton` and the owner's `chat_id`. At the
  end it reset the button, which rotated the token (step 10), and stopped the server and the connector
  (`docs/notes/DECISIONS.md` L-09).
- Connector: `cloudflare/cloudflared:2026.10.1@sha256:a15a3b50b8dabd57ac2090e9484c0247dba9dfa1f0df4d298d4317f9d69eb2d5`,
  named tunnel `ds-agents`, hostname `dsa-sse.<owner-domain>` -> `http://host.docker.internal:8795`, run without
  `--network host` (the Docker Desktop variant of step 1). Edge PoPs evn01 and vie06, over QUIC.
- Checked while writing this note: every figure that comes from `reports.jsonl`, against the file; and the connector
  image, which is present on the PC with that digest and whose binary prints
  `cloudflared version 2026.10.1 (built 2026-10-15-17:21 UTC)`. Taken from the supervisor's record, not checkable from
  the repository: the token handling, the menu-button calls, the PoPs, QUIC, the restart time and the outage length. The
  pin, the tunnel and the method are also logged in `docs/notes/DECISIONS.md` (L-02 to L-04). The file records only
  `client` = `android`; the phone model is the owner's word.

**Page instances.** `duration_s` restarts twice in the file, so the Android client had three page instances:

| Instance | Lines | First load to last report | Last `duration_s` | Last `received` | Last `visibility_changes` |
|---|---|---|---|---|---|
| 1 | 1-20 | 00:26:13 - 00:43:19 | 1026.05 | 1522 | 3 |
| 2 | 21-37 | 00:43:34 - 00:59:52 | 978.651 | 2515 | 1 |
| 3 | 38-42 | 00:59:55 - 01:04:55 | 300.001 | 2800 | 0 |

- Instances 1 and 2 each end with a report posted on a `visibilitychange` (visibility changes 3 and 1). A new instance
  started 14.2 s and 2.4 s later, with every counter restarted. In every report before the restart `received_at` minus
  `received` stays within 1 s, i.e. `received` counts the ticks since the server started: each new instance replayed from
  n=1 and got no `event: reset`. The server had been up about 8 minutes at the first load and about 42 minutes at the
  last, inside the 3600-tick replay window.
- Instance 1 also saw two visibility changes 28.056 s apart (at 24.589 s and 52.645 s) and kept receiving: 520 -> 548
  ticks, `max_gap_s` unchanged at 1.139.
- What this shows: `gaps` 0 after the switch-away comes from a new page replaying from n=1, not from one page instance
  resuming its stream with `Last-Event-ID`. The in-window resume path was not exercised live: no reconnect happened
  before the restart, and the reconnects after it carried an id beyond the new server's clock, so they got
  `event: reset`. That path is covered by the hermetic tests only.

**Restart.**
- The lead triggered the restart at about 01:02:35Z. The supervisor stopped the server with `TerminateProcess` and a 10 s
  wait (step 8 says Ctrl+C) and started it again; it was down 15 s.
- The page recovered on its own (`visibility_changes` stayed 0). The report at 01:02:55Z has gaps 0 -> 1 (the server's
  `event: reset`; rule 3 expects exactly 1), reconnects 0 -> 4 and max_gap_s 18.33. That is the longest tick-to-tick time of
  the run and fits the outage plus the page's 1, 2, 4, 8 s retry backoff; rule 2 does not apply to it.
- `received` rose by 43 in the 60 s that held the outage (60 would be no loss), then by 60 per minute: 2740 at 01:03:55Z,
  2800 at 01:04:55Z.

## Desktop run (2026-11-03)
**Method.**
- The lead session drove Telegram Desktop (Windows 11) through computer use. The owner allowed this for the bot's chat only;
  the owner's other chats were not opened or read.
- The supervisor and the connector pin were as in the Android run. The tunnel and hostname were the same, and the token was
  new, generated in memory. At the end the button was reset, the server stopped and the connector removed. The owner
  approved accepting Telegram's Mini Apps terms dialog, which Desktop showed at the first launch.
- A `tg://resolve` deep link opened the chat, but also an unregistered-protocol "Open with" prompt. The lead ended that one
  stray `OpenWith.exe` process, without choosing an app.
- Step 7 could not hide the page (Desktop row notes). Step 8 restarted the server with only Desktop open (the supervisor's
  `restart.flag`).
- Checked against `reports.jsonl`: every Desktop figure above. Taken from the session's record: the open, close and
  minimise attempts and the times of the switch-away tries.

## Decision
Open. Android passes rules 1-3 and Desktop passes rules 1 and 3, with rule 2 read at the switch-away point (Measurements,
2026-11-03). iOS is not run, so ADR-0005 stays Proposed - pending owner. Rule (unchanged from the proposed threshold; the README defines no different one): on all three
clients `gaps` = 0 and `max_gap_s` <= 20 in the last report before the restart (max gap read before the background cycle),
and the page reconnects after the server restart with `gaps` rising by exactly 1 from the `reset`. Otherwise that client
falls back to polling with a declared degradation. If no iOS device is available, the owner decides whether to accept the
transport with iOS on the declared polling fallback. See `docs/adr/0005-sse-through-tunnel.md`.
