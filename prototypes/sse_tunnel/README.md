# SSE tunnel spike (M0-6)

Checks that Server-Sent Events survive a **named** Cloudflare tunnel and a Telegram WebView (quick tunnels buffer SSE).

## Run

```bash
export DSA_SSE_SPIKE_TOKEN=<random string>
(cd prototypes && uv run python -m sse_tunnel.app)   # 127.0.0.1:8795
docker run --rm --network host cloudflare/cloudflared:latest tunnel --no-autoupdate run --token "$DSA_CF_TUNNEL_TOKEN"
```

`DSA_CF_TUNNEL_TOKEN` is the token of a named tunnel whose public hostname routes to `http://localhost:8795`
(Docker Desktop on Windows: use `http://host.docker.internal:8795` as the service URL and drop `--network host`).
Neither token is logged or committed.

## Open from Telegram

BotFather -> `/setmenubutton` -> your bot -> URL `https://<hostname>/#t=<DSA_SSE_SPIKE_TOKEN>` (the fragment is never
sent to a server; the page reads it, strips it from the address bar, and sends it as a Bearer header).

## Results

The page counts ticks, gaps and reconnects, and posts a report every 60 s and on every `visibilitychange`; the server
appends to `results/reports.jsonl`. Run on iOS, Android and Desktop for >= 10 min each, background the app once, and
restart the server once to check reconnect. Record the outcome in `docs/notes/M0-spikes/0005-sse-tunnel.md`.
