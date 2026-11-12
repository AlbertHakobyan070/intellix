# SSE tunnel spike (M0-6)

Checks that Server-Sent Events survive a **named** Cloudflare tunnel and a Telegram WebView (quick tunnels buffer SSE).

## Run

```bash
export DSA_SSE_SPIKE_TOKEN=<random string>
(cd prototypes && uv run python -m sse_tunnel.app)   # 127.0.0.1:8795
TUNNEL_TOKEN="$DSA_CF_TUNNEL_TOKEN" docker run --rm --network host -e TUNNEL_TOKEN cloudflare/cloudflared:<pinned-tag> tunnel --no-autoupdate run
```

`DSA_CF_TUNNEL_TOKEN` is the token of a named tunnel whose public hostname routes to `http://localhost:8795`
(Docker Desktop on Windows: use `http://host.docker.internal:8795` as the service URL and drop `--network host`).
Neither token is logged or committed. The tunnel token goes in via a value-less `-e TUNNEL_TOKEN` (the value is never in any argv, so it stays out of
`docker ps --no-trunc` and host `ps`; `docker inspect` still shows it in `Config.Env`); pick a released cloudflared tag from Docker Hub for `<pinned-tag>` (not `latest`).

## Open from Telegram

Use the Bot API `setChatMenuButton` with `chat_id` = the owner's chat only (BotFather's `/setmenubutton` is global: every
user of the bot would be handed the token). Menu button URL `https://<hostname>/#t=<DSA_SSE_SPIKE_TOKEN>` (the fragment is
never sent to a server; the page reads it, strips it from the address bar, and sends it as a Bearer header).

Decision (finding 23): no server-side `initData` validation; this is an owner-only spike, so the token is scoped by the
per-chat button and **rotated after the spike** (change the env var, restart). The server caps abuse: `/report` bodies
are limited to 2 KiB, at most 2000 report lines are accepted (429 after), and at most 8 concurrent `/stream`s.

## Results

The page counts ticks, gaps and reconnects, and posts a report every 60 s and on every `visibilitychange`; the server
appends to `results/reports.jsonl`. Run on iOS, Android and Desktop for >= 10 min each, background the app once, and
restart the server once to check reconnect. The page shows `unauthorized` on a 401 (no retry), `reconnecting` while it
recovers (a connection with no bytes, heartbeats included, for 30 s is aborted and counted), and `report_fail` counts
reports that did not reach the server. Record the outcome in `docs/notes/M0-spikes/0005-sse-tunnel.md`.
