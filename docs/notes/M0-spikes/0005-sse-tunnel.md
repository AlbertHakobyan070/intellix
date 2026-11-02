# Spike 0005: SSE through a named Cloudflare tunnel into a Telegram WebView
- **Question:** Does a fetch-stream SSE feed (1 tick/s, 15 s heartbeat, Last-Event-ID resume) stay gapless through a named
  Cloudflare tunnel in the Telegram Mini App WebView on iOS, Android and Desktop, and does it recover after a server restart
  and after the app is backgrounded?
- **Method:** `prototypes/sse_tunnel/` (aiohttp `web.StreamResponse` with `prepare()`/`write()`, exercised by the hermetic
  test `prototypes/sse_tunnel/tests/test_sse_tunnel.py`). Run per the README behind `cloudflare/cloudflared` with a named
  tunnel, opened from the bot menu button with `#t=<token>`. >= 10 min per client, one background/foreground cycle, one
  server restart.
- **Status:** hermetic only (`uv run pytest -q prototypes/sse_tunnel`: 35 passed in each of three runs on 2026-11-02,
  uncommitted working tree on top of 9a8f753). No measurement JSON is committed; the live table below is empty.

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
| iOS | pending | pending | pending | pending | pending | pending | pending |
| Android | pending | pending | pending | pending | pending | pending | pending |
| Desktop | pending | pending | pending | pending | pending | pending | pending |

## Decision
Open - pending the live run. Rule (unchanged from the proposed threshold; the README defines no different one): on all three
clients `gaps` = 0 and `max_gap_s` <= 20 in the last report before the restart (max gap read before the background cycle),
and the page reconnects after the server restart with `gaps` rising by exactly 1 from the `reset`. Otherwise that client
falls back to polling with a declared degradation. See `docs/adr/0005-sse-through-tunnel.md`.
