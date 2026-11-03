# M2a — the gateway, commands, cards, outbox and health: notes

Branch `claude/milestone-m2a-98aee9`. Contract: `docs/contracts/M2a.md`. Work packages M2-1, M2-3, M2-6, then M2-2 of
`docs/IMPLEMENTATION_PLAN.md` §M2, as split by `docs/blueprints/SCHEDULE.md` (A1).

Status: contract frozen (this commit); the build waits for M1's build commit; review and live acceptance follow, and are
recorded below as they land.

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
| M2a-D5 | 13:30 | The gateway reaches the outbox only through three `SECURITY DEFINER` functions (gateway consumer, `L1`), and sends only to the owner's chat | row-level security plus column grants; direct grants | TRD: "outbox access only through `core.outbox_take('gateway', …)`"; M1 withheld outbox grants; refusing other chats stops an injected outbox row from messaging a third party | a migration replacing the functions | open |
| M2a-D6 | 13:30 | The gateway is a singleton (advisory lock `dsa:gateway`); no lease logic while it runs, recovery at start | lease expiry re-takes rows | with leases, a gateway stalled by a PC sleep re-takes its own in-flight row on wake and sends it twice; one poller per token is Telegram's rule anyway | lease-based re-take in `outbox_take` | open |
| M2a-D7 | 13:30 | Dead = `failed` with `next_attempt_at = 'infinity'`; network errors retry without limit (300 s cap); `RetryAfter` defers without counting and blocks only its chat | an attempts cap for network errors; a new status | the DDL's `outbox_due` index already treats `failed` as retryable, so infinity needs no migration; a PC offline for hours must not lose messages | change `outbox_settle` | open |
| M2a-D8 | 13:30 | Setup mode: without `DSA_TELEGRAM_ALLOWED_USER_ID`, only `/whoami` answers | answer `/whoami` to anyone always; never | TELEGRAM_PC_LINK step 2 uses `/whoami` to find the id; TRD Security drops everyone else; answering only before an owner is configured satisfies both | change §9.3 | open |
| M2a-D9 | 13:30 | Attachments ≤ 20 MiB go to `inbox/<date>/<message_id>_<name>` plus an `ingest` row with no handler yet | refuse attachments until ingest exists; ingest in M2a | M2-1's acceptance is "attachments → inbox"; ingest (hashing into the CAS, attaching to a project) belongs to the data tools; the owner is told the file waits | register an `ingest` handler | open |
| M2a-D10 | 13:30 | The pump takes only kinds it has a handler for; others wait as `new` | reject unknown kinds at once | a later piece then processes rows written before it landed (attachments sent today); rejecting would lose them | reject in `CommandPump` | open |
| M2a-D11 | 13:30 | Singleton pump, take → apply → settle, `taken` rows re-applied at start; run id derived from the command id | one transaction per command; random run ids | the substrate nudges must run after the commit; a crash after the commit would lose them without the `taken` phase; a derived id makes `start_run` idempotent | — (structural) | open |
| M2a-D12 | 13:30 | Cancel `drain` (default: running steps finish) and `now` (`cancel_step`: the call in flight finishes) | drain only; preempt only | FR-64, SPEC §6 and ARGUS say the current *step* finishes; the plan's M2-3 line says the current *call*; TRD's `cancel_step` preempts at the next call boundary; two modes cover both | drop a mode from §5.3 | open |
| M2a-D13 | 13:30 | `reconcile` and `cancel_step` are nudges after the commit; M2-4 must find runs without them | call them inside the transaction | they open their own connections; the rows are the truth, so a lost nudge only delays | — | open |
| M2a-D14 | 13:30 | Project `chat` with data policy `redacted`; provisional tier `T0` | `cloud_ok`; a nullable tier | `core.runs.project_id` and `tier` are NOT NULL; `redacted` keeps raw rows out of prompts until the owner chooses (privacy first); intake classifies first under T0 caps | `UPDATE core.projects`; a migration | open |
| M2a-D15 | 13:30 | Run refs: the full id or ≥ 6 trailing ULID characters | full id only | a 30-character id is hard to type on a phone; 32^6 combinations make a collision unlikely, and an ambiguous match is rejected, never guessed | change `resolve_run` | open |
| M2a-D16 | 13:30 | Outcomes reach the owner as outbox notices `cmd:<id>`; the gateway replies itself only for its own commands, and warns when the orchestrator is stale | the gateway validates and answers | the gateway holds no run state (TRD); the pump is the one place that applies the rules | — | open |
| M2a-D17 | 13:30 | Health = the freshest instance's heartbeat, stale after 45 s (3 × 15 s); probes run in the orchestrator | the gateway probes | provider keys and the Noetrix token live only in the orchestrator (TRD Services); a restarted service has a new pid, so old rows must not count | change `STALE_AFTER_S` / `read_health` | open |
| M2a-D18 | 13:30 | Down is announced after two consecutive stale ticks; state kept in the gateway's heartbeat `detail` | announce at once; keep state in memory | after a PC sleep every heartbeat is old for a moment (inside the VM a monotonic clock does not advance across suspend, so a gap test is unreliable); SPEC §12 asks for one message per transition, across restarts too | change the watcher | open |
| M2a-D19 | 13:30 | Doctor's new checks and their fail/warn rules (clock 2 s / 60 s; Noetrix and ARGUS warn; all providers down fails; short secrets fail) | everything fails; everything warns | SPEC §13: Noetrix and ARGUS down are named degradations, not outages; M1 §9.6 calls a short secret a configuration error | edit §10.6 | open |
| M2a-D20 | 13:30 | `app.py` and `cli_serve.py` belong to M2-2; `payloads.py` is transcribed at W0 | the plan's map (`app.py` in M2-1) | the assembly needs M2-2's and M2-6's modules, and wave-1 packages run in parallel, so a shared model file must exist before them | reassign in §13 | open |
| M2a-D21 | 13:30 | Ask for `cli.py` and `tests/test_cli_doctor.py` to be handed to M2-6 | keep doctor in `cli.py` | M1 §10.1 says M2-6 moves it; both files belong to closed or closing pieces (SCHEDULE rule 6) | the lead declines; doctor stays in `cli.py` | open |
| M2a-D22 | 13:30 | Spend from the view `core.run_spend` | sum `llm.call` events | M1 §8.2 offloads event data over 8 KB to the CAS (the Noetrix driver's records can be that large), so the events can lose `usd` | drop the view | open |
| M2a-D23 | 13:30 | `tg_messages.gone_at`, `created_at`, one progress card per (chat, run) | a sentinel sha; no constraint | a database constraint instead of application checks; ARGUS never edits a gone card again | a migration | open |
| M2a-D24 | 13:45 | `GRANT SELECT (dedupe_key) ON core.commands TO dsa_gateway` | the untargeted `ON CONFLICT DO NOTHING` | measured on 17.11: the targeted form is refused without `SELECT`; the untargeted one would swallow any unique index added later (M1's `step_one_live` lesson); the column grant keeps payloads unreadable | revoke and use the untargeted form | open |

## Evidence

- `docs/notes/M2a-evidence/ddl_check.py` and its output `ddl_check.out.txt`: migrations 0001-0012 on
  `pgvector/pgvector:0.8.7-pg17` (PostgreSQL 17.11) with psycopg 3.3.6, on the throwaway server `dsa-test-pg` (database
  `dsa_t_m2a_ddlcheck`, dropped afterwards): 55 of 55 checks pass, the gateway's statements under `SET ROLE dsa_gateway`.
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

## Live acceptance

Filled in when the build lands (contract §14).
