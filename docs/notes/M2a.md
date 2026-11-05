# M2a — the gateway, commands, cards, outbox and health: notes

Branch `claude/milestone-m2a-98aee9`. Contract: `docs/contracts/M2a.md`. Work packages M2-1, M2-3, M2-6, then M2-2 of
`docs/IMPLEMENTATION_PLAN.md` §M2, as split by `docs/blueprints/SCHEDULE.md` (A1).

Status: contract frozen (981e3db, fixed after its pre-build review at cffb074). Built so far: W0, M2-1, M2-3, M2-6 (see
"Build log"); M2-2, the review and live acceptance follow, and are recorded below as they land.

## Decisions taken without the owner, and why

The owner delegated decisions on 2026-11-03 (via the lead session, `docs/notes/DECISIONS.md`). Each entry gives when
(UTC, first written into the contract or taken), the decision, the alternatives, why with evidence, how to reverse it,
and the owner's review. Money, security exposure, the owner's own apps and Windows settings are not decided here.

### Process

| # | When (UTC) | Decision | Alternatives | Why | Reverse by | Owner review |
|---|---|---|---|---|---|---|
| P-1 | 2026-11-03 12:50 | Fast-forward the branch from `main` (6e428d2) to `milestone/M0` (94b18f3), then merge `claude/milestone-m1-7bda7d` as told (merge 6271cc4) | merge M1 alone onto `main` | the brief says the worktree is cut from `milestone/M0`, but it was at `main`, an ancestor without SCHEDULE.md, ADR-0010 and `proto_reconciler`; a fast-forward adds only those commits; `uv lock` changed nothing | `git reset` to 6e428d2 and re-merge | open |
| P-2 | 2026-11-03 13:40 | The M2a session writes the contract itself (as M1's lead did) and has it reviewed before the build; `build-milestone`'s Scope phase transcribes §13 instead of re-deriving | let the Scope agent write it | the session had read every source and measured the SQL; the M1 contract states the same rule for its Scope phase | rerun Scope on an empty contract | open |
| P-3 | 2026-11-03 13:40 | Run `build-milestone` and `review-milestone` as bounded variants: at most four agents at a time, one commit per work package | the saved scripts as they are | the lead's limit is four agents; `review-milestone` starts six finders at once and three verifiers per finding; `build-milestone` commits once at Close, the lead asks for a commit per package | run the saved scripts by name | open |

### Contract (`docs/contracts/M2a.md` §0)

| # | When (UTC) | Decision | Alternatives | Why | Reverse by | Owner review |
|---|---|---|---|---|---|---|
| M2a-D1 | 2026-11-03 13:30 | `python-telegram-bot>=22.8,<23`, no extras | TRD's `[ext]` | PyPI: 22.8 is the newest 22.x (2026-06-12), Bot API 10.0, `httpx>=0.27,<0.29` like ours; job queue, rate limiter, webhooks and callback-data cache are unused | add the extra in `pyproject.toml` | open |
| M2a-D2 | 13:30 | Plain text everywhere, no `parse_mode` | ARGUS's Markdown with a plain-text fallback | ARGUS's two regression files exist because dynamic text broke Markdown; plain text removes that class of failure and its escaping code | a later piece adds a parse mode with tests | open |
| M2a-D3 | 13:30 | Progress cards rendered by the gateway from `runs`, `events`, `run_spend`; the outbox carries other services' messages | every card update as an outbox row | TRD: the card is "driven by NOTIFY run_events" and the gateway is that listener; an outbox row per update would add a write per event | route card edits through `tg.edit` rows | open |
| M2a-D4 | 13:30 | Chat rows are `L1`, delivered at least once (re-sent after a crash) | at most once (`unknown`, never retried) | a lost gate card or notice leaves the owner blind; a duplicate is visible; Telegram has no idempotency key, so exactly once is impossible; TRD's at-most-once rule names L3/L4 | treat `in_flight` rows as `unknown` in `outbox_recover` | open |
| M2a-D5 | 13:30, amended 15:05 (a fourth function, M2a-D28) | The gateway reaches the outbox only through `SECURITY DEFINER` functions (gateway consumer, `L1`), and sends only to the owner's chat | row-level security plus column grants; direct grants | TRD: "outbox access only through `core.outbox_take('gateway', …)`"; M1 withheld outbox grants; refusing other chats stops an injected outbox row from messaging a third party | a migration replacing the functions | open |
| M2a-D6 | 13:30 | The gateway is a singleton (advisory lock `dsa:gateway`); no lease logic while it runs, recovery at start | lease expiry re-takes rows | with leases, a gateway stalled by a PC sleep re-takes its own in-flight row on wake and sends it twice; one poller per token is Telegram's rule anyway | lease-based re-take in `outbox_take` | open |
| M2a-D7 | 13:30 | Dead = `failed` with `next_attempt_at = 'infinity'`; network errors retry without limit (300 s cap); `RetryAfter` defers without counting and blocks only its chat | an attempts cap for network errors; a new status | the DDL's `outbox_due` index already treats `failed` as retryable, so infinity needs no migration; a PC offline for hours must not lose messages | change `outbox_settle` | open |
| M2a-D8 | 13:30, amended 15:05 after the pre-build review | Setup mode: without `DSA_TELEGRAM_ALLOWED_USER_ID`, only `/whoami` answers; any update from a chat that is not private makes the bot leave it | answer `/whoami` to anyone always; never; leave only on the join | TELEGRAM_PC_LINK step 2 uses `/whoami` to find the id; TRD Security drops everyone else; answering only before an owner is configured satisfies both; Telegram drops an undelivered join after 24 h, so leaving only on the join could keep the bot in a stranger's group | change §9.3 | open |
| M2a-D9 | 13:30 | Attachments ≤ 20 MiB go to `inbox/<date>/<message_id>_<name>` plus an `ingest` row with no handler yet | refuse attachments until ingest exists; ingest in M2a | M2-1's acceptance is "attachments → inbox"; ingest (hashing into the CAS, attaching to a project) belongs to the data tools; the owner is told the file waits | register an `ingest` handler | open |
| M2a-D10 | 13:30 | The pump takes only kinds it has a handler for; others wait as `new` | reject unknown kinds at once | a later piece then processes rows written before it landed (attachments sent today); rejecting would lose them | reject in `CommandPump` | open |
| M2a-D11 | 13:30, amended 15:05 after the pre-build review | Singleton pump; each command in one transaction on the lock connection (lock the row, apply, settle, notice, commit); M2a never writes `taken`; run id derived from the command id | take → apply → settle with `taken` recovery (the first freeze); random run ids | the review showed the `taken` phase protected no nudge (they ran after the settle) and let a re-applied command report a result computed from later state; in one transaction a crash leaves nothing applied, so the result is always one apply's; on the lock connection a pump that lost its lock cannot commit; the derived id still guards `start_run` | — (structural) | open |
| M2a-D12 | 13:30 | Cancel `drain` (default: running steps finish) and `now` (`cancel_step`: the call in flight finishes) | drain only; preempt only | FR-64, SPEC §6 and ARGUS say the current *step* finishes; the plan's M2-3 line says the current *call*; TRD's `cancel_step` preempts at the next call boundary; two modes cover both | drop a mode from §5.3 | open |
| M2a-D13 | 13:30, amended 15:05 after the pre-build review | `reconcile` and `cancel_step` are nudges after the commit; M2-4 finds `created` runs (new and resumed) without them; the pump re-derives `cancel_step` every tick for draining runs whose latest `run.draining` says `now` | call them inside the transaction; accept a lost `cancel now` | they open their own connections; the rows are the truth, so a lost `reconcile` only delays; a lost `cancel_step` would silently turn `cancel now` into a drain after the owner was told "stopping now" | drop the sweep | open |
| M2a-D14 | 13:30 | Project `chat` with data policy `redacted`; provisional tier `T0` | `cloud_ok`; a nullable tier | `core.runs.project_id` and `tier` are NOT NULL; `redacted` keeps raw rows out of prompts until the owner chooses (privacy first); intake classifies first under T0 caps | `UPDATE core.projects`; a migration | open |
| M2a-D15 | 13:30, amended 15:05 after the pre-build review | Run refs: the full id or ≥ 6 trailing ULID characters; a leading `…` or `...` is ignored | full id only | a 30-character id is hard to type on a phone; 32^6 combinations make a collision unlikely, and an ambiguous match is rejected, never guessed; the bot's own notices show `…K7Q2ZX`, so the owner must be able to send it back | change `resolve_run` | open |
| M2a-D16 | 13:30, amended 15:05 after the pre-build review | Outcomes reach the owner as outbox notices `cmd:<id>`; the gateway replies itself only for its own commands, and warns when the orchestrator is absent or announced down | the gateway validates and answers; warn on one stale read | the gateway holds no run state (TRD); the pump is the one place that applies the rules; one stale read right after a PC sleep is the case D18 refuses to announce | — | open |
| M2a-D17 | 13:30 | Health = the freshest instance's heartbeat, stale after 45 s (3 × 15 s); probes run in the orchestrator | the gateway probes | provider keys and the Noetrix token live only in the orchestrator (TRD Services); a restarted service has a new pid, so old rows must not count | change `STALE_AFTER_S` / `read_health` | open |
| M2a-D18 | 13:30, amended 15:05 after the pre-build review | Down is announced after stale observations spanning two intervals (three ticks); probes run in their own task; state kept in the gateway's heartbeat `detail`, written right after each announcement; a failed `notify` is retried at the next tick | announce at once; two ticks one interval apart (the first freeze); keep state in memory | after a PC sleep every heartbeat is old for a moment (inside the VM a monotonic clock does not advance across suspend, so a gap test is unreliable), and a service's next beat can come a full interval after the watcher's first tick, so two ticks had no margin; SPEC §12 asks for one message per transition, across restarts too | change the watcher | open |
| M2a-D19 | 13:30 | Doctor's new checks and their fail/warn rules (clock 2 s / 60 s; Noetrix and ARGUS warn; all providers down fails; short secrets fail) | everything fails; everything warns | SPEC §13: Noetrix and ARGUS down are named degradations, not outages; M1 §9.6 calls a short secret a configuration error | edit §10.6 | open |
| M2a-D20 | 13:30, amended 15:05 after the pre-build review | `app.py` and `cli_serve.py` belong to M2-2; `payloads.py` (models plus the shared glyphs, labels, formats, `short_ref`, `STALE_AFTER_S`) is transcribed at W0 | the plan's map (`app.py` in M2-1); each package copies the tables | the assembly needs M2-2's and M2-6's modules, and wave-1 packages run in parallel, so a shared file must exist before them; copies of frozen texts drift | reassign in §13 | open |
| M2a-D21 | 13:30 | Ask for `cli.py` and `tests/test_cli_doctor.py` to be handed to M2-6. **Granted by the lead (~13:55)** as a narrow exception to SCHEDULE rule 6: only the doctor command's code and its registration in `cli.py`, and only after the merged M1 build contains M1-1's `cli.py`; M1 leaves `dsa doctor` alone and routes later `cli.py` changes through the lead (a lead decision) | keep doctor in `cli.py` | M1 §10.1 says M2-6 moves it; both files belong to closed or closing pieces (SCHEDULE rule 6) | the lead withdraws it; doctor stays in `cli.py` | open |
| M2a-D22 | 13:30 | Spend from the view `core.run_spend` | sum `llm.call` events | M1 §8.2 offloads event data over 8 KB to the CAS (the Noetrix driver's records can be that large), so the events can lose `usd` | drop the view | open |
| M2a-D23 | 13:30 | `tg_messages.gone_at`, `created_at`, one progress card per (chat, run) | a sentinel sha; no constraint | a database constraint instead of application checks; ARGUS never edits a gone card again | a migration | open |
| M2a-D24 | 13:45 | `GRANT SELECT (dedupe_key) ON core.commands TO dsa_gateway` | the untargeted `ON CONFLICT DO NOTHING` | measured on 17.11: the targeted form is refused without `SELECT`; the untargeted one would swallow any unique index added later (M1's `step_one_live` lesson); the column grant keeps payloads unreadable | revoke and use the untargeted form | open |
| M2a-D25 | 15:05 | The gateway polls `getUpdates` itself (no PTB `Updater`) and moves the offset past an update only after its handler returned; an `OperationalError` in a handler stops the gateway with the update unconfirmed | PTB's `Updater` (`start_polling`) | PTB's `Updater` puts a batch on its queue and confirms it with its next `getUpdates`, before the handlers ran, so a crash, an exit 70 or a lost database would drop the owner's messages for good; the own loop also handles 409 `Conflict` itself (with the `Updater` it reaches `error_callback`, not the error handler); `Bot.get_updates` adds `timeout` to the read timeout (read in 22.8's source) | return to `start_polling` | open |
| M2a-D26 | 15:05 | `/continue` resumes a cancelled run to `created`; paused runs to `running` | always `running` (the first freeze); `created` only without an approved plan | SPEC §6: `cancelled → queued`; a run cancelled before classification or at an unapproved plan gate would otherwise be `running` with no plan, skipping the plan gate where pre-registration locks (CONSENSUS D7); the driver's `created` path skips what the run already has (§15) | change §5.4 | open |
| M2a-D27 | 15:05 | Lifecycle events carry `owner:<id>` for a command actor `telegram:<id>` or `console:<id>`, `owner:cli` for `cli`, `system` for `system` | pass the command actor through | M1 §8.2 allows only `system`, `owner:<id>`, `agent:<id>`, `service:<name>`; gates already record the owner as `owner:<id>` | change `event_actor` | open |
| M2a-D28 | 15:05 | Dead chat rows get `done_at`; `/status` shows the dead rows of the last 24 h through `core.outbox_dead_count` | the gateway's in-memory counter (the first freeze); count every dead row ever | a restart zeroed the counter and hid an undelivered message (nothing degrades silently); dead rows never leave the table, so an unbounded count would warn forever | drop the function, keep the counter | open |
| M2a-D29 | 15:05 | `/runs` shows status and spend, no ETA | add the ETA now from `eta.updated` | PRD §6 lists ETA, but no M2 piece emits `eta.updated`; the line gains it with its producer | add the ETA part to §9.4 | open |
| M2a-D30 | 15:05 | The gateway messages the owner directly when it loses its database (before exit 70, once per outage) and when it starts after a stale previous heartbeat | stay silent | SPEC §12 asks for one message when a component goes down and one when it is back; the outbox lives in the lost database, so only a direct send can say so; TELEGRAM_PC_LINK posts "back online" | remove both sends | open |
| M2a-D31 | 02:52 | `running` loses `awaiting_gate` in §5.1's `ALLOWED`; a run is `awaiting_gate` only while none of its steps can start (today the plan gate before the first approved revision); `created` → `awaiting_gate` stays | keep `running` → `awaiting_gate` for every gate | the lead's DECISIONS L-30: a gate must block only its own branch (SPEC §6) and M1's `STARTABLE` excludes `awaiting_gate`, so a run-level status for a branch gate would stop steps that can start; M9 may re-add the row for a T3 phase gate under the same condition | re-add the row in §5.1 | open |
| M2a-D32 | 02:52 | §5.5: scheduler gates and AskOwner questions use M3a's slot-hashed ids (ULID-shaped, no time, `ON CONFLICT (id) DO NOTHING`); every other `gate_` or `q_` id follows the contract of the milestone that opens it; nothing reads a time from them | "M3 uses `new_ulid` for `gate_` and `q_` ids" | the lead's DECISIONS L-37: M3a derives those ids from slots, so a re-drive never opens a second gate or card; §6.1 dedupes a gate card on `<run_id>:gate:<seq>`; M3b's contract holds the same rule for the ids it opens | restore the old sentence in §5.5 | open |
| M2a-D33 | 02:52 | §8.3's golden failed run uses a `Bearer` token of at least 16 `b64token` characters; the `https://u:pw@host` case is unchanged | a short token such as `Bearer abc…` | the lead's DECISIONS L-40: M1's 061526a (M1-D34) leaves a shorter Bearer token in clear (M1 §9.6); the URL-password pattern has no length floor; written before M2-2 writes `progress_card.v1.json`; M1-D32 and M1-D33 are unchanged | restore the short token (the golden then shows it in clear) | open |

### Build (implementer run, Sonnet 5.5)

| # | When (UTC) | Decision | Alternatives | Why | Reverse by | Owner review |
|---|---|---|---|---|---|---|
| B-1 | 2026-11-04 | `tests/test_payloads.py` and the 16 `contracts/schemas/*.v1.json` files are in W0's commit, not M2-3's | tests with M2-3 | the tests are the transcription's check; one agent builds both, so no ownership conflict | move the files to M2-3's commit | open |
| B-2 | 2026-11-04 | `TgTarget` is a strict xor: the kind form carries no `chat_id` or `message_id`; the message form carries no kind | allow both | §11: "(chat_id and message_id) xor (kind and its id)" | relax the validator | open |
| B-3 | 2026-11-04 | `RunRequest.actor` is validated against `^(telegram:[0-9]+\|console:[0-9]+\|cli\|system)$` | a free string | the field comment lists exactly those forms; `lifecycle.event_actor` accepts the same set | drop the pattern | open |
| B-4 | 2026-11-04 | `StartRun.text` is validated for 1..4096 characters after strip but stored unchanged | store the stripped text | §11 says "after strip" about the check, not the value | strip in a validator | open |
| B-5 | 2026-11-04 | An empty `DSA_LOG_FORMAT` counts as unset (text) | refuse an empty value | compose passes empty values for unset variables | refuse it in `setup_logging` | open |
| B-6 | 2026-11-04 | `fmt_bytes`: `n B`, then `x.y KB`, then `x.y MB` (1024-based) | SI units | ARGUS's `_fmt_bytes` was not available to read; 25 MiB shows as `25.0 MB` | change `fmt_bytes` | open |
| B-7 | 2026-11-04 | `tg_cut` drops a surrogate pair cut in half; for a limit of 7 or less the marker `
…(cut)` does not fit and the head is cut alone | always add the marker | §8.1: marker "when there is room for it" | change `tg_cut` | open |
| B-8 | 2026-11-04 | A button press is answered inside the handler; the "Queued" warning, if due, follows as a chat message (a failed send is logged) | put the warning in the answer | §9.5 asks for both; the answer has a 200-character limit and must always happen | move it into the answer text | open |
| B-9 | 2026-11-04 | `/runs` text passes `scrub_text(…, secrets={})` like the cards | send it as is | titles come from message text; §8.2's principle | drop the call | open |
| B-10 | 2026-11-04 | `FakeBotApi.fail` also accepts the kind `unauthorized` (401, `InvalidToken`) | only §12's list | M2-2's exit-2 test needs it; a superset of §12's list | remove the kind | open |
| B-11 | 2026-11-04 | `handlers.CallbackHandler = Callable[[Deps, CallbackQuery, str, str], Awaitable[str \| None]]`: it acts and returns the answer text, `None` = "no longer valid" | the handler answers itself | §9.5 names `CALLBACKS` but not the signature; one place answers every press | change the signature before M3-6 registers `gate` | open |
| B-12 | 2026-11-04 | `safe_name` keeps characters of Unicode category L* or Nd; combining marks become `_` | also keep marks | §9.6 says "letter or digit"; the strict reading is the safe one | extend `_keep` | open |
| B-13 | 2026-11-04 | `GatewayConfig` strips whitespace around the token, owner id and URL; an empty `DS_WEBAPP_PUBLIC_URL` is unset | refuse whitespace | .env files carry stray spaces and compose passes empty strings | remove the `.strip()` calls | open |
| B-14 | 2026-11-04 | `register_handler(kind, handler, payload_model=None)`: an optional third argument names the kind's payload model, and the pump validates the payload with it before the handler runs (the three built-ins are registered at import with `StartRun`, `Cancel`, `Continue`) | validate inside each handler; a registry of models in `payloads.py` | §4.4 step 2 validates "with the kind's model" but the frozen signature has nowhere to put it; a later piece adds its model in its own file (§4.2) | drop the argument and validate in the handler | open |
| B-15 | 2026-11-04 | A `cancel` without `run_ref` resolves among `CANCELLABLE`; with `mode = now` the draining runs join the candidates. `continue` without a ref resolves among `RESUMABLE` | `CANCELLABLE` only | §4.3 says "the single run whose status is in `candidates`" without naming the set; `/cancel now` is the only way to stop a draining run, and a draining run is the one a person means | `{"draining"}` out of `_cancel`'s candidate set | open |
| B-16 | 2026-11-04 | `lifecycle` functions take the **event actor** (`owner:<id>`, `owner:cli`, `system`) except `create_run`, which maps `request.actor` itself; `reason` is `"owner"` for an owner actor and `"system"` otherwise; `commands.origin_of` accepts `telegram`, `console` and `cli` and raises `ValueError` for any other actor, which the pump settles as `internal_error` | map inside every function | §5.1 says the pump passes `event_actor(row.actor)` to `cancel` and `resume`; §5.2 names an origin only for `telegram:*`; `core.runs.origin` has no value for `system` | map `system` to a new origin in a migration | open |
| B-17 | 2026-11-04 | `CancelOutcome(code, run, refs, mode)` and `ResumeOutcome(code, run)` are frozen dataclasses; `run` is the row after the call, its `last_seq` the seq of the last event the call appended; `refs` is the live attempts' substrate refs when the call applied | return a tuple | §5.1 gives the signatures but not the return types; the pump needs the refs to nudge and the title and status for the notice | change the dataclasses | open |
| B-18 | 2026-11-04 | `resolve_run` returns `Resolution(code, run_id, matches)`; a ref that matches several runs lists them (up to 5, newest first) like the absent-ref case; `normalise_ref` also drops a `run_` prefix and accepts lower case; a ref with a non-ASCII character names nothing | the list only without a ref | §4.3's table lists candidates for the absent-ref column only; the full `run_…` id must resolve too (it is "a full `RUN_ID`") | list candidates only without a ref | open |
| B-19 | 2026-11-04 | `internal_error`: the stored message is `<ExceptionType>: <scrub_text(str(exc))[:300]>` cut to 500; the owner notice is the fixed text of §4.5 naming the command, never the stored message | send the stored message | §4.4 step 5 and §4.5 give both texts; the stored one can hold a driver's detail | send the stored message | open |
| B-20 | 2026-11-04 | A handler's `CommandResult.message` carries the owner-notice text of §4.5 (a rejection's without the "⚠️ " prefix, which the pump adds); `start_run` ok says `Created …<r>.` or `…<r> was already created.` and is never sent | build the notice in the pump | the texts depend on the run's title and status, which only the handler has; one function per outcome is testable without a database | move the texts into the pump | open |
| B-21 | 2026-11-04 | `cancel` `now` that applies sends §4.5's "Stopping … now: the call in flight finishes" text even when nothing was running and the run went straight to `cancelled` | the "Cancelled" text when the run is `cancelled` | the table has one row for `now` applied; follow it literally. **Owner:** the text is untrue in that case | `cancel_result`: test `out.run.status` before `out.mode` | open |
| B-22 | 2026-11-04 | A `start_run` when `projects.default` is not set to a string raises `LifecycleError`, which the pump settles as `internal_error`; no fallback to `chat` | fall back to `chat` | CLAUDE.md: no fallbacks nobody asked for; `0012` seeds the setting | none needed | open |
| B-23 | 2026-11-04 | The kill -9 child (`tests/engine/pump_child.py`) patches the pump's private `_notify` (before the commit) and `_nudge` (right after it) to call `os._exit(137)` at the k-th command | a hook argument on `CommandPump` | §12 asks for those two points; a hook parameter in production code would exist only for the test | add the hooks as keyword arguments | open |
| B-24 | 2026-11-04 | `test_lifecycle.py` runs each case twice: on `FakeWorld`, an in-memory interpreter of exactly the statements `lifecycle.py` runs, and (marked `pg`) on a real database in one never-committed transaction | `pg` only | the logic and the order of effects are proven here; the SQL itself is not, until the `pg` run | delete `FakeWorld` once the `pg` run is routine | open |
| B-25 | 2026-11-05 | `postgres` with neither `DSA_DB_ADMIN_URL` nor `PGHOST` still probes M0's default `127.0.0.1:55432` and warns when it answers (fails when it does not) | skip without a conninfo | §10.6's warn column is "TCP reachable, no conninfo configured", which needs a target; M0's default is the one the owner's compose publishes | skip instead | open |
| B-26 | 2026-11-05 | A conninfo that `describe()` refuses (a raw `/` or `@` in the password) fails `postgres` without a login attempt; `schema` and `clock` then fail with "the conninfo is invalid (see postgres)"; both skip only without a conninfo | log in anyway | M1 §5.1: a caller that gets `INVALID_CONNINFO` must not connect (libpq would read the rest of the password as host and port) | — | open |
| B-27 | 2026-11-05 | `schema` and `clock` fail, naming `describe()`, the exception type and the SQLSTATE, when the configured database cannot be read | skip | an unreadable configured database is an error to show, not a check that does not apply; the skip column is "no conninfo" only | skip on a connection error | open |
| B-28 | 2026-11-05 | `noetrix` probes the Noetrix providers that the active profile's grounding specs name; `noetrix` and `providers` skip when the engines config does not load (the `engines` check fails then) | probe every provider of kind `noetrix` | §10.6 says "the active profile's Noetrix provider"; `noetrix` has no fail column | probe all of them | open |
| B-29 | 2026-11-05 | `providers` probes the providers of the active profile's primaries and fallbacks that list models (`openai_compatible` with `models_endpoint`) and whose key is set or not required; a missing key is left to `engines` | probe every configured provider; also call Anthropic's models API | §10.6: "with a models endpoint and a key"; the registry's `_lists_models` is the same test the router uses | widen the filter | open |
| B-30 | 2026-11-05 | `volumes` lists every volume and keeps those whose name starts with `dsagents_` | filter by the compose label `com.docker.compose.project` | the name is what §10.6 checks (`dsagents_dsa_pg`); a volume made outside compose has no label but is still the one postgres mounts | filter by label | open |
| B-31 | 2026-11-05 | `.wslconfig` is read by hand: sections, `#` comments, keys case-insensitive, a byte order mark tolerated; `wsl_memory` reads `docker info`'s `MemTotal` | `configparser` | `configparser` raises on duplicate keys and does not treat `#` after a value as a comment, as WSL does | use `configparser` | open |
| B-32 | 2026-11-05 | A probe's detail is built only from a status code, an exception type or a variable name, then scrubbed; the Noetrix probe reuses `NoetrixClient` with the 5 s timeout; `probe_provider` and `probe_noetrix` raise `ValueError` for a provider of the wrong kind | echo the error message | a response body or an httpx message can hold a URL or a key; a wrong-kind provider is a caller's error, not a failed service | — | open |
| B-33 | 2026-11-05 | `/status`: an ok probe shows `{ms} ms` (its detail or `ok` without `ms`), a failed one its detail (or `failed`); probes in name order; "from the orchestrator, {age} ago" is the orchestrator heartbeat's age; a negative age (a clock jump) shows `0 s`; `render_status` without `db_now` or `db_error` raises `ValueError` | the newest probe's `at` | §10.3's line `{ms} ms \| {detail}`; the beat carried the results | use the probes' `at` | open |
| B-34 | 2026-11-05 | The watcher's stale run survives a failed read and ends on an `up` or `absent` observation; a failing `on_change` is logged (the set has already changed; the next beat writes it) | reset on a failed read | §10.4: "a failed read changes nothing" | reset on a failed read | open |
| B-35 | 2026-11-05 | `dsa doctor`'s text output pads the name column to the longest check name plus one (M0 used 9; `wsl_memory` has 10 characters); `Heartbeater.beat_once()` (one beat, raising) is public for the gateway's `on_change` | keep 9; a private helper | readable columns; the gateway writes its beat at once after an announcement (§10.4) | — | open |
| B-36 | 2026-11-05 | M1's `tests/events/test_models.py::test_no_other_event_schema_file_exists` (edited on the lead's grant) allows `event_row`, `event_<kind>` for each kind registered in `kinds.d/*.json`, and a family's `event_<prefix>_<field>` when `<field>` is a property of that file's schema and registered kinds start with `<prefix>.`; W0's `event_run_created` and `event_run_status` keep their names | M1's fixed list of seven kinds plus the row; rename `event_run_status` per kind | the lead's ruling: derive the set from the registered kinds plus each file's schema; one schema serves the eight `run.<status>` kinds | the fixed list, extended by hand per milestone | open |
| B-37 | 2026-11-05 | M1's `test_the_account_budget_settings_are_seeded`, `test_clones_do_not_share_data` and `_second` (edited on the lead's grant, DECISIONS L-55) expect 0012's seeds exactly: the settings are the two budgets plus `projects.default = "chat"`, the projects are `('chat', 'Chat', 'redacted')`, nothing else | tolerate any extra row; filter `chat` out | the lead's ruling: check the seeds explicitly, then assert nothing else exists | — | open |
| B-38 | 2026-11-05 | The card fold: a step event without `attempt` keeps the chip's attempt; each step event sets `degradation` from its own data (none when absent); a wait (`gate.opened`, `question.asked`) on a step not seen yet starts from `ready`; a wait end only acts on a chip in that wait; a field of the wrong type (a bool for a number included) is absent; the fold's input is `CardEvent(seq, kind, step_id, attempt, data)`, the columns it reads | keep a degradation across attempts; fold `EventRow` | §8.3: "attempt from the row; degradation from `data.degradation`"; a new attempt is a fresh chip; `cards.py` stays free of `events.listen`'s psycopg | carry the degradation | open |
| B-39 | 2026-11-05 | An ETA whose `basis` is neither `history` (with `n`) nor `prior` renders without the parenthesis; `problem_card` and `notice` are scrubbed then cut like the progress card; `contracts/golden/progress_card.v1.json` was written by hand from §8.3 by a script whose texts are literals (only the sha is computed) | the code writes the golden | M1's goldens are written from the contract, not by the code (`tests/plan/test_conditions.py`) | — | open |
| B-40 | 2026-11-05 | An outbox row whose kind is neither `tg.send` nor `tg.edit`, or whose payload does not validate, is settled `dead` with `{"error": {"type", "message"}}` and logged at error, never sent | leave it pending | §6.3 sorts only the Bot API call's errors; a row that can never be sent must not be retried, and `dead` shows in `/status` | — | open |
| B-41 | 2026-11-05 | The consumer groups rows by chat, a `tg.edit` by kind under the owner's chat (owner only means one chat), so a send and its later edit keep id order; a row of a chat that `RetryAfter` blocked is deferred by what is left of the block (not sent, not counted); an edit by kind matches the newest live `tg_messages` row of that kind and each id the target names (an id it leaves out matches any) | resolve every target before grouping | the resolution can change inside one batch (the send records the target its edit needs) | — | open |
| B-42 | 2026-11-05 | The card follower: a card replies to nothing; at start it also reads runs updated in the last 5 minutes, so the first poll knows a terminal run that gets no card; a card leaves memory once its terminal render is shown (a later event follows it again from the database); a `TelegramError` outside §6.3's classes drops the run like `Forbidden`; a card send that timed out may arrive twice (at least once, as M2a-D4) | reply to the request; keep cards in memory | §8.4 names no reply; memory stays bounded by the runs in progress | — | open |
| B-43 | 2026-11-05 | `serve()` signals exits 2, 3 and 70 by raising `ServeExit(code, message)` (its return type is `None`); `cli_serve` maps it and prints the message to stderr, `GatewayConfigError` and `DbConfigError` give 2, a Ctrl-C before the gateway's handler gives 0. SIGINT and SIGTERM use `signal.signal` (the Windows selector loop has no `add_signal_handler`), main thread only; a clean stop gives polling and the consumer's batch up to 10 s, then cancels the rest. A failed "back" message, or a failed confirming `getUpdates` at a clean stop, is logged, not fatal; each shutdown step that fails is logged and the next one still runs. `HeartbeatDetail.started_at` is the database's `now()` at start; the previous heartbeat is read before this gateway's first beat; `/status` answers with the postgres line when the database is unreachable instead of stopping the gateway | return an exit code from `serve` | the contract's signature; a stop must not fail on a message nobody needs | — | open |
| B-44 | 2026-11-05 | The lead's review of 2b31eec..5a92dde (DECISIONS L-56), applied and stated in contract §6.2, §6.3 and §9.2: a `psycopg.OperationalError` from any gateway task (a handler's included) sends the lost-database message once per process and exits 70, through one helper shared with the probe; a refused `track` insert runs in a savepoint, is logged and the row settles `done` with `track_error`; a payload that is not an object is read as `{}` for grouping and settled `dead`; `RetryAfter` waits at most 86400 s (the settle delay and the chat block) | exit 1 on a task's `OperationalError`; leave the row in flight | each of the four left the owner untold or a row re-sent or crash-looping forever | — | open |
| B-45 | 2026-11-05 | Found by B-44's outage test (it hung about one run in four): when a task is cancelled during a query on a connection whose backend is gone, psycopg raises `OperationalError` instead of `CancelledError`, and the health watcher's and the heartbeat's log-and-go-on handlers swallowed the gateway's shutdown cancel, so `serve()` waited forever instead of exiting 70. `heartbeats.raise_if_cancelling()` (re-raise when `task.cancelling()`) now runs first in each of those four handlers; a hermetic test per loop fails without it | bound the shutdown wait and leave the task running | a leftover task would hang `asyncio.run`'s own final cancel too | — | open |

## Evidence

- `docs/notes/M2a-evidence/ddl_check.py` and its output `ddl_check.out.txt`: migrations 0001-0012 on
  `pgvector/pgvector:0.8.7-pg17` (PostgreSQL 17.11) with psycopg 3.3.6, on the throwaway server `dsa-test-pg` (database
  `dsa_t_m2a_ddlcheck`, dropped afterwards): every check passes (the output's last line gives the count), the gateway's
  statements under `SET ROLE dsa_gateway`. Re-run after the pre-build review's SQL change (0010).
- python-telegram-bot 22.8 against a fake Bot API behind `httpx.MockTransport` (`HTTPXRequest(httpx_kwargs=…)`): sends,
  "message is not modified" as `BadRequest`, a 429 as `RetryAfter` with an `int` `retry_after`; the token is in every
  URL path (isolated overlay, nothing added to the lock but the pin itself).
- ARGUS sources read at `AlbertHakobyan070/argus-research-bot@44f7076`: `bot/common.py`, `bot/progress.py`,
  `bot/app.py`, `tests/test_bot.py`, `tests/test_bot_markdown_fallback.py`, `tests/test_progress_bus.py`.

## Owner actions

1. **Review the decisions above** (all `open`), in particular M2a-D4 (a duplicate chat message after a crash, never a
   lost one), M2a-D8 (setup mode), M2a-D9 (attachments wait in the inbox) and M2a-D14 (the `chat` project is
   `redacted`).
2. **🖐 Live checks L1-L5** (contract §14) with the lead, in one sitting: the lead stops its own poller first, because
   one token allows one poller.

## Pre-build review of the contract

A bounded adversarial review read the freeze `981e3db` before the build: four lenses (fidelity to the sources, safety,
security, implementability), every finding checked by a verifier asked to refute it. Of the findings, 13 were refuted
and the rest kept (10 major). Fixed in the contract, the SQL and the evidence script:

| Area | Finding (severity) | Fix |
|---|---|---|
| §4.4, §12 | nudges ran after the settle, so the `taken` phase protected none and §12's kill test could not pass (major, four findings) | one transaction per command, nudges after it (M2a-D11) |
| §4.4 | a command re-applied after a crash reported a result computed from later state; `already` start_run had no text (major) | M2a-D11; a `start_run` that settles `ok` gets no notice |
| §4.4 | the frozen `Handler` type could not return nudges (major) | `Applied(result, nudges)` |
| §5.3 | a lost or failed `cancel_step` silently turned `cancel now` into a drain (major) | the pump's sweep (M2a-D13) |
| §5.3 | a `StartStep` computed before a cancel could still start a step after it (major) | M2-4's `start_step` raises `RunNotStartable` (§15) |
| §4.3 | the bot told the owner to type `/continue …K7Q2ZX`, which the grammar rejected (major, two findings) | the ellipsis is stripped (M2a-D15) |
| §9.2 | PTB's `Updater` confirmed updates before their command rows existed (major) | own polling loop (M2a-D25) |
| §9.2, §12 | a polling 409 never reached the error handler; the fake answered neither `getUpdates` nor `deleteWebhook`; `serve()` had no transport seam (minor, three findings) | M2a-D25; `FakeBotApi` gains both and `conflict`; `serve(make_request=…)` |
| §4.4 | two pumps could overlap while the first one's lock session ended (minor) | every command transaction on the lock connection |
| §4.4 | `created_ms` rounding was unpinned (minor) | floored in SQL |
| §5.1, §5.4 | `continue` moved a run without a plan to `running` (minor, two findings) | M2a-D26 |
| §5.1 | lifecycle events carried `telegram:<id>`, outside M1's actor set (minor, two findings) | M2a-D27 |
| §4.4 | `PumpContext.owner_chat` contradicted §4.5 (minor, two findings) | removed |
| §11, §6.2 | `Track`/`TgTarget` allowed `progress`, so an outbox row could fight the card follower (minor, two findings) | kind removed |
| §6.2 | a `tg.edit` behind a retrying `tg.send` went dead after about 20 s (minor) | `defer` for up to 1 hour |
| §6.2, §10.3 | counter names differed; a restart hid dead rows (minor, two findings) | counter keys fixed; M2a-D28 |
| §6.3 | the error table did not say that `BadRequest` subclasses `NetworkError` (minor, two findings) | first match wins, stated |
| §8.2 | cards sent event and exception text unscrubbed (minor) | `scrub_text(…, secrets={})` on every card text |
| §8.3, §11 | rounding, cut and suffix order were open, and wave-1 packages needed tables owned by others (minor, two findings) | `cut_chars`, `fmt_duration`, `fmt_usd`, `RUN_GLYPH`, `RUN_LABEL`, `short_ref`, `STALE_AFTER_S` in `payloads.py` (M2a-D20) |
| §8.4 | a network blip in the card follower ended the gateway (minor) | §6.3's classes, retried without a row |
| §9.3 | groups were left only on the join, which Telegram drops after 24 h (minor) | leave on any non-private update (M2a-D8) |
| §9.5 | strangers' callbacks were answered (minor) | never answered |
| §9.5 | the stale-orchestrator reply used one stale read (minor) | absent or announced down only (M2a-D16) |
| §9.8 | JSON log redaction ran after encoding (minor) | scrub before encoding |
| §10.4 | the two-tick debounce had no margin and probes delayed the beat (minor) | M2a-D18 |
| §10.4 | a failed `notify` killed the gateway; `announced_down` could be forgotten across a restart (minor, two findings) | `tick()` never raises; `on_change` beats at once; watcher built before the heartbeat |
| §9.2 | a postgres outage was never announced (minor) | M2a-D30 |
| §10.6 | M0's doctor cases contradicted the new `postgres` rule; `PWD` counted as a short secret (minor, two findings) | outcomes per §10.6; `PWD`/`OLDPWD` excluded |
| §4.1 | other producers could write `tg:` dedupe keys and swallow the owner's commands (minor) | prefixes reserved; the api's `api:` prefix goes to the lead |
| §9.4 | `/runs` dropped PRD §6's ETA without a decision (minor) | M2a-D29 |

Not for M2a, sent to the lead: M1's `SECRET_NAME` ends in `PWD`, so the scrubber also treats the shell's `PWD` and
`OLDPWD` (paths, often 8 characters or more) as secrets and redacts the working directory from logs (M1-7's
`redact.py`).

## Build log

Implementer run on 2026-11-04 (Sonnet 5.5), hermetic only: no Docker command, one pytest process at a time, no subagents. M1's
Close is merged (e72bf41).

### Baseline (before any M2a code)

`uv run pytest -q -p no:cacheprovider` on e72bf41: **4 failed, 2806 passed, 21 skipped, 9 deselected, 8 xfailed** in 244 s.

- **The baseline run called the Docker CLI.** The suite's `-m 'not live'` does not deselect `pg` tests, and the `pg_server`
  fixture (`tests/db/pg_support.py`) runs `docker inspect` and `docker port` on the throwaway container `dsa-test-pg` (and
  `docker start` / `docker run` when it is down). The run therefore touched that container: it created and dropped its own
  scratch databases there. It did not touch the owner's compose project. The brief said Postgres and Docker tests stay skipped; the
  brief's own command does not skip them. Every pytest run after it used `-m "not pg and not live"`.
- 3 failures are **M1's tests broken by migration 0012** (the seeds of this contract), in files M2a does not own:
  `tests/db/test_ddl_behaviour.py::test_the_account_budget_settings_are_seeded` (expects exactly the two budget settings; 0012 adds
  `projects.default`) and `tests/db/test_pg_fixtures.py::test_clones_do_not_share_data` / `..._second` (expect `core.projects` to
  be empty in a fresh clone; 0012 seeds `chat`). One-line fixes each; handed to the lead.
- 1 failure is in the M0 prototype: `prototypes/bakeoff/proto_reconciler/tests/test_reconciler_criteria_hermetic.py::
  test_each_seeded_fault_fails_its_criterion[6-no_fence-...]` (`run.fenced by it ['load']` where `[]` is wanted, a lease-kill
  timing case). Not investigated; not M2a's.

### Packages

| Package | Commit | Hermetic tests | Not run |
|---|---|---|---|
| W0 `payloads.py` + 16 schemas | d67a23e | `tests/test_payloads.py`: 53 | — |
| M2-1 gateway handlers, config, callbacks, inbox, store; `logs.py` | 479c60a | `test_logs` 15, `test_callbacks` 35, `test_inbox` 48, `test_handlers` 72 (over `fakebot.py`) | `test_gateway_sql.py` (9, `pg`) |
| M2-3 commands and lifecycle: `ids.py`, `outbox.py`, `engine/lifecycle.py`, `engine/commands.py` | b3f6e28 | `test_ids` 20, `test_lifecycle` 93 (on `FakeWorld`), `test_commands` 93, `test_m2a_sql` 2 (the migrations' pinned sha256) = 208 | **138 `pg`**: `test_lifecycle` 70, `test_commands` 38, `test_m2a_sql` 24 (every check of `ddl_check.py`), `test_pump_crash` 6 (kill -9, with `pump_child.py`). All pass on `dsa-test-pg` (2026-11-05, after the lead's review fixed the `test_lifecycle` fixture wiring, which had errored every `pg` case under pytest-asyncio 1.4) |
| M2-6 health and doctor: `health/` (`heartbeats`, `status`, `watcher`, `probes`, `doctor`), `cli_doctor.py`, the doctor part of `cli.py` | this package's commit | `test_status` 9, `test_heartbeats` 7, `test_watcher` 13 (one each for B-45's cancel), `test_probes` 18, `test_doctor` 25 (M0's `tests/test_cli_doctor.py` cases moved here, the file deleted) = 72 | **1 `pg`**: `test_heartbeats` 1 (`beat` and `read_health` under `SET ROLE dsa_gateway`), passes on `dsa-test-pg` (2026-11-05) |
| M2-2 cards, outbox consumer, card follower, assembly: `gateway/cards.py`, `outbox_consumer.py`, `app.py`, `cli_serve.py`, `contracts/golden/progress_card.v1.json` | f39ae68, ab172f4, bcd43ac and the assembly's commit | `test_cards` 20 (the golden's nine cases among them), `test_outbox_consumer` 3, `test_app` 5 (`dsa serve gateway`'s exit mapping; a start with postgres down makes no Bot API call) = 28 | **43 `pg`**: `test_outbox_consumer` 20 (B-44's refused track, payloads that are not objects and the one-day cap among them), `test_outbox_crash` 2 (kill -9 before and after the send, with `consumer_child.py`), `test_card_follower` 12, `test_app` 9 (end to end; exits 2, 3, 70, the last also with every backend dropped; "back"; setup mode; unconfirmed updates; `Conflict`), every statement as `dsa_gateway`. All pass on `dsa-test-pg` (2026-11-05) |

M2-6 was finished on 2026-11-05 by the M2a session (Opus 5.5) after the PC restart left it half written (`heartbeats.py` only),
following a merge of `milestone/M0` at 267345a (8876607; one TRD conflict, the callback line, resolved to this branch's text).
Suite after M2-6, `uv run pytest -q -p no:cacheprovider -m "not pg and not live"`: **1 failed, 2950 passed, 18 skipped, 495
deselected** in 175 s. The failure is `tests/events/test_models.py::test_no_other_event_schema_file_exists` (M1-5's file): it
allows only M1's `event_*.v1.json` schemas, and W0 (d67a23e) added `event_run_created.v1.json` and `event_run_status.v1.json`,
the names §11 gives `RunCreatedData` and `RunStatusData`. Handed to the lead (M1's test or the two file names must change).

### Decisions taken during the build

Taken while building; the table of them is under "Decisions taken without the owner, and why" (subsection "Build").

## Live acceptance

Filled in when the build lands (contract §14).

## Open items, for M2b

M2a is done (W0, M2-1, M2-3, M2-6, M2-2; merged into `milestone/M0` as 88d6727 and 3e50492, DECISIONS L-55, L-56). M2-4
has no frozen contract: the lead has a dsa-architect freeze `docs/contracts/M2b.md` (2026-11-05). What the M2a track
knows that is not written elsewhere:

1. **Open questions for the M2b freeze**, as sent to the lead:
   1. `cancel_step` from the pump's process, which holds no run lease and so cannot pass the fence: an unfenced
      `UPDATE` of the attempt's status, or the driver's own sweep (M2a §4.4 step 4 re-issues `cancel_step` every
      `poll_s` for draining runs with mode `now`; `tests/engine/test_commands.py`'s fake `Substrate` marks the attempt
      cancelled as M1 §9.3 says).
   2. What `reconcile` does while there is no `schedule()` (M3-3): wake the worker loop for that run, through a
      NOTIFY.
   3. Where the worker loop and `dsa serve orchestrator` live: the plan gives M2-4 only `substrate_reconciler.py` and
      `tests/engine/test_substrate_runs.py`; `cli_serve.py` (M2-2) registers only `gateway`, and its docstring says M2b
      adds `orchestrator`.
   4. The advisory-lock keys of the resource-class slots (ADR-0001 item 9) and the lease probe's `os._exit(70)`
      (item 1).
2. **Already in place:** the first M2-4 obligation of M2a §15 is met. M1-7's skeleton raises `RunNotStartable` in
   `start_step` (M1 §9.4 step 3), with contract case 17. Still open: `cancel_step` and `reconcile`, whose contract
   cases 9 and 11 are strict xfails on the reconciler, and `run.failed.reason` from the journal's scrubbed
   `error.message`.
3. **Cancellation through psycopg (B-45):** a task cancelled during a query on a connection whose backend is gone gets
   `OperationalError`, not `CancelledError`. Every log-and-go-on handler in the orchestrator's loops must call
   `ds_agents.health.heartbeats.raise_if_cancelling()` first, or a shutdown after an outage hangs, and so does
   `asyncio.run`'s own final cancel.
4. **Patterns from the gateway that the orchestrator can reuse:**
   - `gateway/app.py`'s exits (`ServeExit` 2, 3 and 70; any task's `OperationalError` is a lost database, B-44).
   - Signals through `signal.signal`: the Windows selector loop has no `add_signal_handler` (B-43).
   - A database-clock `started_at` in the heartbeat.
   - Tests that run a whole service as its role by appending `options='-c role=<role>'` to `DSA_DB_URL`
     (`tests/gateway/test_app.py`).
   - `health/probes.py` is synchronous: the orchestrator runs it with `asyncio.to_thread`, in a task of its own, and
     hands the latest results to its heartbeat (§10.5).
5. **PTB 22.8 warns from its own `RetryAfter` constructor** (`PTBDeprecationWarning`: `retry_after` becomes a
   `timedelta`). The suite shows these warnings. `PTB_TIMEDELTA=true` in the gateway's environment (M2-7) would opt in
   early; `outbox_consumer._retry_after_s` already accepts both types.
6. **Not run by the M2a track:** contract §14's S2 lints `src tests prototypes scripts`, and the track ran `src tests`.
   The live checks L1-L6 are the lead's, with the owner.
