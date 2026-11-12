# Telegram widgets (Bot API 10.4): plan

Status: **GW-W1 implemented on `feat/widgets-w1`, uncommitted, awaiting the lead's review; live rows W1–W9 not run.**
The plan below is as written on 2026-11-11 (Phase 1). The contract is `docs/contracts/M2a.md` §16, Revision 1.

Phase 2, as built (2026-11-11), where it settles or differs from the plan below:

- The lead's answers: environment variable, default off; `widgets_unavailable` is one log line and one notice per
  process; T0 runs keep the text card; no device-clock ticking; slice 2 and ephemeral messages are not built.
- The widget draws no emoji: step states are text marks with a state class, and the run's status is its label. The
  caption keeps the text card's glyph line. The house design kit's fonts and colour tokens cannot be used (Telegram
  allows system fonts and its theme variables only); its rules on hierarchy, small radii and no emoji icons are followed.
- There is no progress bar: the fold knows only the steps seen so far, so a share of a total would be invented.
- `send_progress` reads the message id from the raw result instead of `return_type=Message`.
- The follower's widget tests run on an in-memory pool in `tests/gateway/test_widgets.py`, not on PostgreSQL in
  `test_card_follower.py` (which is unchanged): the widget branch adds no SQL, and the database tests cannot run in a
  worktree without the test server. The configuration tests are in the same file, so `test_handlers.py` is unchanged.
- The title cut of the fit rule is reached only by text that JSON escapes (control characters); it is kept and tested.
- Checked: the wheel built by hatchling holds `ds_agents/gateway/widget_progress.html`. The widget's script was run
  under Node against a DOM stub (golden state, every step state, an unknown state, HTML in a note, invalid state, no
  `TelegramWidget`). **Not checked:** how it looks in a Telegram app (rows W2, W4, W5, W7).

Owner's request: "we may somehow make use of this new telegram message feature. Besides the current work, let a fable 5.2
(medium) plan what we'll optimize or add, and implement with the use of this great feature."

## 0. Read this first

- **The worktree this plan was written in is based on `main`, which holds docs only** (no `src/ds_agents/gateway/`, no
  `docs/contracts/`). The gateway code and contracts were read, read-only, from the main checkout (its `HEAD` is
  `milestone/M0`). Phase 2 needs a worktree cut from the branch that holds the gateway (open question 1).
- **Honest size of the win.** The gateway already has one live, edited-in-place progress card per run. A widget does not
  make it more correct or cheaper per update (each `editMessageWidgetData` counts as one sent message, like an edit). What
  it adds: a denser, themed display (bar + step chips beyond the text card's line cap), silent updates with no "edited"
  mark, and the base (send, edit, size check, fallback) every later widget use needs. The uses with a real functional
  gain (pull-while-visible refresh, taps answered inside the bubble) need `widget_query` and come second.
- **Ephemeral messages are not worth doing here**: one owner, one private chat; there is nobody to hide a message from.

## 1. Platform facts

Sources, read 2026-11-11: `https://core.telegram.org/bots/api-changelog`, `https://core.telegram.org/bots/widgets`,
`https://core.telegram.org/bots/api` (sections `sendWidget`, `sendSharedWidget`, `answerWidgetQuery`,
`editMessageWidgetData`, `editSharedWidgetData`, `WidgetQuery`). The pages were read through a summarising fetcher, so
names and numbers are as it reported them; re-check any number before it becomes a constant in code. The X post is
paywalled and was **not read**.

### 1.1 Verified (official pages)

| Fact | Detail |
|---|---|
| Release | Bot API 10.4, 9 November 2026. 10.3 was 24 August 2026 |
| New in 10.4 (widgets) | `sendWidget`, `sendSharedWidget`, class `Widget`, field `widget` in `Message` and `ExternalReplyInfo`, `Update.widget_query` (`WidgetQuery`), `Update.shared_widget_query` (`SharedWidgetQuery`), `WidgetQueryType*`, `answerWidgetQuery`, `editMessageWidgetData`, `editSharedWidgetData`; `copyMessage`/`copyMessages` refuse widgets |
| Where | Production: **only the private chat with the bot**, and users cannot forward widgets. Groups, inline mode and forwards: test server only |
| What a widget is | One self-contained HTML document (inline CSS and JS) drawn inside the message bubble; JS runs in a QuickJS sandbox, not a WebView |
| `sendWidget` parameters | `chat_id`, `message_thread_id`, `html` (required), `width`, `height`, `public_data`, `chat_data`, `caption`, `parse_mode`, `caption_entities`, `show_caption_above_media`, `allow_queries`, `is_shared`, `disable_notification`, `protect_content`, `allow_paid_broadcast`, `message_effect_id`, `reply_parameters`, `reply_markup`. Returns the sent `Message` |
| Sizes | `html` 1–32768 bytes UTF-8 **and** at most 4096 bytes after zlib level 9 (count: `len(zlib.compress(html_bytes, 9))` in Python, "counts exactly as the server does"); no NUL. `chat_data`, `public_data` 0–1024 bytes each. Caption 0–1024 characters. Bubble 200–600 px wide, 50–600 px tall, clipped, no scrolling inside |
| HTML is immutable | "No method changes the HTML of a sent widget." Only state changes |
| `editMessageWidgetData` | `chat_id`+`message_id` (or `inline_message_id`), `public_data`, `chat_data`; an omitted field is unchanged, an empty string clears it. Silent: no "edited" mark, no notification. An unchanged edit fails with `message is not modified`. Each call counts as one sent message against the sending limits |
| State reaches the widget | `TelegramWidget.chatData` / `publicData` (string or `null`); events `chatDataChanged`, `publicDataChanged`; the script does **not** re-run. A widget can be destroyed and re-created at any time, so it must redraw from state at start |
| Caption | "Always send a caption": it is what chat lists, notifications and apps without widget support show (those show "unsupported media with its caption"). "The caption can be changed later with `editMessageCaption`, as for any media." No accessibility semantics inside a widget |
| Inline keyboard | An inline keyboard can sit under the widget (`reply_markup`) |
| Sandbox | No network at all (`fetch`, `XMLHttpRequest`, `WebSocket` throw `NetworkDisabledError`); no external scripts, styles, fonts or images (`data:` images and inline SVG only); no form controls, **no text input of any kind**; limits on DOM nodes, timers, CPU and memory |
| Widget → bot | `TelegramWidget.request(data)`, `data` 1–64 bytes, only when sent with `allow_queries` ("without it, every request is refused"); arrives as `Update.widget_query` with `id`, `from`, `chat`, `message_id`, `chat_instance`, `type`, `data`, `widget_id` (shared only). `answerWidgetQuery(widget_query_id, data ≤ 1024 bytes)` within 15 s, else the widget gets `TIMEOUT`. 5 requests per 5 s per user and bot |
| Background requests | Without a tap: private chat only, one when the widget appears on screen, then at most one per 5 s while visible |
| Who tapped | "`from` is authenticated by Telegram; there is no signature to check" (unlike Mini App `initData`). `data` is untrusted input |
| Privacy | "Treat code and shared state as public. Never put secrets in a widget." Chat state is per message and is not carried into a forward |
| Theme | CSS variables `--tg-theme-*` (bg, text, hint, link, button, secondary-bg, accent-text, destructive-text, …), `prefers-color-scheme`, `prefers-reduced-motion` |
| 10.4 ephemeral | `callback_query_id` without `receiver_user_id` in `ephemeral_message_parameters` (any chat except channel direct messages); `receiver_user_id` and `chat_id` now optional |

### 1.2 Verified (installed python-telegram-bot, source read, nothing executed)

- `python_telegram_bot-22.8` (`pyproject.toml`: `python-telegram-bot>=22.8,<23`); `telegram/constants.py`:
  `BOT_API_VERSION_INFO = _BotAPIVersion(major=10, minor=0)`. **No widget support** (no `widget` identifier in the
  package apart from the login widget).
- `Bot.do_api_request(endpoint, api_kwargs=None, return_type=None, *, read_timeout…)` exists ("to use new API methods
  that are not yet supported"); objects of `telegram` classes may be passed in `api_kwargs`; with `return_type=Message`
  the result is `Message.de_json(...)`. An unknown endpoint raises `EndPointNotFound`, a direct `TelegramError` subclass
  (not `BadRequest`, not `NetworkError`).
- `TelegramObject._de_json` puts fields the class does not know into `api_kwargs`, so `Message.api_kwargs["widget"]` and
  `Update.api_kwargs["widget_query"]` are where the new fields land.
- `Bot.get_updates(allowed_updates: Sequence[str])` takes plain strings, so `"widget_query"` can be requested.
- Consequence for a later slice: `handlers.access` drops an update without `effective_chat`; a `widget_query` held only
  in `api_kwargs` has none, so it would be dropped (safe by default, and the place slice 2 must extend).
- CONSENSUS D2 already says: "PTB lags Bot API … → core methods + `do_api_request` for gaps." No ADR is needed to call
  10.4 methods this way.

### 1.3 Unverified

- The X post itself; anything it promises beyond the changelog.
- **Which Telegram apps and versions draw widgets** ("rolling out in steps"; no version numbers given), and whether the
  owner's phone and desktop apps do.
- Exact error texts when a widget call is refused (HTML too large, editing widget data on a message that is not a widget).
- Whether `editMessageReplyMarkup` works on a widget message (not stated). The plan uses `editMessageCaption` instead,
  which the widgets page names; that its `reply_markup` parameter works on a widget message is from the general API, not
  restated for widgets.
- The return value of `editMessageWidgetData`; the field table of `Widget`; the table of `EphemeralMessageParameters`
  and how long an ephemeral message stays visible.
- `Date` inside the sandbox (ES2023 is claimed; `Date` is not named).
- That hatchling ships a non-Python file inside `src/ds_agents/` in the wheel (expected, not checked).

## 2. What may go to Telegram (repo rules that bind every use)

- `docs/contracts/M4b.md` M4b-D28: under `local_only`, deliverables never go to Telegram (no `tg.document`, no report
  text in the result card).
- M2a §8.2: every card text passes `redact.scrub_text` before it is fitted and hashed.
- M2a-D2: every Telegram text is plain text (no `parse_mode`).
- M2a §9.7: the gateway holds no run state, never sends to a chat other than the owner's, never edits a card more than
  once per 3 s.
- CLAUDE.md: raw rows never leave the project's `data_policy`; secrets never in code, logs, prompts.

A widget therefore carries **at most the fields the matching text card already carries**, scrubbed the same way, and
nothing under `local_only` that the text card withholds. Widget code is a constant: no token, URL, id or user text is
ever interpolated into the HTML.

## 3. Ranked uses

| # | Use | Value to the owner | Replaces | Methods | Data in the widget | Cost and risk |
|---|---|---|---|---|---|---|
| 1 | **Run-status widget** (push) | Denser live view (bar, chips for every step, ETA, spend, last note), silent updates, themed; status still readable on an old app through the caption | The text progress card (`CardFollower`), same message slot | `sendWidget`, `editMessageWidgetData`, `editMessageCaption` | The progress card's fields (M2a §8.3) as compact JSON in `chat_data` | Small; gateway only; no schema, no new update type |
| 2 | **Widget queries**: Cancel / Stop / Continue inside the widget, and pull-while-visible refresh (background request) | No edits at all while nobody looks; a tap is answered in the bubble with its outcome | Inline-keyboard `run:*` callbacks (kept as fallback); push edits for idle chats | `allow_queries`, `widget_query`, `answerWidgetQuery` | Request `data` reuses the callback grammar `<ns>:<action>:<arg>` (same 64-byte limit) | Medium: a new inbound path (access rule, dedupe key, 15 s answer deadline), `ALLOWED_UPDATES`, `handlers.py` |
| 3 | **Live `/status` and `/runs` widget** | One message that stays current instead of a snapshot per command | The two text replies (kept as the caption and fallback) | as 2 | Health lines and run list, as `/status` and `/runs` print today | Medium; needs 2 |
| 4 | **T1 params / question card widget** | A batch answered with taps in one compact card, selection shown at once | Question card buttons; free values still need a reply (no text input in widgets) | as 2 | Items, options, defaults (already on the card) | Medium; items baked into the HTML or 1024 bytes of state; needs 2 |
| 5 | **Gate card widget** | Collapsible plan body (`details`), more room than a text card when the payload is baked into the HTML | Gate card text; `confirm_l4` must stay a text card | as 2 | The gate payload text (already on the card) | High care: approvals through a new surface. Needs a `dsa-security-auditor` review and stale-card (`sha8`) parity. Not before 2 has run live |
| 6 | **Result KPI / sparkline viewer** | Key numbers and a small chart in chat | Nothing (figures already arrive as photos) | `sendWidget` | Numbers from `result.json` | High: publisher side (orchestrator, a new outbox kind in `payloads.py`), every number must trace to an artifact, never under `local_only`. Blocked while the engines/runtime work package is open |
| 7 | **Ephemeral callback replies** | None in a one-owner private chat | Callback toasts and the "Queued" notice | `ephemeral_message_parameters` | n/a | Do not build |

Security, failure and size notes that apply to all of 1–6:

- **Security.** Widget HTML is code shipped to the owner's client. Constant HTML (reviewable, one sha in the golden
  file); state rendered with `textContent`/`createElement` only (titles and step notes come from the owner and from
  models, so they are injection input); no `eval`, no links, no storage. For 2–5: accept a `widget_query` only when
  `from.id` is the owner, the chat is the owner's private chat and `(chat_id, message_id)` is a live `core.tg_messages`
  row; parse `data` with `callbacks.parse_callback`; dedupe key `wq:<id>`. Telegram vouches for `from`; there is no
  `initData` signature to check, so the access rule is the whole check.
- **Failure and degradation.** Old app: shows the caption (kept current on status changes). Group chat: not applicable,
  the bot leaves any non-private chat. Bot API refuses the call: named degradation `widgets_unavailable`, text cards for
  the rest of the process, one notice to the owner. Bot down: a widget freezes exactly as a text card does; with queries,
  requests end `TIMEOUT` and the widget must show it.
- **Size.** 4096 bytes compressed for code, 1024 bytes for state. State needs a deterministic fit rule; a test counts
  the HTML the way the server does.

## 4. First slice: the run-status widget, behind a flag (use 1)

Why this one: smallest surface, no inbound path, no schema or shared-model change, the text card stays as the fallback
on every failure, and it builds the pieces uses 2–5 reuse.

### 4.1 Behaviour

- **Flag.** `DSA_TELEGRAM_WIDGETS`: unset, empty or `off` (default) → today's behaviour, byte for byte; `progress` → the
  card follower sends a widget for a run's progress card. Any other value: `GatewayConfigError` naming the variable.
- **Send** (first fold that sees a run, as today): `sendWidget(chat_id=owner, html=<constant>, chat_data=<state>,
  caption=<status caption>, reply_markup=<the progress card's buttons>, protect_content=true)`. No `allow_queries`, no
  `is_shared`, no `public_data`, no `parse_mode`. The row in `core.tg_messages` is kind `progress`, as today (one per
  chat and run).
- **Caption** (plain text): the first two lines of the text card, `{run glyph} {title}` and `{ref} · {tier} · {status
  label}`, plus the `⚠️ {error}` line for a failed run. It is what an app without widgets shows.
- **State** (`chat_data`): canonical JSON (RFC 8785) of the fields of `render_progress`: version, short ref, title,
  tier, status, steps as `[step_id, state, attempt?, degradation?]`, count of steps left out, ETA, spend, last note,
  error. Text fields pass `scrub_text`. Fit rule, applied in order until the UTF-8 size is within the limit: drop the
  last note; drop the oldest step and count it; shorten the error; shorten the title. It always terminates.
- **Update** (same trigger and the same 3 s window as today): `editMessageWidgetData(chat_data=…)` when the state
  changed; `editMessageCaption(caption=…, reply_markup=…)` when the caption or the buttons changed (run status changes
  only). "message is not modified" is success; "message to edit not found" marks the row gone, as `edit_text` does.
  `last_render_sha256` is the sha of caption, state and buttons together.
- **Buttons** stay the inline keyboard of the text card (`run:cancel`, `run:stop`, `run:continue`, "Open in console"),
  so the callback path is untouched.
- **Named degradation `widgets_unavailable`.** `sendWidget` refused (`BadRequest`, `EndPointNotFound`): the follower
  logs it once, sends one notice ("⚠️ widgets_unavailable: Telegram refused the status widget; progress cards are text
  until the gateway restarts."), switches to text cards for the rest of the process and sends this run's text card at
  once. A widget whose edit is refused mid-run follows today's rule for a refused card edit (logged once, not followed
  until the next start) and triggers the same one notice. `RetryAfter` and `NetworkError` are handled as today.
- **Flag flipped while a run is in flight.** With the flag on, a card found in the database may be a text message: a
  refused widget edit on such a card falls back to `edit_text` for that card. With the flag off, a leftover widget is
  not followed (today's refused-edit rule); `/runs` and the result card still report the run.
- **Startup check.** The HTML is size-checked once when the follower is built (32768 bytes, 4096 compressed, no NUL);
  a failure is `widgets_unavailable` before any send, never a crash loop.
- **Data policy.** No field beyond the text progress card; nothing from deliverables; `protect_content` set.

### 4.2 Contracts and decisions touched

| Document | Effect | Needs |
|---|---|---|
| CONSENSUS D2 | None: `do_api_request` for gaps is already the decision. Its note "Telegram is at 10.3" is stale | Docs sync, no ADR |
| M2a §9.1 (config) | One new optional variable, default off | Dated revision |
| M2a §8.4 (card follower), §7 (`last_render_sha256`), §9.7 ("once per 3 s": one update is one data edit and, when needed, one caption edit) | Additive behaviour behind the flag | Same dated revision |
| M2a-D2 (plain text) | Kept: the caption is plain text; the revision states that widget HTML is not a Telegram text | Same revision |
| M2a §12 (the fake's method list) | `FakeBotApi` learns `sendWidget`, `editMessageWidgetData`, `editMessageCaption` | Same revision |
| `docs/CONSOLE_UX_BRIEF.md` §7 | Progress row gains "or a status widget when enabled" | Docs sync |
| SPEC "nothing degrades silently" | `widgets_unavailable` is a log line and a chat notice; the gateway cannot write events | Open question 4 |
| Not touched | Database schema, `payloads.py`, outbox kinds, `ALLOWED_UPDATES`, `handlers.py`, `cards.py`, `gate_cards.py`, everything under `engine/`, `engines/`, `llm.py`, `substrate_reconciler.py` | |

### 4.3 Work package GW-W1

Files owned:

| File | Change |
|---|---|
| `src/ds_agents/gateway/widgets.py` (new) | Pure: `progress_state(run, state, spend) -> str`, `progress_caption(run, state) -> str`, `check_widget_html(html)`, the pydantic model of the state. Bot calls: `send_widget(...)`, `edit_widget_data(...)` over `Bot.do_api_request` (the only place that names the 10.4 methods) |
| `src/ds_agents/gateway/widget_progress.html` (new) | The constant widget: theme variables, system fonts, `em` units, redraw from `chatData` at start and on `chatDataChanged`, `textContent` only, status as glyph and label, `prefers-reduced-motion` honoured. Load the `arsenal` skill for the status colour semantics, inside Telegram's native-look rules and the size limit |
| `src/ds_agents/gateway/config.py` | `GatewayConfig.widgets` from `DSA_TELEGRAM_WIDGETS` |
| `src/ds_agents/gateway/outbox_consumer.py` | `CardFollower` only: the widget branch of send and edit, the fallback, the one notice |
| `src/ds_agents/gateway/app.py` | Pass the flag to `CardFollower` |
| `contracts/schemas/widget_progress_state.v1.json` (new) | JSON Schema of the state (the cross-process payload: gateway → client script) |
| `contracts/golden/widget_progress.v1.json` (new) | Cases built from the inputs of `progress_card.v1.json`: `{run, events, spend_usd, console_url, chat_data, caption, buttons, sha256}`, plus the sha256 of the HTML |
| `tests/gateway/fakebot.py` | The three methods; a widget message remembers its state so an edit can be "not modified" or "not found" |
| `tests/gateway/test_widgets.py` (new), `tests/gateway/test_card_follower.py`, the config test | Below |

Tests (hermetic: real PTB `Bot` over `httpx.MockTransport`, no network, no token):

1. State: each golden case validates against the schema and matches byte for byte; same inputs give the same string; a
   25-step run with an emoji and Armenian title fits the limit and reports the steps left out; a secret-shaped error
   text is scrubbed; the fit rule ends for degenerate inputs.
2. HTML: UTF-8 size and `len(zlib.compress(html, 9))` within the limits, no NUL; none of `innerHTML`, `eval`,
   `Function(`, `request(`, `openLink`, `openTelegramLink`, `wallet`, `localStorage`, `fetch`, `http`; its sha256 equals
   the golden's.
3. Flag off: the existing follower tests pass unchanged, and no call names a widget method.
4. Flag on: the first fold sends `sendWidget` with the constant HTML, caption, state, buttons and `protect_content`, and
   records one `progress` row; a new event gives one `editMessageWidgetData` and no caption edit; a status change gives
   one of each; inside the 3 s window updates coalesce into one; an unchanged render calls nothing; "not modified" is
   success; "not found" sets `gone_at` and stops; `RetryAfter` blocks the chat and the card stays dirty.
5. Degradation: `sendWidget` answering `bad_request` (and a 404) gives one text card for that run, exactly one notice,
   text cards for later runs, and a warning log; a refused widget edit gives the same notice once.
6. Restart: with a live `progress` row that is a text message and the flag on, the edit falls back to `edit_text`.
7. PTB seam: `do_api_request("sendWidget", …, return_type=Message)` posts to `/sendWidget`, and the returned message
   keeps `widget` in `api_kwargs`.
8. Config: the accepted and refused values; the error names the variable, never a value.
9. The bot token appears in no log line of these paths (the existing ARGUS intent).

Then `uv run pytest -q` and `uv run ruff check src tests`.

Live acceptance (needs the owner in Telegram; listed, not run):

| # | Row | Pass |
|---|---|---|
| W1 | Flag off, `/task …` | The text progress card, as before |
| W2 | Flag on, phone app, `/task …` | A widget appears and follows the steps with no "edited" mark; caption shows the status line; Cancel and "Open in console" work |
| W3 | The run ends | Widget and caption show the terminal state; Cancel is gone; the result card arrives as before |
| W4 | Same run on Telegram Desktop and a second device | The widget, or "unsupported" with the current caption; the app versions are written into the milestone note |
| W5 | Light and dark theme | Readable in both |
| W6 | Gateway restarted mid-run | The same message keeps updating; no second card |
| W7 | A run with more steps than the text card shows | Every step has a chip, or the left-out count is shown; nothing clipped at 600 px |
| W8 | A busy run, gateway log | No more `RetryAfter` than with the text card |
| W9 | A `local_only` project run | The widget shows only what the text progress card shows |

Out of scope for GW-W1: `widget_query`, `allow_queries`, shared widgets, any ticking clock in the widget, T0-specific
handling, a database column for the card's surface.

## 5. Open questions

1. **Base branch for Phase 2.** This worktree is on `main` (docs only). Which branch holds the gateway to build on, and
   is `gateway/outbox_consumer.py` free of other open work packages?
2. **Flag.** Is an environment variable (default off) right, or should it be a database setting the owner can flip from
   chat? The latter needs a seed migration and is not gateway-only.
3. **Contract revision.** A dated revision in `docs/contracts/M2a.md`, or a section in the current milestone's contract?
   Who writes it (`dsa-architect`) before GW-W1 starts?
4. **Degradation record.** Is a warning log plus one chat notice enough for `widgets_unavailable`, given the gateway
   cannot write events? An event kind needs an orchestrator-side change.
5. **The owner's apps.** Which Telegram apps and versions (phone, desktop)? If the main one does not draw widgets yet,
   the slice only adds a caption-only card there. **Answered (owner, 2026-11-11):** Telegram on iOS and Android, and
   Telegram Desktop on macOS and Windows. W4 therefore covers all four; versions are written down at the live rows.
6. **T0 runs.** A widget for a run that ends in seconds is noise and resends the HTML each time. Recommendation: text
   card for T0, widget for the other tiers. This is one more branch; confirm before it is added.
7. **Ticking elapsed time / ETA countdown** inside the widget (no bot calls). It needs a start time in the state and
   uses the device clock, against "timestamps from the database clock". Wanted in a follow-up?
8. **Slice 2** (`widget_query`: in-widget buttons, pull-while-visible refresh). Go-ahead after W1–W9, with a
   `dsa-security-auditor` pass on the access rule first?
9. **Live testing.** Use the Telegram test environment with a separate test bot token for W-rows, or the real bot only?
   A second poller must never touch the real token.
10. **Ephemeral messages.** Confirm they are dropped.
