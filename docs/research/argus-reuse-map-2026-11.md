# ARGUS reuse map for DS Agents (snapshot 2026-11-03)

> Research note, read 2026-11-03. Source: `AlbertHakobyan070/argus-research-bot`, branch `main`, HEAD `44f7076`
> (2026-10-29), read file by file through the GitHub contents API, pinned to that commit. No local clone was found:
> `docs/ARGUS_INTEGRATION.md`, `docs/TELEGRAM_PC_LINK.md` and `docs/notes/M0-spikes/0004-host-reach.md` name none, and
> the two paths that ARGUS's own notes hint at (`A:/Hermes-Agents/argus`, `A:/Hermes Agents/argus`) do not exist.
> Read-only: nothing in ARGUS was changed. Its `.env` and `.env.example` were not read.
>
> Evidence is `path:line`. ARGUS paths are at `44f7076`; a path under `src/argus/` drops that prefix
> (`webapp/server.py` is `src/argus/webapp/server.py`), and `static/` is `src/argus/webapp/static/`. DS Agents paths are
> at `0903c23` on `milestone/M0`. Two commits landed during the survey (`bcc0202`, the ADR-0005 Desktop run, and
> `0903c23`), and the line numbers here are from the later one. "ADR-0005" is `docs/adr/0005-sse-through-tunnel.md`;
> "the spike" is `prototypes/sse_tunnel/`. "Not found" means absent from the files read; §6 lists what was not read.

## 1. Summary

- **Live updates.** The ARGUS console polls JSON: `GET /api/runs/{id}/events?after=<seq>` every 2 s while a drive is
  in flight, served from an in-memory ring buffer. It has no SSE, EventSource, WebSocket or long poll. It has no
  automatic reconnect, no request timeout and no visibility or platform handling, and no run in a real Telegram client
  is recorded. For M7-3 it supplies the polling fallback's cursor and loop. It has nothing for the Desktop stall: the
  spike is already ahead of it on reconnect, stall detection and resume.
- **Auth and bot wiring.** The `initData` check, its error codes, the refusal logging, the CSP and security headers and
  the per-chat menu button port almost verbatim (M7-1, M7-7). ARGUS has no session token. It sends `initData` on every
  call with a 1 h maximum age, so a console left open for an hour fails with `expired`. Telegram Desktop's Mini App
  window stays open (the spike's single Desktop page instance ran about 4,500 s), so the 12 h session token that the TRD
  plans is new code that the Desktop case needs.
- **Elsewhere.** Worth copying: `progress.edit_text` and the card loop's rules (M2-2); the UTF-16 length, cut and escape
  helpers (M2-2); the bot-token log redactor and its tests (M2-1); the SSRF-guarded fetch chain (M6-4); the console
  shell, run view, engines view, vendored kit and theme scripts (M7-4, M7-5); the chunked uploader (M7-6, which still
  needs resume); the "down" and "back up" DMs (M2-6). ARGUS has no outbox, idempotent send, Bot API rate limiter,
  heartbeats, doctor, Compose file, named-tunnel configuration or sandbox. M4a has nothing to reuse.
- **Two cautions.** `bot/common.py` `_safe_send` sends again after any exception, timeouts included, so a message
  that Telegram accepted before the timeout goes out twice. Do not carry it into the outbox. The GitHub API reports the
  repository as public (`visibility: public`), not private as the brief says.

## 2. Live updates in the console (question 1)

### 2.1 What ARGUS does

- **Transport.** Nothing is pushed. The bus's contract: readers poll `since()`, the Telegram card every 3 s and the
  console every 2 s (`bot/progress.py:1-8`). The design says "no long-poll" (`docs/argus-v4-design.md:313`). The route
  `GET /api/runs/{id}/events?after=N` returns `{events, last_seq}` (`webapp/api.py:324-329`, `535`).
- **Server buffer.** `RunEventBus` (`bot/progress.py:69-101`) keeps a per-run `seq`, a ring of 500 events (line 24),
  `since(run_id, after, limit=200)` (85) and `last_seq` (89), and drops a run's buffer 1 h after `finish()` (25,
  92-101). The bus is a module global (`bot/runs.py:66`): a restart empties it and `seq` starts again at 1.
- **Client loop.** `static/views/run.js`: `POLL_MS = 2000` and `GRACE_TICKS = 3` (lines 9-10); one chain at a time
  (31-36, 57-59); pages read until `last_seq` (38-50); the run snapshot re-read when a stage ends or a gate appears
  (52-74); the last 500 events kept (12, 48). It polls only while the run is in flight, between steps, or during the
  grace ticks after an action (35).
- **Failure and reconnect.** Nothing automatic. A failed tick shows the problem panel and stops polling; the top bar's
  refresh button starts it again (`run.js:75-77`; `static/app.js:123`; `docs/v4-notes/wp-e2.md:201`). A network failure
  becomes `ApiError(0, "network")`, whose message says the tunnel may have restarted and the console should be reopened
  from the menu button (`static/api.js:13-16`, `26-28`, `38`).
- **Stalls and timeouts.** None. `fetch` runs without a timeout or an `AbortController` (`api.js:23-28`). While a
  request hangs, `ticking` stays true and nothing else is scheduled (`run.js:33`, `58-59`, `78-79`).
- **Resume.** Only inside one process and one page, which keeps `lastSeq`. After a bot restart `seq` restarts at 1, and
  with the default quick tunnel the hostname changes as well (`webapp/tunnel.py:9-11`), so the page has to be reopened.
  There is no counterpart of `Last-Event-ID` or of the spike's `event: reset`.
- **Visibility and platforms.** Not found: no `visibilitychange`, `pageshow`, `pagehide`, or Telegram
  `activated`/`deactivated` handler in `static/`. The only client-version branch is `isVersionAtLeast("6.9")` before the
  header and background colours are set (`app.js:40-43`); the only Telegram event used is `themeChanged`
  (`app.js:121`). `frame-ancestors` admits `web.telegram.org` (`webapp/server.py:36`), and the signed download route
  sends a CORS header for `WebApp.downloadFile` on Telegram Web (`webapp/media_api.py:471-472`).
- **Caching.** Every response gets `Cache-Control: no-cache` unless its handler set one, so that a WebView never runs a
  stale `app.js` after an update (`server.py:42-46`).
- **Host and tunnel.** The console binds `127.0.0.1` on `ARGUS_WEBAPP_PORT`, default 8787 (`server.py:32`, `103`;
  `config.py:62-63`). Its public URL is `ARGUS_WEBAPP_PUBLIC_URL` when that is set; otherwise a cloudflared quick tunnel
  that the bot supervises (`ARGUS_WEBAPP_TUNNEL=quick`, the default), or none (`server.py:158-187`). The supervisor
  takes the `*.trycloudflare.com` URL from stderr within 60 s and restarts cloudflared with a backoff from 1 s to 5 min,
  reset after 60 s of stable running (`tunnel.py:28-33`, `76-160`). No code or document in the repository mentions a
  named tunnel. The `argus` named tunnel exists in the owner's Cloudflare account (`docs/notes/M0.md:205`;
  `docs/notes/DECISIONS.md:22`, L-03) and would reach ARGUS through `ARGUS_WEBAPP_PUBLIC_URL`; which mode the running
  bot uses is set in its `.env`, which was not read.
- **Tests and notes.** Hermetic: `test_events_since` (`tests/test_webapp_api.py:151`) and the bus and card tests
  (`tests/test_progress_bus.py:40-214`). In a browser: Playwright on Edge at 390 px against `tests/webapp_fakes.py`; the
  newest timeline row changes within 4.5 s, and aborting `…/events` shows the Connection panel with no further request
  within 4.5 s (`docs/v4-notes/wp-e2.md:304-316`, `352`). Those scripts were kept in a session scratch folder, not in the
  repository (`wp-e2.md:276`). No note, test or known issue about Telegram Desktop, iOS or Android WebViews was found in
  `README.md`, `handoff.md`, `docs/argus-v4-design.md`, `docs/how-it-works.md`, `docs/help.md`, the v4 notes read, the
  three `tonight/` handoffs read, the tests fetched or the console's JavaScript. `tonight/HANDOFF-2026-07-09-DESKTOP.md`
  is about a Windows desktop shortcut that starts the bot, and is marked historical (line 1).

### 2.2 ARGUS against the spike and ADR-0005

| Aspect | ARGUS console | The spike | DS plan |
|---|---|---|---|
| Transport | JSON polling every 2 s, only while a drive runs (`run.js:9`, `31-36`) | fetch-stream SSE read through a `ReadableStream` (`static/stream.js:22-27`; `static/state.js:36-48`) | SSE `GET /api/runs/:id/stream`, with polling `…/events?after=&limit=` as the fallback (`docs/TRD.md:1273-1274`) |
| Cursor | per-run `seq`, pages of up to 200 read until `last_seq` (`progress.py:85-90`; `run.js:38-50`) | `id: n` and `Last-Event-ID` (`app.py:68-82`) | `id: <seq>` (`TRD.md:1289`) |
| Server buffer | in memory, 500 events per run, kept 1 h after the drive ends (`progress.py:24-25`, `69-101`) | ticks derived from the clock, 3,600-tick replay window (`app.py:61-62`, `74-77`) | `core.events` with `NOTIFY run_events` (`TRD.md:1167`) |
| Server restart | not handled: `seq` restarts at 1, the quick-tunnel URL changes, the page must be reopened (`runs.py:66`; `api.js:13`) | `event: reset`, counted as one gap (`app.py:77`; `state.js:7-9`) | as the spike (ADR-0005 rule 3, lines 26-39) |
| Reconnect | none: a failed tick stops polling until the owner taps refresh (`run.js:75-77`) | automatic, backoff 1, 2, 4, 8 s; 401 is terminal (`stream.js:16-34`, `23`) | polling every 2 s after 3 failed reconnects, or behind a quick tunnel (`TRD.md:1295`) |
| Stall or timeout | none: a hung `fetch` holds the chain (`api.js:25`; `run.js:58-59`) | 30 s without a byte aborts and reconnects (`stream.js:6`; `state.js:34-48`) | `: hb` every 15 s; the server ends the stream after 30 min (`TRD.md:1290`, `1293`) |
| Visibility | not used | counted and reported only (`stream.js:47`) | M7a must not depend on `visibilitychange` on Desktop (ADR-0005:70-71, 80) |
| Auth on the live channel | `tma <initData>` on every poll (`api.js:20`) | the spike's Bearer token, taken from the URL fragment (`stream.js:3-4`, `20`) | a Bearer session token, because `EventSource` cannot send `Authorization` (`TRD.md:1267`, `1294`) |
| Cache headers | `no-cache` on every response (`server.py:42-46`) | `no-cache` on `/stream` only (`app.py:64-65`) | `no-cache` on the stream (`TRD.md:1288`) |
| Client evidence | hermetic tests and headless Edge only | Android and Desktop, live (ADR-0005:43-77; `results/reports.jsonl`) | iOS still open (ADR-0005:78-81) |

### 2.3 What this means for DS Agents

- ARGUS offers nothing for the Desktop stall. Its server runs on the same PC, so polling would meet the same load (an
  inference; ARGUS has no measurement of it), and its client would wait on a hung request and then stop at the first
  failure. The spike's stall timer and `Last-Event-ID` resume carried the Desktop run without loss: 26 reconnects before
  the restart with `gaps` 0 (ADR-0005:59-77, rule 1 at line 65).
- The spike's own Desktop data (`prototypes/sse_tunnel/results/reports.jsonl`, lines 43-114, one page instance):
  `visibility_changes` stays 0; `max_gap_s` jumps to 38.065 at 15:11:53Z and ends at 38.122; reconnects reach 26 before
  the restart and 31 after it; `gaps` becomes 1 only at 16:00:53Z, after the restart. Telegram's own `isActive` field
  and `activated`/`deactivated` events (Bot API 8.0, core.telegram.org/bots/webapps, read 2026-11-03) are defined by
  minimising and switching tabs. Neither repository uses them, and Desktop's Mini App window cannot be minimised
  (ADR-0005:70-71), so whether they fire there is open (§6).
- For the polling fallback (M7-3), take ARGUS's cursor and loop: `after` and `last_seq` with read-until-caught-up paging
  (`run.js:38-50`), one chain at a time (`run.js:31-36`, `57-59`), and cleanup when the view changes
  (`app.js:76-102`). Add what ARGUS lacks: a per-request timeout, automatic retry with backoff, and the declared
  degradation with an event and a banner (ADR-0005:39).
- Take `Cache-Control: no-cache` for `index.html` and the JavaScript (`server.py:42-46`).
- Do not send `initData` on the live channel. Its `auth_date` is fixed when Telegram opens the page, ARGUS refuses
  `initData` older than 3,600 s (`webapp/auth.py:58-59`; `server.py:38`, `99`), and the console then shows "Session
  expired — reopen from the menu button" (`app.js:53-63`). The spike's Desktop page instance stayed open about 4,500 s
  (`reports.jsonl` line 114). A stream that reconnects after the first hour must present the 12 h session token
  (`TRD.md:1232`, `1267`), and the `expired` screen is still needed after 12 h.

## 3. Mini App auth and bot wiring (question 2)

| Item | ARGUS | DS plan | Port note |
|---|---|---|---|
| `initData` check | HMAC-SHA256 with secret = HMAC-SHA256(`"WebAppData"`, bot token); data-check string = the sorted `k=v` pairs except `hash`; constant-time compare (`webapp/auth.py:34-51`) | the same recipe, with the secret pre-derived as `DSA_INITDATA_KEY` so that `api` never holds the bot token (`TRD.md:44`, `1232`) | copy; `_hash` takes the derived secret instead of the token |
| Maximum age | `ARGUS_WEBAPP_INITDATA_MAX_AGE_S`, default 3,600 s (`server.py:38`, `99`; `auth.py:58-59`) | 3,600 s (`TRD.md:1232`) | same |
| One user | `user.id` must equal the allowed id, else `wrong_user` with 403; the other refusals are 401 (`auth.py:23-25`, `60-61`) | one user (`TRD.md:1232`) | same |
| Session | none: `initData` on every `/api/*` call (`api.py:133-152`; `static/api.js:20`) | `POST /api/session` returns an opaque 12 h token, stored hashed in `core.sessions`, revocable by `/logout`, sent as Bearer (`TRD.md:1232`, `1267`) | new code. `docs/MINIAPP_APP_FLOW.md` F1 (lines 73-79) still shows `tma` on `GET /api/me` and no session step |
| Errors | `{error: {code, message}}`; auth codes `missing_field`, `hash_mismatch`, `expired`, `wrong_user` with owner-facing messages; driver outcomes map to 404 and 409 (`auth.py:14`; `api.py:61`, `69-74`, `86-88`, `111-130`) | the same shape with more codes (`TRD.md:1263`) | copy and extend |
| Refusal logging | the reason code and the names of the fields present, plain names only, capped; never a value, the header or the token; the source IP is not trusted, since tunnel traffic arrives from loopback (`api.py:94-101`, `133-150`) | no secret in any log (`CLAUDE.md`) | copy, with `tests/test_webapp_auth.py:86-145` |
| Client side | `initData` from `Telegram.WebApp.initData`, else from the fragment's `tgWebAppData`; kept in memory only; the fragment is removed from the address bar (`static/auth.js:1-24`) | F1 (`MINIAPP_APP_FLOW.md:66-82`) | copy; keep the session token in memory too |
| Menu button | per chat: `set_chat_menu_button(chat_id=<allowed id>, MenuButtonWebApp("Argus", WebAppInfo(url)))` on every new public URL; a failure is logged, DM'd once and shown in `/status` (`server.py:87-121`) | the gateway sets it at start and re-sets it when the URL changes (`TRD.md:1315`; `TELEGRAM_PC_LINK.md:111`; `MINIAPP_APP_FLOW.md:12`) | copy into `gateway/menu.py` (M7-7) |
| Deep links | none per message: quick-tunnel hostnames rotate, so the menu button is the only entry point (`docs/argus-v4-design.md:320`) | "Open in console" `web_app` buttons on cards (`MINIAPP_APP_FLOW.md:13`; `TRD.md:1307`) | safe only on the named tunnel; option A, the quick tunnel (`TELEGRAM_PC_LINK.md:121`), needs ARGUS's rule |
| Bot allow-list | `_allowed`: an unset id allows nobody (`bot/common.py:187-191`); checked inside each handler; strangers' text is ignored and their button taps answered "Unauthorized." (`bot/app.py:64-65`, `80-82`); only `message` and `callback_query` updates are polled (`app.py:442`) | updates from others are dropped and logged by id; group and channel membership is left on `my_chat_member` (`TRD.md:1231`, `1302`) | pattern only: one pre-filter instead of a check in each handler; `my_chat_member` and leaving groups are not in ARGUS |
| CSP and headers | `default-src 'self'; script-src 'self' https://telegram.org; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'self' https://web.telegram.org https://*.telegram.org`, plus `nosniff`, `Referrer-Policy: no-referrer` and a default `no-cache` (`server.py:34-46`) | the same CSP without `font-src` and without `'self'` in `frame-ancestors`; no other header listed (`TRD.md:1233`) | copy ARGUS's header set; the TRD can list the two extra headers |
| Telegram SDK | `https://telegram.org/js/telegram-web-app.js`, unversioned, without SRI (`static/index.html:18`) | `script-src` admits telegram.org (`TRD.md:1233`) | neither repository decides whether to pin it |
| Static files | `show_index=False`, `follow_symlinks=False`; no access log (`server.py:63-64`, `101`) | M7-1 | copy |
| Dev mode | `scripts/webapp_dev_url.py` signs `user` and `auth_date` with the bot token and prints a `127.0.0.1` URL with the `initData` in the fragment (`webapp_dev_url.py:1-11`, `42-46`) | dev mode signs a local `initData` (`MINIAPP_APP_FLOW.md:15`) | sign with `DSA_INITDATA_KEY`: the derived secret is all that signing needs |
| Service token (A1-A3) | not present: the auth middleware accepts `tma` only (`api.py:142-146`); `ARGUS_LINK_TOKEN`, `Bearer`, `notify_chat`, `auto_approve_plan`, `auto_send_report` and `external_ref` occur nowhere in `src/` | planned (`docs/ARGUS_INTEGRATION.md:26-28`; `docs/IMPLEMENTATION_PLAN.md:292`) | M6-6 starts from nothing; `origin` already exists (`origin="webapp"`, `api.py:384`) |

## 4. Other ARGUS code by track (question 3)

### M2a (M2-1, M2-3, M2-6, then M2-2)

- **Gateway and long polling.** `bot/app.py:335-364` builds the python-telegram-bot application with long timeouts read
  from `ARGUS_TG_*` variables (`bot/common.py:358-363`), because PTB's defaults broke file delivery (`app.py:339-346`).
  It calls `run_polling(allowed_updates=["message", "callback_query"])` with PTB's default poll timeout (`app.py:442`).
  A 409 Conflict is logged as a warning that names the duplicate poller (`app.py:128-143`). The start and stop hooks
  keep a failing `post_stop` from skipping `post_shutdown` (`app.py:39-56`; `_post_stop` at 300, `_post_shutdown` at
  310). ARGUS pins `python-telegram-bot[ext]>=21.6` (`pyproject.toml:12`); DS pins `>=22.8,<23` with `timeout=50`
  (`TRD.md:1302`). In M2-1 commands become `commands` rows (`IMPLEMENTATION_PLAN.md:164`), so only the wiring pattern
  transfers.
- **Text limits and escaping.** `TG_LIMIT`, `_tg_len` (UTF-16 code units, as Telegram counts) and `_tg_cut`
  (`common.py:202-223`); `_html_escape_for_tg` and `_md_escape` (`common.py:305-336`), tested by
  `tests/test_bot_markdown_fallback.py`. `docs/CONSOLE_UX_BRIEF.md:224` already says cards are escaped with the ARGUS
  helpers, and the 4,096-character rule (`TRD.md:1313`) needs `_tg_len`.
- **Progress cards (M2-2).** `progress.edit_text` (`progress.py:30-56`) sorts Telegram's answers: "message is not
  modified" counts as success, "message to edit not found" and "can't be edited" mean the message is gone, and a
  `RetryAfter` is waited out once (int or timedelta, lines 39-41). `TelegramCard` (`progress.py:138-219`): one message
  per drive, refreshed every 3 s, edited only when its text changed, never edited again once gone, a failed update
  retried at the next refresh. DS keeps the throttle and the unchanged-text skip but drives the card from
  `NOTIFY run_events` with a render sha (`TRD.md:1307`).
- **Rate limits and retries.** Only the in-place `RetryAfter` wait above. No `AIORateLimiter`, per-chat queue or global
  flood control (not found). DS defers the outbox row instead and does not block other chats (`TRD.md:1314`).
- **Idempotent sends and an outbox.** Not found. Callback data is run-scoped, `<ns>:<action>:<run8>`, and a malformed
  button gets a "stale button" edit (`app.py:86-92`); callbacks are answered at once (`app.py:84`). `_safe_send`
  (`common.py:226-257`) catches every exception (line 243) and sends again as plain text, then a fallback note.
  `_stream_progress` sends a new message when an edit fails for any reason, "message is not modified" included
  (`common.py:276-302`). Copy only the "can't parse entities" fallback; at-most-once delivery needs the outbox
  (`CLAUDE.md`; `TRD.md:1314`).
- **Run lifecycle (M2-3).** The driver's contract (`bot/runs.py:1-28`): one live drive per run under a per-run lock,
  cancel as a drain with a deadline, and a drain at shutdown. Attach-on-action (`runs.py:248-321`) and gate messages
  edited from either UI (`runs.py:332-356`) are what `TRD.md:1319` names. The registry is an in-memory dict
  (`common.py:99`) around LangGraph, so this is a pattern, not code.
- **Health (M2-6).** `/status` lists the tracked runs, the recent runs and the console's URL and health
  (`bot/history.py:34-79`), from the `bot_data` keys the console sets (`server.py:12-14`, `80-81`). One DM goes out when
  the console goes down and one when it is back (`server.py:87-93`, `120-121`), the behaviour that
  `docs/TELEGRAM_PC_LINK.md:154-155` and `MINIAPP_APP_FLOW.md:213` ask for. No heartbeats, probes or doctor (not found).
  `scripts/verify_live.sh` and `scripts/live_check.py` run one live research run and print an acceptance table
  (`verify_live.sh:1-9`; `live_check.py:1-13`): a pattern for live acceptance tables, not for `dsa doctor`.
- **Logs.** `_RedactingFormatter` removes `bot<id>:<secret>` URLs and the bare token from every line, tracebacks
  included, and uncaught exceptions in `main` and in threads go through it (`app.py:369-428`);
  `tests/test_log_redaction.py` covers it. DS needs the same for every service's secrets (`TRD.md:1245`, `1342`).

### M2b (M2-4, M2-5, M2-7)

- **M2-4.** Not applicable: ARGUS checkpoints with LangGraph's SQLite saver (`pyproject.toml:9-10`) and locks in
  process. The start-up reconciliation of orphaned runs (`app.py:219-277`: a run at a gate goes back to `awaiting_*`, a
  run cut mid-step becomes `cancelled` and resumable, and the owner is told how to go on) is the owner-facing half of
  "back online: N runs resumed, M gates pending" (`TELEGRAM_PC_LINK.md:149`).
- **M2-5.** ARGUS's `/ask` quick path is a separate LangGraph graph. Not applicable.
- **M2-7.** No Compose file, Dockerfile or per-service environment in ARGUS (not found). Settings come from `.env`
  through python-dotenv, with the process environment winning (`config.py:8-13`). `scripts/run.sh` kills duplicate
  pollers and orphaned cloudflared children on Windows before it starts the bot (`run.sh:18`, `69-111`;
  `handoff.md:378-396`). Under Compose, one gateway replica with a token of its own (`TRD.md:1302`) covers this.

### M4a (M4-1 to M4-8)

- Nothing to reuse: no sandbox, Docker or kernel code (not found). The nearest module, `updates.py:1-15` (a fixed table
  of upgradable packages, no request text on a command line, a dry run first), serves no M4 package.

### M6a (M6-3, M6-4, M6-6)

- **M6-3.** No Noetrix client in ARGUS; `scripts/import_noetrix_themes.py` imports colour themes only.
- **M6-4.** `engines/fetchers.py`, `engines/search.py` and `engines/urls.py`: copy and adapt, as planned
  (`IMPLEMENTATION_PLAN.md:290`). The guard reads a URL the WHATWG way, checks every address its host resolves to (an
  IPv4 address inside IPv6 is judged as IPv4), refuses the server's own endpoints, sends each hop to the checked address
  with the original Host header and SNI, disables keep-alive and re-checks every redirect (`fetchers.py:16-30`,
  `196-224`, `229-238`, `313-342`). Two things to adapt. The own-endpoint list reads `FREELLMAPI_BASE_URL` and
  `ARGUS_WEBAPP_PUBLIC_URL` (`fetchers.py:196-207`), so DS needs its own list. Through a proxy taken from the
  environment the address pin cannot apply (`fetchers.py:26-30`), which matters if the orchestrator's egress goes
  through one.
- **M6-6.** A1-A3 do not exist at HEAD (§3, last row). The ARGUS tests to extend there are `tests/test_webapp_auth.py`
  and `test_every_api_route_requires_auth` (`tests/test_webapp_api.py:512`), on the fakes in
  `tests/webapp_fakes.py:1-11`.
- **For M6-5 (M6b).** DS plans to follow an ARGUS run by polling `events?after=` every 3 s (`ARGUS_INTEGRATION.md:51`).
  ARGUS keeps those events in memory, drops them 1 h after the drive ends and restarts `seq` at 1 after a bot restart
  (`progress.py:25`, `92-101`; `runs.py:66`). The client should treat `GET /api/runs/{id}` and `…/evidence` as the
  record and the events as best effort.

### M7a (M7-1, M7-8, M7-3, M7-4, M7-7, M7-9, M7-10, M7-11) and the ARGUS ports in M7b

- **M7-1.** `webapp/server.py`, `webapp/auth.py`, `webapp/render.py` (an allow-list sanitiser plus `[n]` citation
  spans, `render.py:1-9`, `20-23`, tested by `tests/test_webapp_render.py`) and the `errors` and `auth` middlewares:
  copy and adapt (§3).
- **M7-3.** No SSE in ARGUS; the polling fallback only (§2.3).
- **M7-4.** The shell: `static/index.html`; `static/app.js` (a hash router with a stale-route guard and per-view
  cleanup, the loading skeleton, the theme bridge; `app.js:14-142`); `static/api.js` (`ApiError` and the network
  classification; `api.js:5-42`); `static/auth.js`; `static/views/common.js` (problem panel, MainButton, BackButton,
  `openLink`; `common.js:46-136`). Also the kit snapshot `static/vendor/arsenal/**` with its `MANIFEST.json`,
  `themes-noetrix.css` and `.json`, and their generators `scripts/sync_arsenal.py` and
  `scripts/import_noetrix_themes.py` with `tests/test_sync_arsenal.py` and `tests/test_noetrix_themes.py`. `api.js`
  needs the session token and a timeout.
- **M7-7.** The menu-button code (§3). For cloudflared, ARGUS supervises only a quick tunnel, as an asyncio subprocess
  (`tunnel.py:28`, `52-60`). DS runs a named tunnel as a Compose service (`TELEGRAM_PC_LINK.md:119`;
  `IMPLEMENTATION_PLAN.md:318`), and the subprocess route conflicts with the selector event loop on Windows
  (`docs/debate/round2-opus.md:90`). Not applicable unless option A is kept.
- **M7-8 to M7-11 (Agent Studio).** No analogue in ARGUS.
- **M7b.**
  - Run view `static/views/run.js`: the progress timeline, the gate panel, the report reader and the tap-to-verify
    popover (`CONSOLE_UX_BRIEF.md:112`).
  - Engines view `static/views/engines.js`, with `GET|PUT /api/engines` and the provider model list (`api.py:543-545`;
    `TRD.md:1282`; `CONSOLE_UX_BRIEF.md:130`).
  - Settings `static/views/settings.js`, with `PUT /api/appearance` (`api.py:531`).
  - Uploads (`media_api.py:1-17`, `36-40`, `383-396`, `487-490`): 8 MB chunks appended in order; a wrong offset is
    409 `bad_offset`. But the upload state is an in-memory dict that a restart loses (`media_api.py:40`), no route
    reports the offset received so far, and the client stops at the first failed chunk (`static/views/media.js:198-231`).
    The resume that `TRD.md:1284` and M7-6 require is new code.
  - Downloads. ARGUS answers "a download cannot carry the `Authorization` header" in two ways: Send to chat
    (`docs/argus-v4-design.md:315`) and HMAC-signed, expiring `/files/{token}/{name}` links (`media_api.py:8-12`,
    `452-473`; `media_service.py:440-454`). DS plans an authenticated `…/download` (`TRD.md:1279`) and needs one of
    the two. ARGUS signs its links with the bot token, which the DS `api` does not hold.

## 5. Reuse table

| ARGUS file or module | DS work package (track) | Verdict | Why, with evidence |
|---|---|---|---|
| `webapp/auth.py`, `tests/test_webapp_auth.py` | M7-1 (M7a) | copy and adapt | the recipe of `TRD.md:1232`; swap the bot token for the derived key (`auth.py:34-37`); the tests cover tampering, another bot's token, expiry, the wrong user and log-line forging |
| `webapp/server.py`: `build_app`, CSP, headers | M7-1 (M7a) | copy and adapt | CSP plus `nosniff`, `no-referrer`, `no-cache` (`server.py:34-46`); static files without index or symlinks (`63-64`); leave out the `bot_data` console state |
| `webapp/server.py`: `_Console.public_url`, `failed` | M7-7 `gateway/menu.py` (M7a); M2-6 (M2a) | copy and adapt | per-chat menu button for each new URL; one DM when down, one when back (`server.py:87-121`) |
| `webapp/api.py`: `errors`, `auth`, `_field_names`, `_AUTH_MESSAGES` | M7-1 (M7a) | copy and adapt | the error JSON of `TRD.md:1263`; add Bearer sessions (`TRD.md:1267`); `test_every_api_route_requires_auth` (`tests/test_webapp_api.py:512`) |
| `webapp/api.py`: run and gate handlers | M7-2 (M7b) | pattern only | they call the in-process driver (`api.py:1-11`, `41-55`); DS writes commands with dedupe keys (`IMPLEMENTATION_PLAN.md:311`) |
| `webapp/api.py` `events`; `bot/progress.py` `RunEventBus` | M7-3 (M7a) | pattern only | the same cursor as `TRD.md:1274`; ARGUS's buffer is in memory (`progress.py:69-101`; `runs.py:66`) |
| `webapp/render.py`, `tests/test_webapp_render.py` | M7-1 (M7a) | copy and adapt | allow-list sanitiser plus citation spans (`render.py:1-9`, `20-23`) |
| `static/index.html`, `app.js`, `api.js`, `auth.js`, `views/common.js` | M7-4 (M7a) | copy and adapt | router, cleanup, theme bridge, Telegram buttons (`app.js:14-142`; `common.js:98-136`); add the session token and a fetch timeout (`api.js:25`) |
| `static/vendor/arsenal/**`, `static/themes-noetrix.*`, `scripts/sync_arsenal.py`, `scripts/import_noetrix_themes.py`, their tests | M7-4 (M7a) | copy | the vendored kit and the theme generators (`sync_arsenal.py:1-8`; `import_noetrix_themes.py:1-6`; `CONSOLE_UX_BRIEF.md:77`) |
| `static/views/run.js` | M7-5a (M7b); the M7-3 fallback loop | copy and adapt | timeline, gate, report reader, popover (`CONSOLE_UX_BRIEF.md:112`); the polling loop (`run.js:9-82`) |
| `static/views/engines.js`; the engines routes in `webapp/api.py` | M7-5c (M7b) | copy and adapt | `TRD.md:1282` names the ARGUS screen as the contract |
| `static/views/settings.js`; `PUT /api/appearance` | M7-5c (M7b) | copy and adapt | appearance modes and themes (`app.js:32-45`; `api.py:531`) |
| `webapp/media_api.py` uploads; the upload loop in `static/views/media.js` | M7-6 (M7b) | copy and adapt | chunks and the offset check (`media_api.py:36-40`, `383-396`); resume is missing (`media_api.py:40`, `487-490`; `media.js:198-231`) |
| `webapp/media_api.py` `serve_file`; `media_service.py` `sign_link`, `verify_link` | M7-6 artifact download (M7b) | pattern only | signed, expiring links where no header can be sent (`media_api.py:8-12`, `452-473`; `media_service.py:440-454`); sign with a DS secret, not the bot token |
| `scripts/webapp_dev_url.py` | M7-1 dev mode (M7a) | copy and adapt | `MINIAPP_APP_FLOW.md:15` cites it; sign with the derived key (`webapp_dev_url.py:42-46`) |
| `tests/webapp_fakes.py` | M7-1 and M7-2 tests; the M6-5 fake ARGUS | pattern only | the real app over a fake driver, library and bot (`webapp_fakes.py:1-11`) |
| `webapp/tunnel.py`, `tests/test_tunnel.py` | M7-7 (M7a) | not applicable | quick tunnel only (`tunnel.py:28`); DS runs a named tunnel in Compose (`TELEGRAM_PC_LINK.md:119`); asyncio subprocess on Windows (`docs/debate/round2-opus.md:90`) |
| `bot/common.py`: `TG_LIMIT`, `_tg_len`, `_tg_cut`, `_html_escape_for_tg`, `_md_escape` | M2-2 (M2a) | copy | UTF-16 length and cut (`common.py:202-223`); escaping (`305-336`); `CONSOLE_UX_BRIEF.md:224` |
| `bot/common.py`: `_safe_send`, `_safe_edit_cb`, `_stream_progress` | M2-2 (M2a) | pattern only | keep the parse-error fallback; the catch-all resend (`common.py:243`) can duplicate a delivered message |
| `bot/common.py`: `_allowed` | M2-1 (M2a) | pattern only | an unset id allows nobody (`common.py:187-191`); DS filters once and logs ids (`TRD.md:1231`) |
| `bot/common.py`: Telegram timeouts, upload cap | M2-1, M2-2 (M2a) | copy and adapt | `common.py:352`, `358-363`; the reason is in `app.py:339-346` |
| `bot/progress.py`: `edit_text`, `_edit_once` | M2-2 (M2a) | copy and adapt | Telegram's edit answers sorted (`progress.py:30-56`); defer the row on `RetryAfter` instead of sleeping (`TRD.md:1314`) |
| `bot/progress.py`: `TelegramCard`; `tests/test_progress_bus.py` | M2-2 (M2a) | pattern only | 3 s refresh, edit on change, gone after a delete (`progress.py:138-219`); DS uses NOTIFY and a render sha (`TRD.md:1307`) |
| `bot/app.py`: `_RedactingFormatter`, `_configure_logging`, the excepthooks; `tests/test_log_redaction.py` | M2-1 (M2a), then every service | copy and adapt | `app.py:369-428`; extend it to every secret (`TRD.md:1245`, `1342`) |
| `bot/app.py`: builder, `_on_error`, hooks, `run_polling` | M2-1 (M2a) | pattern only | `app.py:39-56`, `128-143`, `335-364`, `442`; DS adds `my_chat_member` and command rows (`TRD.md:1302`) |
| `bot/app.py`: `_reconcile_orphaned_runs` | M2-3 (M2a); M2-4 (M2b) | pattern only | owner DMs after a restart (`app.py:219-277`); `TELEGRAM_PC_LINK.md:149` |
| `bot/runs.py`: `_hold`, `_attach`, `_edit_gate`, the drain | M2-3 (M2a) | pattern only | attach-on-action and gate edits (`runs.py:248-356`), named in `TRD.md:1319`; in memory and bound to LangGraph (`runs.py:1-28`) |
| `bot/history.py` `status_cmd` | M2-6 (M2a) | pattern only | runs and console health (`history.py:34-79`); no heartbeats |
| `scripts/run.sh` pre-flight | M2-7 (M2b) | not applicable | kills a duplicate poller and orphaned cloudflared (`run.sh:18`, `69-111`); Compose and a separate token cover it |
| `config.py` | M2-7 (M2b) | not applicable | a dotenv loader (`config.py:8-13`); DS splits the environment per service (`IMPLEMENTATION_PLAN.md:170`) |
| `engines/fetchers.py`, `engines/search.py`, `engines/urls.py`, their tests | M6-4 (M6a) | copy and adapt | SSRF guard with address pinning (`fetchers.py:16-30`, `196-238`, `313-342`); adapt the own-endpoint list and mind the proxy caveat |
| the ARGUS console API, for A1-A3 | M6-6 (M6a, in ARGUS) | not present | `tma` only (`api.py:142-146`); none of the A1-A3 names in `src/` |
| `graph/evidence_export.py` | M6-5 importer, M6-2 (M6b) | pattern only | schema-1 `evidence.json` written through strict models (`evidence_export.py:1-15`); the source for the importer's golden fixture |
| `updates.py` | none | not applicable | package self-update (`updates.py:1-15`) |
| `tools.py`, `library.py`, `graph/**`, `bot/media.py`, the transcription modules | none of these tracks | not applicable | the research graph and the media library stay inside ARGUS; DS calls ARGUS over HTTP (`ARGUS_INTEGRATION.md:13`) |
| `quarantine.py` | outside these tracks (the M5 reporter's cuts) | pattern only | the cut-not-flag sentence cutter (`quarantine.py:1-16`) |
| nothing | M4a | not applicable | no sandbox, Docker or kernel code in ARGUS |

## 6. Not verified

- Which public URL the running ARGUS uses: the `argus` named tunnel through `ARGUS_WEBAPP_PUBLIC_URL`, or the default
  quick tunnel. It is set in ARGUS's `.env`, which was not read.
- Whether GitHub HEAD `44f7076` is what runs on the PC. No local clone was found at the paths checked; the host-reach
  spike only shows that something answers on port 8787 (`docs/notes/M0-spikes/0004-host-reach.md`, Measurements).
- How the ARGUS console behaves in Telegram Desktop, iOS or Android. The repository records no run in a Telegram
  client, and none was made here.
- That a quick tunnel cannot carry SSE (`TELEGRAM_PC_LINK.md:121`; `TRD.md:1295`) is DS's own statement. ARGUS never
  tried SSE, so it neither confirms nor refutes it.
- Whether Telegram Desktop fires `activated` and `deactivated` or updates `isActive` (Bot API 8.0), given that its Mini
  App window cannot be minimised. Neither repository uses them.
- Whether `signature` belongs in the HMAC data-check string. ARGUS leaves out only `hash` (`auth.py:36`). Telegram's page
  (read 2026-11-03) excludes `signature` explicitly only for the third-party Ed25519 check and says nothing either way
  for the HMAC check.
- ARGUS's tests were not run. The Playwright console checks cited from `wp-e2.md` live in a scratch folder outside the
  repository and were not re-run.
- Not read: `.env.example` (a deny rule covers `.env*` files); the files in `docs/v4-notes/` other than `README.md`,
  `wp-e1.md` and `wp-e2.md`; `docs/index.md`, `docs/research-engine-v3.md` and `docs/superpowers/`;
  `tonight/HANDOFF-2026-07-09-TRANSCRIPTS.md`; `bench/`; most of `graph/`; `bot/media.py`, `bot/research.py`,
  `bot/delete.py`, `bot/engines_cmd.py` and `static/views/media*.js` beyond the parts cited; tests other than those
  named. Every "not found" above is bounded by this list.
- Differences between python-telegram-bot as ARGUS uses it (`>=21.6`, installed version unknown) and DS's `>=22.8,<23`,
  beyond `RetryAfter.retry_after`, which `progress.py:39-41` already reads as an int or a timedelta.
- The repository's visibility: the API answered `public` on 2026-11-03. Whether that is intended is for the owner.
