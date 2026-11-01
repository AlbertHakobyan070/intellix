# Spike 0005: SSE through a named Cloudflare tunnel into a Telegram WebView
- **Question:** Does a fetch-stream SSE feed (1 tick/s, 15 s heartbeat, Last-Event-ID resume) stay gapless through a named
  Cloudflare tunnel in the Telegram Mini App WebView on iOS, Android and Desktop, and does it recover after a server restart
  and after the app is backgrounded?
- **Method:** `prototypes/sse_tunnel/` (aiohttp 3.14, `web.StreamResponse` with `prepare()`/`write()`; verified against
  the installed 3.14.5 and exercised by the hermetic test `prototypes/sse_tunnel/tests/test_sse_tunnel.py`). Run per the
  README behind `cloudflare/cloudflared` with `DSA_CF_TUNNEL_TOKEN`, opened from the bot menu button with `#t=<token>`.
  >= 10 min per client, one background/foreground cycle, one server restart. Reports are in
  `prototypes/sse_tunnel/results/reports.jsonl`.
- **Measurements:** hermetic suite: 401 without token, gapless ids, heartbeat, resume inside the window, `event: reset`
  outside it, `/report` append - green. Live per-client table (to be filled by the owner from `reports.jsonl`):

  | Client | Duration (s) | Received | Gaps | Max gap (s) | Reconnects | Visibility changes | Reconnects after server restart |
  |---|---|---|---|---|---|---|---|
  | iOS | pending | pending | pending | pending | pending | pending | pending |
  | Android | pending | pending | pending | pending | pending | pending | pending |
  | Desktop | pending | pending | pending | pending | pending | pending | pending |

- **Decision:** open - pending the live run. Proposed threshold: gaps = 0 after resume and max_gap_s <= 20 on all three
  clients, and the page reconnects after a server restart (manual check).
