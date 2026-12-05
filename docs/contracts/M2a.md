# M2a frozen contracts: the gateway, commands, cards, outbox and health

Frozen before implementation, on branch `claude/milestone-m2a-98aee9` (`milestone/M0` at 94b18f3, then M1's reviewed
contract `d36bc64` merged at 6271cc4), by the M2a session acting as architect under the owner's delegation to the lead.
Every decision taken here without the owner is in `docs/notes/M2a.md`, "Decisions taken without the owner, and why".

M2a is the substrate-neutral half of M2 (`docs/blueprints/SCHEDULE.md`, amendment A1): work packages **M2-1, M2-3,
M2-6, then M2-2** of `docs/IMPLEMENTATION_PLAN.md` §M2. M2b (M2-4, M2-5, M2-7) waits for a passing `reconciler.json`
and is not frozen here. M2's exit criteria are checked when M2b closes.

Sources, in order: CONSENSUS (D2, D3, D12, D17), ADR-0001, ADR-0007, ADR-0010, `docs/contracts/M1.md` (binding for
everything M2a consumes), TRD (Telegram gateway, Run substrate's command pump, Events, Observability, Security, CLI),
SPEC §6, §11-§13, PRD §6, `docs/TELEGRAM_PC_LINK.md`, and ARGUS `src/argus/bot/common.py`, `progress.py`, `app.py`
and their tests at `AlbertHakobyan070/argus-research-bot@44f7076`.

**How to read this file.** Sections marked **Frozen** are binding: implementers match names, fields, types, defaults,
SQL, texts and behaviour exactly. A needed change goes back to the architect; one that touches a CONSENSUS decision needs
an ADR. Later pieces may *add* (a field with a default, a kind, a handler, a table) but never change what is here without
an ADR. The Scope phase of `build-milestone` does not rewrite frozen sections; it transcribes §13's work packages.

## 0. Decisions in this contract, at a glance

Each is recorded in full in `docs/notes/M2a.md`.

| # | Decision | Section |
|---|---|---|
| M2a-D1 | `python-telegram-bot>=22.8,<23` in `dependencies`, without extras (TRD pins `[ext]`); 22.8 is the latest 22.x (PyPI, 2026-06-12, Bot API 10.0) and requires `httpx>=0.27,<0.29`, our range | §2 |
| M2a-D2 | Every Telegram text is plain text (no `parse_mode`): ARGUS's Markdown failure class ("Can't parse entities") cannot occur, so its escaping helpers are not ported | §8.1 |
| M2a-D3 | Progress cards are rendered by the gateway from `core.runs`, `core.events` and the view `core.run_spend`; they never pass through the outbox. The outbox carries messages that other services originate (command notices, problem and result cards, later gate cards) | §6, §8 |
| M2a-D4 | Chat messages are outbox rows of side effect `L1`, delivered **at least once**: a crash between the send and its settlement re-sends (a duplicate is possible, a silent loss is not). L3/L4 keep TRD's at-most-once rule, which M2a does not serve | §6 |
| M2a-D5 | The gateway reaches the outbox only through four `SECURITY DEFINER` functions that serve consumer `gateway` and side effect `L1`; the consumer sends only to the owner's private chat and refuses any other `chat_id` | §3, §6 |
| M2a-D6 | The gateway is a singleton (advisory lock `dsa:gateway`), so its outbox needs no lease logic while running; in-flight rows of a dead predecessor are recovered at start | §6, §9.2 |
| M2a-D7 | A permanent delivery failure is `failed` with `next_attempt_at = 'infinity'` ("dead"); network errors retry without limit (backoff capped at 300 s); `RetryAfter` defers the row without counting an attempt and blocks only its chat | §6.3 |
| M2a-D8 | Setup mode: with `DSA_TELEGRAM_ALLOWED_USER_ID` unset, only `/whoami` answers (anyone, in a private chat). With it set, every other user is dropped and logged by id only, private chats only; any update from a chat that is not private makes the bot leave that chat | §9.3 |
| M2a-D9 | Attachments of at most 20 MiB are saved to `inbox/<UTC date of the message>/<message_id>_<safe name>` and recorded as an `ingest` command; M2a registers no `ingest` handler, so the command waits for the milestone that builds ingest, and the owner is told so | §9.6 |
| M2a-D10 | The command pump takes only kinds with a registered handler (M2a: `start_run`, `cancel`, `continue`); every other kind stays `new` until a later piece registers its handler | §4.4 |
| M2a-D11 | The pump is a singleton (advisory lock `dsa:command-pump`) and applies each command in one transaction on its lock connection: lock the row, apply, settle, notice, commit. A crash before the commit leaves the row `new` with nothing applied, so a command's result is always that of one apply; M2a never writes status `taken`; `start_run` derives its run id from the command | §4.4 |
| M2a-D12 | Cancel has two modes: `drain` (the default: no new step starts, running steps finish, state is kept; FR-64, SPEC §6) and `now` (`RunSubstrate.cancel_step` for each live attempt: the call in flight finishes and stays recorded, the attempt stops at its next call boundary). The plan's "drain finishes the current call" is `now` | §5.3 |
| M2a-D13 | `reconcile` (after `start_run` and `continue`) and `cancel_step` (after `cancel now`) are nudges issued after the commit; the database rows are the truth. A lost `reconcile` only delays: M2-4's worker loop finds runs in `created` (new and resumed) without one. A lost `cancel_step` is re-derived: on every tick the pump re-issues it for the live attempts of each draining run whose latest `run.draining` has mode `now` | §4.4, §15 |
| M2a-D14 | A default project `chat` (data policy `redacted`) and the setting `projects.default`; a run's tier is the forced tier, else a provisional `T0` until `run.classified` | §3, §5.2 |
| M2a-D15 | A run reference is the full run id or the last 6 or more characters of its ULID (a leading `…` or `...`, as the bot shows it, is ignored); without one, the single run the command can apply to, else an `ambiguous` rejection listing the candidates | §4.3 |
| M2a-D16 | The pump tells the owner every outcome through the outbox (dedupe key `cmd:<id>`); the gateway replies directly only to its own commands, and warns when the orchestrator is absent or announced down | §4.5, §9.5 |
| M2a-D17 | A service's health is its freshest instance's heartbeat: up while `beat_at` is at most 45 s old (database clock). Probes need keys, so they run in the orchestrator and travel in its heartbeat `detail`; the gateway's `/status` reads heartbeats only | §10 |
| M2a-D18 | Health-change messages are debounced: a service is announced down only after its stale observations span two intervals (three consecutive watcher ticks; the sleep rule), and probes never delay a beat; the announced state persists in the gateway's own heartbeat `detail`, written right after each announcement | §10.4 |
| M2a-D19 | `dsa doctor` keeps M0's checks, flags and exit codes and adds `schema`, `wsl_memory`, `volumes`, `clock`, `noetrix`, `argus`, `providers`, `secrets`, each with a fixed fail/warn rule | §10.6 |
| M2a-D20 | Ownership: `gateway/app.py` and `cli_serve.py` (the assembly) belong to M2-2, the last wave, not M2-1; the shared models and the display rules several packages need (glyphs, labels, formats, `short_ref`, `STALE_AFTER_S`) are in `ds_agents/payloads.py`, transcribed from §11 at the start of the build (W0); `ds_agents/ids.py`, `outbox.py` (M2-3) and `logs.py` (M2-1) are new | §11, §13 |
| M2a-D21 | M2-6 needs `src/ds_agents/cli.py` (M1-1's) and `tests/test_cli_doctor.py` (M0's) handed over under SCHEDULE rule 6 to move `dsa doctor` out of `cli.py`; granted by the lead (only the doctor command's code and its registration) | §13 |
| M2a-D22 | The gateway reads spend through a view `core.run_spend` (committed `llm_usd` per run), not through `llm.call` events, whose `data` may be offloaded to the CAS above 8 KB (M1 §8.2) | §3.2 |
| M2a-D23 | `core.tg_messages` gains `gone_at` and `created_at`, one progress card per (chat, run), and lookup indexes | §3.2, §7 |
| M2a-D24 | The gateway gets `SELECT` on the single column `core.commands.dedupe_key`, because `ON CONFLICT (dedupe_key)` needs it (measured); the untargeted form would swallow future unique indexes | §3.2 |
| M2a-D25 | The gateway polls `getUpdates` itself (PTB `Application` without an `Updater`) and moves the offset past an update only after its handler returned, so Telegram drops an update only once its command row is committed | §9.2 |
| M2a-D26 | `/continue` resumes a cancelled run to `created` (SPEC §6: `cancelled → queued`), so the driver's normal path takes it back to its real state; `paused` and `paused_quota` resume to `running` | §5.1, §5.4 |
| M2a-D27 | Lifecycle events carry an event actor derived from the command actor (`telegram:<id>` → `owner:<id>`), inside M1 §8.2's actor set | §5.1 |
| M2a-D28 | A dead outbox row gets `done_at`; `/status` shows the dead chat messages of the last 24 h, read through a fourth `SECURITY DEFINER` function, so a gateway restart does not hide them | §3.1, §10.3 |
| M2a-D29 | `/runs` shows status and spend but no ETA (PRD §6 lists it): no M2 piece emits `eta.updated`; the line gains the ETA with its producer | §9.4 |
| M2a-D30 | The gateway tells the owner directly when it loses its database (before exit 70) and when it comes back after its previous instance went stale, because the outbox lives in that database | §9.2 |
| M2a-D31 | A run is `awaiting_gate` only while none of its steps can start (today: the plan gate before the first approved revision); every other gate, question and replan proposal leaves the run's status as it is, so `running` loses `awaiting_gate` | §5.1 |
| M2a-D32 | Scheduler gates and AskOwner questions use M3a's slot-hashed ids; every other `gate_` or `q_` id follows the contract of the milestone that opens it; nothing reads a time from them | §5.5 |
| M2a-D33 | The golden failed run whose reason holds `Bearer abc…` uses a token of at least 16 `b64token` characters, because M1's scrubber leaves a shorter one in clear (M1 §9.6) | §8.3 |
| M2a-D34 | **Amendment 2026-11-08 (B-46, L-70).** Transient Telegram errors never end the gateway. Each startup call (`initialize`, `start`, `delete_webhook`, `set_my_commands`) is retried without limit: `RetryAfter` waits as told, `NetworkError` and `TimedOut` back off `min(300, 5 * 3^(n-1))` s; `BadRequest` and every other error propagate; a stop during a wait ends `serve` cleanly; one ERROR after 15 min of cumulative waiting. `_poll` waits out `RetryAfter` without confirming the offset. Cause: 4 exits in 40 s on 2026-11-08 09:19Z. Rev: a startup budget after which the gateway exits 1 | §9.2 |

## 1. What M2a consumes (M1's build)

Code written in M2a uses only these M1 interfaces, exactly as `docs/contracts/M1.md` freezes them:

| From | Used for |
|---|---|
| `ds_agents.db.pool`: `conninfo_from_env`, `describe`, `connect`, `make_pool` | every connection; services call `conninfo_from_env("DSA_DB_URL")` (M1 §5.1) |
| `ds_agents.db.migrate`: `discover`, `migrate` | `dsa doctor`'s `schema` check; the migrations of §3 run through it |
| migrations 0001-0005 (DDL, `core.append_event`, NOTIFY triggers, roles, kinds v1) | the tables of §3-§7 |
| `ds_agents.events.append.append_event` | every event M2a appends (M1-D24: from M2 on, callers use the wrapper) |
| `ds_agents.events.listen.EventRow` | the rows the card fold reads |
| `ds_agents.plan.canonical.digest`, `ds_agents.plan.ir.Frozen`, `Json` | render sha256 (§8.2) and the models of §11 |
| `ds_agents.engine.substrate`: `RunSubstrate`, `SubstrateError`; `substrate_fake.FakeSubstrate` | `cancel_step`, `reconcile`; the pump's and lifecycle's tests |
| `ds_agents.redact.scrub_text`, `secret_values`, `SECRET_NAME` | log redaction (§9.8), card texts (§8.2), error texts, the doctor's `secrets` check |
| `ds_agents.config.paths()` (`inbox`, `home`) | attachment storage, the doctor's `home` check |
| `tests/conftest.py` fixtures `pg_server`, `pg_template`, `pg_dsn`, `pg_conn`, the `pg` marker, the Windows selector-loop hook | every database test (M1 §3.2-§3.3) |

Event kinds: M2a appends only kinds in v1 (`run.created`, `run.draining`, `run.cancelled`, `run.resumed`), so it adds no
`events/kinds.d` file. A later need for a kind follows M1 §8.1 (`events/kinds.d/M2a.json` plus a migration in 0010-0014).

**Build gate.** No M2a code is written before M1's build commit is on `claude/milestone-m1-7bda7d` and merged here. The
contract, the migrations of §3 and their evidence are written and reviewed before it.

## 2. Packaging (Frozen)

- `pyproject.toml` `dependencies` gains `"python-telegram-bot>=22.8,<23"` (resolved 22.8; `uv.lock` re-locked at this
  freeze). No extra: the job queue, rate limiter, webhooks and callback-data cache are not used (M2a-D1).
- Verified at this freeze with an isolated overlay (`uv run --isolated --with python-telegram-bot==22.8`):
  `telegram.request.HTTPXRequest(httpx_kwargs={"transport": httpx.MockTransport(handler)})` serves every Bot API call
  from a handler (the token appears in each URL path, `/bot<token>/<method>`); a 429 response with
  `parameters.retry_after` raises `telegram.error.RetryAfter` whose `retry_after` is an `int` (a `timedelta` when
  `PTB_TIMEDELTA` is set: code reads both); a 400 "message is not modified" raises `telegram.error.BadRequest`.
- No other new dependency.

## 3. Database (Frozen)

Migrations `0010`-`0012`, inside M2a's range 0010-0014 (SCHEDULE A3). They **are the SQL files committed with this
contract**, validated on the pinned `pgvector/pgvector:0.8.7-pg17@sha256:7d0a4146…` by
`docs/notes/M2a-evidence/ddl_check.py` (output `ddl_check.out.txt`). No work package edits them; M2-3's tests pin each
file's LF-normalised sha256 as committed.

| File | Holds |
|---|---|
| `src/ds_agents/db/migrations/0010_outbox_gateway.sql` | `core.outbox_take`, `core.outbox_settle`, `core.outbox_recover`, `core.outbox_dead_count` (§3.1) and their grants |
| `0011_gateway_reads.sql` | `core.tg_messages` columns, CHECK and indexes; the view `core.run_spend`; its grant (§3.2) |
| `0012_chat_project.sql` | the project `chat` and the setting `projects.default` (§3.3) |

### 3.1 The gateway's outbox functions (`0010`)

`SECURITY DEFINER`, `SET search_path = pg_catalog, pg_temp`, every name schema-qualified. `EXECUTE` revoked from
`PUBLIC` and granted to `dsa_gateway`; `dsa_orchestrator` has it through M1's default privileges. They serve only rows
with `consumer = 'gateway'` **and** `side_effect = 'L1'`.

```sql
core.outbox_take(p_consumer text, p_limit integer, p_lease_s integer) RETURNS SETOF core.outbox
    -- p_consumer must be 'gateway' (else SQLSTATE 22023); p_limit 1..100; p_lease_s 10..3600 (else 22023).
    -- Takes up to p_limit rows with status pending or failed and next_attempt_at <= now(), in id order,
    -- FOR UPDATE SKIP LOCKED (a MATERIALIZED CTE, so the LIMIT is applied once); sets status 'in_flight',
    -- attempts + 1, lease_until = now() + p_lease_s; returns them ordered by id.
core.outbox_settle(p_id bigint, p_outcome text, p_delay_s integer, p_result jsonb) RETURNS boolean
    -- Only a row that is in_flight (else returns false and changes nothing). p_outcome:
    --   'done'  -> status done, done_at now(), result p_result
    --   'retry' -> status failed, next_attempt_at now() + p_delay_s, result p_result
    --   'defer' -> status pending, attempts - 1 (not counted), next_attempt_at now() + p_delay_s, result p_result
    --   'dead'  -> status failed, next_attempt_at 'infinity' (never taken again), done_at now(), result p_result
    -- lease_until is cleared in every case. Any other p_outcome, or p_delay_s outside 0..86400 for retry and defer,
    -- raises SQLSTATE 22023.
core.outbox_recover(p_consumer text) RETURNS integer
    -- p_consumer must be 'gateway'. Every in_flight row goes back to pending, next_attempt_at now(), lease_until
    -- NULL; returns the count. Called once at gateway start, after the singleton lock (§9.2).
core.outbox_dead_count(p_consumer text) RETURNS bigint
    -- p_consumer must be 'gateway'. The dead rows (failed, next_attempt_at 'infinity') settled in the last 24 hours
    -- (done_at > now() - 24 h), for /status (§10.3; M2a-D28).
```

The `outbox` NOTIFY trigger of `0003` fires for each of these updates that leaves the row `pending` or `failed`; a
listener re-reads the table, so a wake-up that finds nothing due is harmless.

### 3.2 Gateway reads (`0011`)

```sql
ALTER TABLE core.tg_messages
    ADD COLUMN gone_at timestamptz,                         -- the message no longer exists or can no longer be edited
    ADD COLUMN created_at timestamptz NOT NULL DEFAULT now(),
    ADD CONSTRAINT tg_messages_progress_has_run CHECK (kind <> 'progress' OR run_id IS NOT NULL);
CREATE UNIQUE INDEX tg_messages_progress_run ON core.tg_messages (chat_id, run_id) WHERE kind = 'progress';
CREATE INDEX tg_messages_run ON core.tg_messages (run_id, kind) WHERE run_id IS NOT NULL;
CREATE INDEX tg_messages_gate ON core.tg_messages (gate_id) WHERE gate_id IS NOT NULL;

CREATE VIEW core.run_spend AS                               -- committed LLM spend per run (M2a-D22)
    SELECT run_id, sum(qty) AS usd FROM core.ledger WHERE kind = 'llm_usd' AND phase = 'commit' GROUP BY run_id;
GRANT SELECT ON core.run_spend TO dsa_gateway;              -- dsa_api reads it through M1's default privileges

GRANT SELECT (dedupe_key) ON core.commands TO dsa_gateway;  -- M2a-D24: ON CONFLICT (dedupe_key) needs it
```

The gateway still has no privilege on `core.ledger`; the view runs with its owner's rights. `INSERT … ON CONFLICT
(dedupe_key) DO NOTHING` infers its arbiter index from the column, and PostgreSQL 17.11 refuses it without `SELECT` on
that column (measured at this freeze); the untargeted `ON CONFLICT DO NOTHING` needs no `SELECT`, but it would also
swallow a conflict on any unique index a later migration adds (M1 §9.4's lesson), so the target stays and the grant
covers that one column only: `payload`, `id` and every other column stay unreadable to the gateway.

### 3.3 Seeds (`0012`)

```sql
INSERT INTO core.projects (id, title, goal, data_policy)
VALUES ('chat', 'Chat', 'Questions and requests sent in Telegram without a project', 'redacted')
ON CONFLICT (id) DO NOTHING;
INSERT INTO core.settings (key, value, updated_by) VALUES ('projects.default', '"chat"'::jsonb, 'migration:0012')
ON CONFLICT (key) DO NOTHING;
```

`redacted` means no raw rows enter a prompt (CONSENSUS D17); the owner can change it (M2a-D14).

### 3.4 Grants M2a relies on (M1's `0004`, unchanged)

The gateway: `SELECT` on `runs`, `events`, `gates`, `questions`, `settings`, `heartbeats`; `INSERT` on `commands`
(`INSERT … ON CONFLICT (dedupe_key) DO NOTHING`, with §3.2's column grant; it reads the row count, never `RETURNING`);
`INSERT`/`UPDATE` on `heartbeats`; all on `tg_messages`; plus §3.1 and §3.2. Every SQL statement the gateway runs is
tested under `SET ROLE dsa_gateway` (§12). The pump and lifecycle run as `dsa_orchestrator` (all privileges on `core`).

## 4. Commands (Frozen)

`core.commands` (M1 DDL) is the only way the gateway (and later the api, recipes and hooks) asks the orchestrator to do
something. The models are in `ds_agents/payloads.py` (§11).

### 4.1 Rows the gateway writes

| Trigger | `kind` | `payload` | `run_id` | `dedupe_key` |
|---|---|---|---|---|
| a text message (not a command) | `start_run` | `StartRun(text, tier=None, reply_to)` | NULL | `tg:<chat_id>:<message_id>` |
| `/ask <question>` | `start_run` | `StartRun(text=<question>, tier="T0", reply_to)` | NULL | `tg:<chat_id>:<message_id>` |
| `/cancel [ref] [now]` | `cancel` | `Cancel(run_ref, mode, reply_to)` | NULL | `tg:<chat_id>:<message_id>` |
| `/continue [ref]` | `continue` | `Continue(run_ref, reply_to)` | NULL | `tg:<chat_id>:<message_id>` |
| button `run:cancel:<run_id>` | `cancel` | `Cancel(run_ref=<run_id>, mode="drain", reply_to)` | `<run_id>` | `cb:<callback_query.id>` |
| button `run:stop:<run_id>` | `cancel` | `Cancel(run_ref=<run_id>, mode="now", reply_to)` | `<run_id>` | `cb:<callback_query.id>` |
| button `run:continue:<run_id>` | `continue` | `Continue(run_ref=<run_id>, reply_to)` | `<run_id>` | `cb:<callback_query.id>` |
| a document or photo of at most 20 MiB | `ingest` | `Ingest(...)` (§9.6) | NULL | `tg:<chat_id>:<message_id>` |

- `actor` is `telegram:<user_id>`. `reply_to` is `TgRef(chat_id, message_id)` of the message (for a callback, of the
  card's message).
- A redelivered update (Telegram redelivers every update whose handler had not returned when the gateway stopped,
  §9.2) hits the unique `dedupe_key` and inserts nothing; the gateway then sends nothing either (§9.5).
- The dedupe-key prefixes `tg:` and `cb:` belong to the gateway; no other producer writes them (the api will use
  `api:<request id>`, a TRD change the lead makes for M7).

### 4.2 Kinds and handlers

| `kind` | Handler in M2a | Payload model |
|---|---|---|
| `start_run` | yes (§5.2) | `StartRun` |
| `cancel` | yes (§5.3) | `Cancel` |
| `continue` | yes (§5.4) | `Continue` |
| `ingest` | no: waits for the ingest piece (M2a-D9) | `Ingest` |
| `gate_decision`, `answer` | no: M3-6 / M3-7 | theirs |
| `fork`, `retry_step`, `replan`, `set_engines`, `set_setting` | no: their milestones | theirs |

A later piece registers a handler with `register_handler(kind, handler)` (§4.4) from its own module and adds its payload
model in its own file; it edits no M2a file.

### 4.3 Run references (M2a-D15)

`run_ref` is either a full `RUN_ID` or a suffix of the ULID part of at least 6 characters (`[0-9A-Za-z]{6,26}`,
compared upper-case). The short form shown everywhere is `…` + the last 6 characters (`short_ref(run_id)`, §11).
Before matching, surrounding whitespace and one leading `…` (U+2026) or `...` are removed, so the short form the bot
shows can be typed back: `resolve_run(conn, short_ref(run_id), …)` resolves to `run_id`. Resolution
(`resolve_run(conn, ref, *, candidates: set[RunStatus])`, in `engine/commands.py`):

| `run_ref` | Exactly one match | None | Several |
|---|---|---|---|
| given | that run (any status: the handler then checks the status) | `not_found` | `ambiguous` |
| absent | the single run whose status is in `candidates` | `not_found` | `ambiguous`, listing up to 5 candidates as `…<short> <title>` |

### 4.4 The pump (`ds_agents/engine/commands.py`, M2a-D10, M2a-D11)

```python
@dataclass(frozen=True)
class Applied:                              # what a handler returns; not persisted
    result: CommandResult
    nudges: tuple[Callable[[RunSubstrate], Awaitable[None]], ...] = ()   # awaited after the commit (step 3)

Handler = Callable[[PumpContext, AsyncConnection, CommandRow], Awaitable[Applied]]   # writes only on that connection

@dataclass(frozen=True)
class CommandRow:
    id: int
    kind: str
    run_id: str | None
    payload: dict[str, Json]
    actor: str
    dedupe_key: str | None
    created_ms: int                 # floor(extract(epoch FROM created_at) * 1000)::bigint, computed in SQL

@dataclass(frozen=True)
class PumpContext:
    conninfo: str
    substrate: RunSubstrate
    engines_profile: Callable[[], str]     # the active engines profile name (the orchestrator wires the registry)

class PumpLockUnavailable(RuntimeError): ...   # another pump holds dsa:command-pump
class PumpLockLost(RuntimeError): ...          # the lock connection failed its probe

def register_handler(kind: str, handler: Handler) -> None: ...   # kind must be in the core.commands.kind CHECK;
                                                                 # registering a kind twice raises ValueError
class CommandPump:
    def __init__(self, ctx: PumpContext, *, poll_s: float = 5.0, probe_s: float = 5.0) -> None: ...
    async def run(self) -> None: ...       # until cancelled; raises PumpLockUnavailable / PumpLockLost
    async def run_once(self) -> int: ...   # apply every due command, then the sweep; return how many (tests)
```

1. **Singleton.** A dedicated connection (`pool.connect`, keepalives) takes
   `pg_try_advisory_lock(hashtextextended('dsa:command-pump', 0))`; false raises `PumpLockUnavailable`. **Every command
   transaction runs on this connection**, so a pump whose lock session has ended can commit nothing (a second pump that
   took the lock meanwhile never overlaps with it). While idle it runs `SELECT 1` every `probe_s`; a failure is retried
   twice, 1 s apart, then `PumpLockLost` is raised (the service exits 70, as ADR-0001's lease does).
2. **Apply** (one transaction, M2a-D11): `SELECT id, kind, run_id, payload, actor, dedupe_key, floor(extract(epoch FROM
   created_at) * 1000)::bigint FROM core.commands WHERE status = 'new' AND kind = ANY(<registered kinds>) ORDER BY id
   LIMIT 1 FOR UPDATE SKIP LOCKED`; the payload is validated with the kind's model (`invalid_payload` lists the failing
   field paths, never values, cut to 400 characters); the handler runs inside a savepoint and writes only on this connection; then `UPDATE
   core.commands SET status = 'done'` (result `ok`) or `'rejected'` (not `ok`), `result =
   CommandResult.model_dump(mode="json")`, `done_at = now()`, the owner notice of §4.5, and one commit. Commands are
   applied one at a time, in id order. M2a never writes status `taken`. A crash or a lost connection before the commit
   leaves the row `new` with none of its effects, so the next pump applies it from scratch and its result is that of a
   single apply. Handlers still guard against a repeat (a `start_run` whose run exists returns `already`).
3. **Nudges.** After the commit the pump awaits each of `Applied.nudges` in order, each under a 30 s timeout. One that
   raises or times out is logged at error level with the command id; the command stays settled, because the rows are
   the truth (M2a-D13). A crash after the commit loses the nudges: a lost `reconcile` is covered by M2-4's worker loop
   (§15), a lost `cancel_step` by step 4.
4. **Cancel sweep.** At start and on every `poll_s` tick, for each run with status `draining` whose latest `run.draining`
   event has `data.mode = 'now'`, the pump calls `substrate.cancel_step(ref, "owner")` for every ref of
   `live_attempts` (M1 §9.3: `cancel_step` marks the attempt cancelled, so a repeat changes nothing). A failure is logged
   and retried at the next tick.
5. **Errors.** `psycopg.OperationalError` (the database is unreachable) propagates out of `run()`: the transaction is
   lost and the command stays `new`. Any other exception from validating, from a handler or from building its result rolls the
   savepoint back (when one is open) and settles the command
   `rejected` with code `internal_error`, message `"<ExceptionType>: <scrub_text(str(exc))[:300]>"`, in the same
   transaction, and is logged with its traceback.
6. **Wake-up.** `LISTEN commands` on its own connection; a notification only wakes the loop, which applies until nothing
   is due; it also wakes every `poll_s`.

`run_id_for_command(command_id, created_ms)` (`ids.py`) is `"run_" + ulid(created_ms,
sha256(b"dsa:run:command:%d" % command_id).digest()[:10])`, so a `start_run` applied again finds its run already
inserted.

### 4.5 Command results and owner notices (Frozen texts)

`CommandResult(ok, code, message, run_id=None, candidates=())` with `code` one of `applied`, `already`, `not_found`,
`ambiguous`, `invalid_state`, `invalid_payload`, `internal_error`.

In the settling transaction, a notice `TgSend(chat_id=reply_to.chat_id, text=…)` is enqueued with `dedupe_key =
"cmd:<id>"`, `run_id` of the command's run (if any), for every command whose `payload.reply_to` is set, **except** a
`start_run` that settles `ok` (`applied` or `already`: its progress card is the answer). A command without `reply_to`
gets no notice. `{t}` is `cut_chars(title, 40)`, `{r}` its `short_ref` (§11):

| Outcome | Text |
|---|---|
| `cancel` drain applied, steps still running | `⏹ Cancelling {t} ({r}): the running steps finish, then it stops. State is kept; /continue {r} resumes it.` |
| `cancel` drain applied, nothing running | `⏹ Cancelled {t} ({r}). State is kept; /continue {r} resumes it.` |
| `cancel` now applied | `⏹ Stopping {t} ({r}) now: the call in flight finishes and is kept. /continue {r} resumes it.` |
| `cancel` drain, already draining (`already`) | `⏹ {t} ({r}) is already cancelling. /cancel {r} now stops it at the next call.` |
| `cancel`, already cancelled (`already`) | `⏹ {t} ({r}) is already cancelled.` |
| `continue` applied | `▶ Resuming {t} ({r}).` |
| `continue`, already running (`already`) | `▶ {t} ({r}) is already running.` |
| any rejection | `⚠️ ` + `message` |

Rejection messages: `not_found` `No run matches "{ref}".` or, without a ref, `No run to {verb}.` (`cancel`, `resume`);
`ambiguous` `Several runs match; name one:` followed by one line per candidate `{r} {t}`; `invalid_state` `{t} ({r}) is
{status label}; it cannot be {verb}ed.` (`cancel` → `cancelled`, `continue` → `resumed`, `RUN_LABEL` of §11);
`invalid_payload` `The request was malformed ({paths}).`; `internal_error` `Something went wrong applying this command
(command {id}); it is logged.`

## 5. Run lifecycle (Frozen; `ds_agents/engine/lifecycle.py`)

### 5.1 Status transitions

`RunStatus` is `core.runs.status`. `ALLOWED` is the only transition table; `set_status` enforces it under the run row's
lock (`SELECT … FROM core.runs WHERE id = %s FOR NO KEY UPDATE`, M1 §5.6's lock, so it serialises with every fenced
transaction of the run):

| From | To |
|---|---|
| `created` | `planning`, `running`, `awaiting_gate`, `draining`, `completed`, `failed`, `cancelled` |
| `planning` | `awaiting_gate`, `running`, `draining`, `paused_quota`, `failed`, `cancelled` |
| `awaiting_gate` | `planning`, `running`, `draining`, `failed`, `cancelled` |
| `running` | `draining`, `paused`, `paused_quota`, `completed`, `failed`, `cancelled` |
| `draining` | `cancelled`, `completed`, `failed` |
| `paused`, `paused_quota` | `running`, `draining`, `cancelled` |
| `cancelled` | `created` (continue only, §5.4; M2a-D26) |
| `completed`, `failed` | — (terminal) |

**`awaiting_gate`** (M2a-D31). A run is `awaiting_gate` only while none of its steps can start: today the plan gate
before the first approved revision (M3b's M3-6). Every other gate, question and replan proposal leaves the run's status as
it is, because a gate blocks only its own branch (SPEC §6) and M1's `STARTABLE` excludes `awaiting_gate`. `created` →
`awaiting_gate` stays, for a run resumed before its first approval; M2b's worker loop takes a resumed `created` run that
already has an approved revision to `running`. M2-3's "every `ALLOWED` row" tests follow the table. M9 may re-add the
`running` row for a T3 phase gate, under the same condition. §8.3's fold needs no change: a report gate (`step_id` None)
shows on its own gate card while the progress card reads `running`.

**Event actor** (M2a-D27). Lifecycle events carry `event_actor(command_actor)`: `telegram:<id>` and `console:<id>` →
`owner:<id>`, `cli` → `owner:cli`, `system` → `system` (M1 §8.2's set); anything else raises `ValueError`. The pump
passes `event_actor(row.actor)` to `cancel` and `resume`; `create_run` appends `run.created` with
`event_actor(request.actor)`; `settle_drain`'s caller (the driver) passes `service:orchestrator`. `RunRequest.actor` and
`RunCreatedData.actor` keep the command actor.

```python
TERMINAL = frozenset({"completed", "failed", "cancelled"})
CANCELLABLE = frozenset({"created", "planning", "awaiting_gate", "running", "paused", "paused_quota"})
RESUMABLE = frozenset({"cancelled", "paused", "paused_quota"})        # cancelled only with resumable = true (§5.4)
LIVE_ATTEMPT = ("running", "waiting_gate")                            # core.step_attempts statuses (step_one_live)

class LifecycleError(RuntimeError): ...
class RunNotFound(LifecycleError): ...            # run_id
class UnknownProject(LifecycleError): ...         # project_id
class InvalidTransition(LifecycleError): ...      # run_id, current, to

def event_actor(actor: str) -> str: ...                                      # the rule above
async def set_status(conn, run_id: str, to: RunStatus, *, kind: str, actor: str, data: RunStatusData) -> RunRow: ...
    # in the caller's transaction: lock, check ALLOWED (InvalidTransition), UPDATE status (finished_at = now() when
    # `to` is terminal, NULL otherwise), append the event `kind` with `data` through events.append.append_event
async def create_run(conn, *, run_id: str, project_id: str, request: RunRequest, origin: str, engines_profile: str,
                     title: str, tier: str) -> tuple[RunRow, bool]: ...      # (row, inserted)
async def cancel(conn, run_id: str, *, mode: Literal["drain", "now"], actor: str, reason: str) -> CancelOutcome: ...
async def settle_drain(conn, run_id: str, *, actor: str) -> bool: ...        # True if it moved draining -> cancelled
async def resume(conn, run_id: str, *, actor: str, reason: str) -> ResumeOutcome: ...
async def live_attempts(conn, run_id: str) -> list[str]: ...                 # their substrate_refs, ordered
```

`RunRow` is a frozen dataclass of `id, project_id, tier, status, title, origin, request, drain_requested, created_at,
finished_at, last_seq`. Every timestamp comes from the database clock.

### 5.2 `start_run` (`create_run`)

- Project: `payload.project_id`, else the setting `projects.default` (`chat` from `0012`); a missing project is
  `UnknownProject` → `not_found` "No project "{id}".".
- Row: `id = run_id_for_command(...)`, `tier = payload.tier or "T0"` (provisional until `run.classified`, M2a-D14),
  `status = 'created'`, `title` = the first line of the text, whitespace collapsed, `cut_chars(…, 80)` (§11),
  `request = RunRequest(text, attachments, tier_forced=payload.tier, reply_to, actor, command_id)`,
  `origin = 'telegram'` for actor `telegram:*`, `data_policy` = the project's, `engines_profile =
  ctx.engines_profile()`. `INSERT … ON CONFLICT (id) DO NOTHING`; only an insert appends `run.created`
  (`RunCreatedData(tier, origin, project_id, title, actor)`), in the same transaction.
- Result `applied` (or `already` when the run existed) with `run_id`; nudge `reconcile(run_id)`.

### 5.3 `cancel` (M2a-D12)

| Current status | `mode` | Effect, in one transaction | Result | Nudge |
|---|---|---|---|---|
| in `CANCELLABLE` | `drain` | `drain_requested = true`; `draining` with `run.draining` `{status, reason, mode}`; then, if `live_attempts` is empty, `cancelled` with `run.cancelled` `{status, reason, resumable: true}` | `applied` | — |
| in `CANCELLABLE` | `now` | as `drain` | `applied` | `cancel_step(ref, reason)` for each live attempt |
| `draining` | `drain` | nothing | `already` | — |
| `draining` | `now` | `run.draining` `{status: "draining", reason, mode: "now"}` appended without a status change, unless the latest `run.draining` already has mode `now` (then nothing) | `applied` | `cancel_step` for each live attempt |
| `cancelled` | any | nothing | `already` | — |
| `completed`, `failed` | any | nothing | `invalid_state` | — |

`reason` is `"owner"` for every owner actor. The mode stays in the rows: the latest `run.draining` event says whether a
draining run is being stopped `now`, which the pump's sweep reads (§4.4 step 4). `settle_drain` (called by the driver,
M2-4, after any attempt of a draining run ends): if the run is `draining` and has no live attempt, it moves to
`cancelled` with `run.cancelled` `{status, reason: "drained", resumable: true}`; otherwise it does nothing.

The guard against a step starting after a cancel is the insert, not the scheduler's snapshot: a `StartStep` computed
before the cancel committed may still reach `start_step` after it. M2-4's `start_step` (amending M1 §9.4) reads
`status` and `drain_requested` with the fence (`SELECT driver_epoch, status, drain_requested FROM core.runs WHERE id = $1
FOR NO KEY UPDATE`) and, unless the status is `planning` or `running` and `drain_requested` is false, inserts nothing
and raises a typed `RunNotStartable(run_id, status)`, which the driver treats as "reschedule" (§15). M2-4 calls
`settle_drain`.

### 5.4 `continue` (`resume`)

| Current status | Effect, in one transaction | Result | Nudge |
|---|---|---|---|
| `cancelled` whose latest `run.cancelled` event has `resumable = true` | `drain_requested = false`; `created` with `run.resumed` `{status: "created", reason}` (SPEC §6: `cancelled → queued`; M2a-D26) | `applied` | `reconcile(run_id)` |
| `paused`, `paused_quota` | `drain_requested = false`; `running` with `run.resumed` `{status: "running", reason}` | `applied` | `reconcile(run_id)` |
| `cancelled` without `resumable = true` | nothing | `invalid_state` | — |
| `created`, `planning`, `awaiting_gate`, `running` | nothing | `already` | `reconcile(run_id)` |
| `draining` | nothing | `invalid_state` ("is cancelling") | — |
| `completed`, `failed` | nothing | `invalid_state` | — |

### 5.5 Identifiers (`ds_agents/ids.py`)

```python
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
def ulid(ms: int, entropy: bytes) -> str: ...      # 0 <= ms < 2**48, len(entropy) == 10; 26 characters, big-endian,
                                                   # 48-bit time then 80-bit entropy, Crockford base32
def new_ulid(ms: int) -> str: ...                  # ulid(ms, secrets.token_bytes(10))
def run_id_for_command(command_id: int, created_ms: int) -> str: ...   # §4.4
```

`ms` always comes from the database clock (a row's timestamp or `clock_timestamp()`, floored to the millisecond in
SQL), never from Python. Scheduler gates and AskOwner questions use M3a's slot-hashed `gate_id` and `question_id` (M3a
§6.3-§6.4): ULID-shaped, no time, inserted with `ON CONFLICT (id) DO NOTHING`. Every other `gate_` or `q_` id follows the
contract of the milestone that opens it, M3b first: gates opened inside a step, a gate-kind step's ask, the plan gate,
parameter questions, and later `argus_plan` and phase gates. Nothing reads a time from a `gate_` or `q_` id; order by
`created_at` (M2a-D32). `ids.py` re-exports `short_ref` from
`payloads.py` (§11).

## 6. Outbox for chat (Frozen; M2a-D3-D7)

### 6.1 Rows

| Column | Chat rows |
|---|---|
| `kind` | `tg.send` (payload `TgSend`) or `tg.edit` (payload `TgEdit`) |
| `side_effect` | `L1` |
| `consumer` | `gateway` |
| `run_id`, `gate_id` | when the message concerns one |
| `dedupe_key` | `cmd:<command_id>` for a command notice; `<run_id>:<card>:<seq>` for a run's card, `seq` being the event that caused it (`card` ∈ `problem`, `result`, `notice`; M3 adds `gate`, `question`) |

`ds_agents/outbox.py` (M2-3):

```python
async def enqueue_tg(conn, message: TgSend | TgEdit, *, dedupe_key: str, run_id: str | None = None,
                     gate_id: str | None = None) -> int | None: ...
    # INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, run_id, gate_id, payload)
    # VALUES (..., 'tg.send' | 'tg.edit', 'L1', 'gateway', ...) ON CONFLICT (dedupe_key) DO NOTHING RETURNING id
    # -> the id, or None when the key existed. In the caller's transaction (the state change it reports).
```

### 6.2 The consumer (`gateway/outbox_consumer.py`, M2-2)

- Runs only in owner mode (§9.3). At start, after the singleton lock: `core.outbox_recover('gateway')` (rows a dead
  gateway left `in_flight` are sent again: at least once, M2a-D4).
- Loop: wake on `NOTIFY outbox` with a payload starting `gateway:` or every 5 s; `core.outbox_take('gateway', 20,
  120)` in a transaction of its own (autocommit: `now()` is a transaction's start time, so a take inside an older
  transaction would miss rows that became due since); process the taken rows chat by chat, **serially within a chat in
  id order**, chats concurrently. Each settlement is its own short transaction.
- **Owner only** (M2a-D5): a row whose `chat_id` (or resolved target chat) is not the owner's id is settled `dead`
  with result `{"error": "refused: not the owner's chat"}` and logged at error level, never sent.
- `tg.send`: `send_message(chat_id, text, reply_markup, link_preview_options=LinkPreviewOptions(is_disabled=True))`,
  plus `reply_parameters=ReplyParameters(reply_to_message_id, allow_sending_without_reply=True)` when set. If `track` is
  set, a `core.tg_messages` row (chat_id, message_id, kind, run_id, gate_id, batch_id, step_id, revision,
  `last_render_sha256 = digest({"text", "buttons"})`, `last_edit_at = now()`) is inserted in the transaction that settles
  the row `done` with `{"message_id": n}`, in a savepoint: a track the database refuses (`IntegrityError`, for example a
  `run_id` with no run) is logged at error and the row still settles `done`, with `{"message_id": n, "track_error": {"type",
  "message"}}`, because Telegram already has the message (DECISIONS L-56). A payload that is not a JSON object is `dead`.
- `tg.edit`: the target is `chat_id`+`message_id`, or the newest live (`gone_at IS NULL`) `core.tg_messages` row matching
  `kind` and its `run_id` / `gate_id` / `batch_id`. No row yet (its `tg.send` may still be retrying): `defer` by 5 s
  (not counted) while the edit row is less than 1 hour old (`created_at`), then `dead` `{"error": "edit target not
  found"}`. The edit follows §6.4; a gone message sets `gone_at = now()` and settles `done` `{"gone": true}`. An edit
  also updates `last_render_sha256` and `last_edit_at`. A `progress` card is never an outbox target: `Track` and
  `TgTarget` cannot name that kind (§11), so only the card follower writes it (M2a-D3).
- §6.3 classifies the errors of the Bot API call only. An error in a settle transaction propagates (§9.2 step 6), and
  `outbox_recover` hands the row back at the next start (at least once).
- The consumer keeps counters `outbox_sent`, `outbox_deferred` and `outbox_dead` since start (the keys of
  `HeartbeatDetail.counters`, §11), as heartbeat telemetry; `/status` reads the dead count from the database (§10.3).

### 6.3 Errors (M2a-D7)

| Error from the Bot API call | Settle | Effect on the chat |
|---|---|---|
| none | `done` | — |
| `RetryAfter(n)` | `defer` by `min(n, 86400)` s (not counted; `outbox_settle`'s limit) | every row and card edit of that chat waits as long; other chats go on |
| `BadRequest` (other than §6.4's), `Forbidden`, `InvalidToken` | `dead` with `{"error": {"type", "message"}}` (message scrubbed, at most 300 characters), logged at error level | — |
| `NetworkError` or `TimedOut` | `retry` after `min(300, 5 · 3^(attempts-1))` s, without limit (a send that timed out may have arrived: at least once) | — |
| any other exception | `dead`, logged with its traceback | — |

Rows match top to bottom, first match wins. In PTB `BadRequest` and `TimedOut` subclass `NetworkError`, so a
`BadRequest` ("chat not found", "message text is empty") is `dead`, never retried.

### 6.4 Edits (ported from ARGUS `progress.edit_text`)

`edit_text(bot, chat_id, message_id, text, buttons) -> bool`: `True` when the message shows the text ("message is not
modified" included), `False` when it is gone ("message to edit not found", "message can't be edited"); `RetryAfter` and
every other error propagate to §6.3.

## 7. `core.tg_messages` (Frozen; M2a-D23)

- One row per message the gateway sent that may be edited later: progress cards (written by the card follower, §8.4)
  and outbox sends with `track`.
- At most one `progress` row per (chat, run) (`tg_messages_progress_run`). A progress card whose message is gone gets
  `gone_at` and is never edited again; the run gets no second card.
- `last_render_sha256` is the sha of the last text and buttons shown (§8.2); `last_edit_at` the database time of the last
  send or edit.

## 8. Cards (Frozen; `ds_agents/gateway/cards.py`, M2-2)

Pure functions: no I/O, no clock, no PTB import.

### 8.1 Text rules

- Plain text only (M2a-D2). `tg_len(text)` is Telegram's length in UTF-16 code units; `tg_cut(text, limit=4096)`
  returns the text cut to `limit` with a final `\n…(cut)` when there is room for it, terminates for every limit, and
  returns `""` for a limit ≤ 0 (both ported from ARGUS `common.py`, in `payloads.py`).
- No message over 4096 units is sent: a card's step list is shortened first (§8.3), then `tg_cut` applies. When the
  console URL is configured (§9.1) a cut card keeps its "Open in console" button.

### 8.2 Card model

```python
@dataclass(frozen=True)
class Card:
    text: str
    buttons: tuple[tuple[Button, ...], ...]   # rows of Button (§11)
    sha256: str                               # digest({"text": text, "buttons": [[b.model_dump(mode="json",
                                              #   exclude_none=True) for b in row] for row in buttons]})
```

Every card text (`render_progress`, `notice`, `problem_card`, `result_t0_card`) is `redact.scrub_text(text,
secrets={})` (the patterns only, so it stays pure and deterministic) before it is fitted to the limit and hashed:
event and exception text never reaches Telegram unscrubbed.

### 8.3 Progress card

**Fold.** `CardState` is built by `fold(state, event) -> CardState` over a run's events in `seq` order, starting from
`CardState.empty(run_id)`; it ignores kinds it does not read and fields it does not know, and treats a missing field as
absent (an event whose `data` was offloaded, `{"$blob": …}`, folds as if it had no fields):

| Event | Effect |
|---|---|
| `step.ready`, `step.queued`, `step.started`, `step.retry`, `step.completed`, `step.degraded`, `step.failed`, `step.skipped`, `step.cancelled` (with `step_id`) | the step's chip becomes `ready`, `queued`, `running`, `running`, `succeeded`, `degraded`, `failed`, `skipped`, `cancelled`; `attempt` from the row; `degradation` from `data.degradation` |
| `gate.opened` with `step_id` | that step's chip becomes `waiting_gate` |
| `gate.decided`, `gate.expired` with `step_id` | that step's chip goes back to what it was before `gate.opened` |
| `question.asked` with `step_id` | that step's chip becomes `waiting_question` |
| `question.answered`, `question.defaulted` with `step_id` | back to what it was |
| `step.progress` | `last_note = data.note` (at most 140 characters) |
| `eta.updated` | `eta = (data.p50_s, data.p80_s, data.basis, data.n)` |
| `run.failed` | `error = data.reason` |
| `run.cancelled` | `resumable = data.resumable` |

Steps keep the order of their first event.

**Render.** `render_progress(run: RunView, state: CardState, spend_usd: Decimal | None, *, console_url: str | None) ->
Card`, where `RunView` holds `id, title, tier, status` from `core.runs`. Lines, each only when it has content:

```
{run glyph} {title}
{r} · {tier} · {status label}
{step glyph} {step_id}[ (attempt {n})][{state suffix}][ — {degradation}]   one line per step, at most 20, in fold order
… and {k} more steps                                            when more than 20 (the newest 20 by fold order stay)
ETA {p50}–{p80} ({basis text})[ · spend {usd}]                  ETA only while the run is not terminal
spend {usd}                                                     when there is spend but no ETA line
Last: {last_note}                                               while the run is not terminal
⏹ Cancelling: the running steps finish, then the run stops.     status draining
⚠️ {error}                                                      status failed
```

` (attempt {n})` appears only for n > 1. `{last_note}` is `cut_chars(data.note, 140)`, `{error}` `cut_chars(reason,
300)`, the title line `cut_chars(title, 80)`; `tg_cut` is the only cut in UTF-16 units. The table below is `RUN_GLYPH`
and `RUN_LABEL` of §11:

| Status | Run glyph | Label |
|---|---|---|
| `created` | ⏳ | queued |
| `planning` | 🧠 | planning |
| `awaiting_gate` | 📋 | waiting for your approval |
| `running` | 🔄 | running |
| `draining` | ⏹ | cancelling |
| `paused` | ⏸ | paused |
| `paused_quota` | ⏸ | paused: out of quota |
| `completed` | ✅ | done |
| `failed` | ❌ | failed |
| `cancelled` | 🚫 | cancelled |

Step glyphs and state suffixes: `ready` ⏳, `queued` ⏳ (suffix ` (queued)`), `running` 🔄, `waiting_gate` ⏸ (suffix
` — waiting for you`), `waiting_question` ❓ (suffix ` — question for you`), `succeeded` ✅, `degraded` ⚠️, `failed` ❌,
`skipped` ⏭, `cancelled` 🚫. Durations are `fmt_duration` and spend `fmt_usd` (§11): no spend part when `fmt_usd`
returns None. `basis text` is `from {n} past runs` for `history` and `prior` for `prior`. `{r}` is `short_ref`.

Buttons (one row, in this order): `⏹ Cancel` → `run:cancel:<id>` while the status is in `CANCELLABLE`; `⏹ Stop now` →
`run:stop:<id>` while `draining`; `▶ Continue` → `run:continue:<id>` when `paused`, `paused_quota`, or `cancelled` with
`resumable` true; `Open in console` → `web_app_url = {console_url}/#/runs/{id}` when `console_url` is set.

`contracts/golden/progress_card.v1.json` (written by M2-2's test from this section, never edited to make a test pass)
holds at least: a T0 run created and answered; a three-step run with a retry, a degradation, a gate wait and ETA; a
draining run; a failed run whose reason holds `Bearer abc…` (a token of at least 16 `b64token` characters; a shorter one stays in
clear, M1 §9.6; M2a-D33) and `https://u:pw@host` (scrubbed); a run with 25 steps;
a spend of `0.004`, `0.005` and `0.165` and durations of 59.5 s, 150 s, 3570 s and 7170 s; a run whose title holds
emoji, Armenian text and `_*[`; each as
`{"run": …, "events": […], "spend_usd": "…" | null, "console_url": … | null, "text": …, "buttons": …, "sha256": …}`.

### 8.4 The card follower (`gateway/outbox_consumer.py`, M2-2)

- Runs in owner mode. `LISTEN run_events`; a payload `<run_id>:<seq>` marks that run dirty; every 5 s it also compares
  `core.runs.last_seq` of the runs it follows and of runs updated in the last 5 minutes with its cursors, so a lost
  NOTIFY delays a card by at most 5 s.
- **Which runs get a card:** a run whose `request.reply_to.chat_id` is the owner's id. The card is sent in that chat on
  the first fold that sees the run (normally `run.created`) and recorded as `tg_messages` (kind `progress`). Runs
  without `reply_to` (console, cli, bench, fork) get no card in M2a.
- **Edits:** on each dirty run it folds the new events (`seq > cursor`), renders, and edits only when the sha differs
  from `last_render_sha256`, at most once every 3 s per card: an update inside the 3 s window is coalesced into one edit
  at the window's end with the latest state. A `RetryAfter` blocks the chat (§6.3) and the card stays dirty.
- **Other Bot API errors** on a card's send or edit use §6.3's classes without a row: on `NetworkError` or `TimedOut`
  the card stays dirty and is retried after `min(300, 5 · 3^(n-1))` s, `n` being a per-card failure count kept in
  memory and reset on success; on `Forbidden`, `InvalidToken` or a `BadRequest` other than §6.4's, the error is logged
  once at error level and the run is not followed until the next start. A Bot API error never ends the follower task;
  only a database or programming error does (§9.2 step 6).
- **Terminal runs:** after the render of a terminal status has been shown, the run is no longer followed.
- **Start:** folds every run that is not terminal, or that has a live progress card and was updated in the last 48
  hours; sends missing cards for runs that are not terminal and edits cards whose sha differs.
- A gone card (§6.4) gets `gone_at` and is logged once at warning level; it is not edited again.

### 8.5 Other cards (formats for the services that send them)

```python
def notice(chat_id: int, text: str, *, buttons=(), reply_to_message_id: int | None = None) -> TgSend: ...
def problem_card(chat_id: int, run: RunView, *, kind: Literal["failed", "paused_quota"], detail: str,
                 console_url: str | None) -> TgSend: ...
def result_t0_card(chat_id: int, run: RunView, *, answer: str, route_label: str, console_url: str | None,
                   reply_to_message_id: int | None = None) -> TgSend: ...
```

- `problem_card`, failed: `❌ {title} ({r}) failed.\n{cut_chars(detail, 1000)}`; paused_quota: `⏸ {title} ({r}) is paused:
  every provider is out of quota. It resumes when quota returns.`; buttons: `▶ Continue` for paused_quota, and `Open in
  console` when set; `track = Track(kind="problem", run_id)`.
- `result_t0_card`: the answer cut so that the whole text fits, then `\n\n— {route_label}`; `Open in console` when set;
  `track = Track(kind="result", run_id)`. The route label is always present (M2-5 supplies its value).

## 9. The gateway (Frozen; `ds_agents/gateway/`)

### 9.1 Configuration (`gateway/config.py`, M2-1)

```python
class GatewayConfigError(ValueError): ...      # names the variable, never its value

@dataclass(frozen=True)
class GatewayConfig:
    bot_token: str                 # DSA_TELEGRAM_BOT_TOKEN, required
    owner_id: int | None           # DSA_TELEGRAM_ALLOWED_USER_ID: a positive integer, or unset/empty = setup mode
    console_url: str | None        # DS_WEBAPP_PUBLIC_URL: an https:// URL without a trailing "/", or unset
    inbox: Path                    # paths().inbox
    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> GatewayConfig: ...
```

The database is `conninfo_from_env("DSA_DB_URL")` (M1 §5.1). `DSA_LOG_FORMAT` is read by `logs.py` (§9.8).

### 9.2 Process (`gateway/app.py` and `cli_serve.py`, M2-2)

`dsa serve gateway` (`cli_serve.py` registers `serve` with the service `gateway`; M2b adds `orchestrator` after M2a
closes) runs `asyncio.run(serve(config), loop_factory=SelectorEventLoop on win32)` (M1 §3.2). `async def serve(config,
*, make_request: Callable[[], BaseRequest] | None = None) -> None`: tests pass a factory of `HTTPXRequest`s over the
fake transport (§12); it is called twice, because PTB needs separate requests for `getUpdates` and for everything else.

1. `setup_logging("gateway")`; `GatewayConfig.from_env()`; a `GatewayConfigError` or `DbConfigError` exits 2 with
   its message.
2. A dedicated lock connection takes `pg_try_advisory_lock(hashtextextended('dsa:gateway', 0))`: false exits 3
   ("another gateway is running"). It is probed every 5 s; a failure is retried twice, 1 s apart, then the process exits
   70 (a container restart recovers, §6.2). Before exiting 70 in owner mode, the gateway sends the owner one message
   directly through the Bot API (the outbox lives in the lost database; M2a-D30): `🔴 The gateway lost its database
   connection; it restarts until postgres is reachable.` While postgres stays down, each restart fails at this step
   before any Bot API call (exit 1), so the message is sent once per outage.
3. A pool (`make_pool(conninfo, name="gateway", max_size=4)`) and one listener connection (`LISTEN run_events`, `LISTEN
   outbox`).
4. The PTB `Application`, built with `.updater(None)` (the gateway polls itself, M2a-D25) and two requests
   (`.request(…)` and `.get_updates_request(…)`, each `HTTPXRequest(connect_timeout=10, read_timeout=30,
   write_timeout=30, pool_timeout=10)` or `make_request()`); `handlers.register(app, deps)`; one error handler that
   logs every handler error at error level and keeps a `psycopg.OperationalError` for the polling loop; then
   `initialize()`, `start()`, `delete_webhook(drop_pending_updates=False)` and `set_my_commands` with §9.4's list. The
   polling loop, started once step 5's tasks run:

   ```python
   offset = None
   while not stopping:
       updates = await bot.get_updates(offset=offset, timeout=50,
                                       allowed_updates=["message", "callback_query", "my_chat_member"])
       for u in updates:
           await app.process_update(u)     # handlers run to the end (no concurrent updates)
           if deps.fatal is not None:      # a handler hit psycopg.OperationalError: u stays unconfirmed
               raise deps.fatal
           offset = u.update_id + 1        # confirmed to Telegram by the next getUpdates
   ```

   PTB adds `timeout` to the `getUpdates` request's read timeout (checked in 22.8's `Bot.get_updates`). An update is
   confirmed only after its handler returned, so a crash, an exit 70 or a lost database before its command row commits
   leaves it unconfirmed, and Telegram redelivers it to the next gateway (the dedupe key absorbs a repeat, §4.1). Any
   other handler error is logged and the offset advances: a poison update never blocks the bot. Updates kept by
   Telegram while the PC slept are processed (nothing is dropped). A `Conflict` from `getUpdates` (409: another poller
   on this token) is logged at warning ("another poller uses this bot token"), `NetworkError` and `TimedOut` at
   warning, and each is retried after 5 s; `InvalidToken` exits 2. On a clean stop the loop confirms its offset with
   one `getUpdates(offset=offset, timeout=0)`. A reply that is not a command row (`/status`, `/help`) may repeat after
   a crash.

   **Amended 2026-11-08 (B-46, L-70; M2a-D34).** The original text above stands for the polling loop except where this
   block says otherwise. Seen live: `RetryAfter` in the loop, and `RetryAfter`, `NetworkError` or `TimedOut` at startup,
   ended the gateway with exit 1 (4 exits in 40 s on 2026-11-08 09:19Z).
   - *Startup.* `initialize()`, `start()`, `delete_webhook(drop_pending_updates=False)` and `set_my_commands` each run
     under `_Outage.run`, in that order, one `_Outage` for all four. A step that succeeded is not repeated by a later
     step's retry; a success resets the failure count, the waited time and the ERROR flag. Retry rules, with no retry
     limit:
     - `RetryAfter`: wait what Telegram says (whole seconds, at least 1, at most `MAX_DELAY_S`; `_retry_after_s`, §6.3's
       reading), then retry.
     - `NetworkError`, `TimedOut` included: wait `min(300, 5 * 3^(n-1))` s for the n-th failure in a row (`retry_delay_s`,
       §6.3's backoff), then retry.
     - A bare `TelegramError` (exactly that class; PTB's "Invalid server response" for a 2xx reply that is not JSON, e.g.
       a captive portal) is treated like `NetworkError`, here and in the polling loop (5 s). Its subclasses are not.
     - `BadRequest` (a `NetworkError` subclass in PTB) is a permanent refusal and propagates at startup; so does every
       other error, which exits 1 (step 6). `InvalidToken` exits 2 with "Telegram refused the bot token
       (DSA_TELEGRAM_BOT_TOKEN)".
     - Each failed call logs a warning (`Telegram startup call failed (<kind>); retried in <n> s`). When the waits add up
       to `UNREACHABLE_AFTER_S` = 900 s (15 min) one ERROR says since when (`Telegram unreachable since <HH:MM:SSZ>`);
       it is logged once per outage.
     - A stop (SIGTERM, SIGINT) during a wait ends `serve` cleanly (exit 0, step 6's close), before the polling loop
       and the step 5 tasks start.
   - *Polling loop.* `RetryAfter` is caught first: warning ("getUpdates hit Telegram's flood control (RetryAfter)"),
     wait as told (same bounds), then `getUpdates` again with the same `offset`, so nothing is confirmed meanwhile. In the
     loop `BadRequest` is not told apart: as a `NetworkError` it is retried after 5 s like `TimedOut`. `Conflict` (5 s)
     and `InvalidToken` (exit 2) are as before.
   - *Close.* The close of step 6 also shuts down the bot's requests (`app.bot.shutdown`), because `app.shutdown` does
     nothing when `initialize` did not finish. Every close step still runs when an earlier one failed.
   - *§6.3 is unchanged:* its classes govern the outbox's Bot API calls, not startup.
5. Owner mode reads the freshest `gateway` heartbeat row first: its `detail.announced_down` builds the health watcher
   (§10.4) before the heartbeat task starts, and if its `beat_at` is older than `STALE_AFTER_S` the owner is sent `🟢
   The gateway is back (last heartbeat {age} ago).` directly. It then starts four tasks: the outbox consumer (§6.2),
   the card follower (§8.4), the heartbeat (§10.1) and the health watcher (§10.4), whose `notify` is
   `bot.send_message(owner_id, text)`. Setup mode starts only the heartbeat.
6. SIGTERM, SIGINT or Ctrl-C stop polling between updates, let in-flight sends finish for up to 10 s, close every
   connection and exit 0. Any other exception is logged (critical) and exits 1. A task that dies stops the process
   (exit 1): nothing runs half. A task that dies with `psycopg.OperationalError` is a lost database: an outage drops every
   backend, so the listener, the pool or a handler may see it before the probe; it gets step 2's message (once per
   process) and exit 70 (DECISIONS L-56).

### 9.3 Access (M2a-D8; `handlers.py`, M2-1)

A `TypeHandler(Update, …)` in group −1 runs first and stops (`ApplicationHandlerStop`) every update that is not allowed:

| Update | Owner mode | Setup mode |
|---|---|---|
| from the owner, in a private chat | allowed | — |
| `/whoami` from anyone, in a private chat | dropped unless from the owner | allowed |
| any update from a chat that is not private (group, supergroup, channel), `my_chat_member` included | `leave_chat(effective_chat.id)`, logged with the chat id and the user id | same |
| anything else (a stranger's callback included) | dropped, logged at info as `dropped update {update_id} from user {id}` (no content), never answered | same |

Leaving on any update, not only on the join, matters because Telegram keeps an undelivered update for 24 hours: a
join made while the PC was off longer than that is never seen, but the group's next update is. Channel posts are not
polled, so a channel joined while the gateway was offline is not left; the bot neither reads nor sends there.

### 9.4 Commands and texts (`handlers.py`, M2-1)

`COMMANDS` (registered with `setMyCommands` in this order, and listed by `/help`):

| Command | Description (BotCommand) |
|---|---|
| `start` | Introduction and the command guide |
| `help` | The command guide |
| `ask` | Ask a quick question (an answer with its source) |
| `status` | Health of every component |
| `runs` | Recent runs with status and spend |
| `cancel` | Cancel a run: running steps finish, state is kept |
| `continue` | Resume a cancelled or paused run |
| `whoami` | Your Telegram user id |

| Input (owner, private chat) | Effect | Reply |
|---|---|---|
| `/start` | — | `DS Agents: your data-science team.\nSend a question or a request as a message, or use a command:\n` + one line `/{command} — {description}` per `COMMANDS` entry |
| `/help` | — | the same list, without the first two lines |
| `/whoami` (owner mode) | — | `Your Telegram user id is {id} (allowed).` |
| `/whoami` (setup mode) | — | `Your Telegram user id is {id}. Set DSA_TELEGRAM_ALLOWED_USER_ID={id} in .env and restart the gateway.` |
| `/ask` without text | — | `Usage: /ask <question>` |
| `/ask <q>`, a text message | `start_run` row (§4.1) | §9.5 |
| `/cancel [ref] [now]` | `cancel` row; tokens in any order, `now` case-insensitive, at most one ref | §9.5; more tokens: `Usage: /cancel [run] [now]` |
| `/continue [ref]` | `continue` row | §9.5; more tokens: `Usage: /continue [run]` |
| `/status` | — | the text of `deps.status()` (§10.3) |
| `/runs` | — | `Recent runs:` then, for the 10 newest runs, `{run glyph} {r} {tier} {status label} — {cut_chars(title, 40)}[ · {fmt_usd(spend)}]` (no ETA yet, M2a-D29); no run: `No runs yet. Send a question to start one.` |
| another command | — | `Unknown command. /help lists the commands.` |
| a sticker, voice note, video or other message | — | `I understand text messages, documents and photos for now.` |
| a document or photo | §9.6 | §9.6 |

### 9.5 Replies after a command row

- Inserted, and the orchestrator is neither `absent` nor in the health watcher's `announced_down` (§10.4, already
  debounced): no reply. The pump's notice (§4.5) or the progress card answers. One stale read is not enough: after a
  PC sleep every heartbeat is old for a moment.
- Inserted, orchestrator absent or announced down: `⏳ Queued. The orchestrator is not running (last heartbeat {age}
  ago), so nothing happens until it is back.` (`(no heartbeat yet)` instead of the parenthesis when it never beat;
  `{age}` is `fmt_duration`). `app.py` passes the watcher's `announced_down` to the handlers as a `Callable[[],
  frozenset[str]]`.
- Not inserted (a redelivered update): no reply.
- A callback that §9.3 allows is always answered within the handler (`answer_callback_query`, at most 200
  characters): `Cancel requested`, `Stop requested`, `Resume requested`; a malformed or unknown callback: `This button
  is no longer valid.`. Callbacks that §9.3 drops are never answered.

**Callback data** (`gateway/callbacks.py`, M2-1): `"<ns>:<action>:<arg>"`, ASCII, at most 64 bytes; `ns`
`^[a-z]{1,8}$`, `action` `^[a-z_]{1,16}$`, `arg` `^[A-Za-z0-9_-]{1,40}$`. `format_callback(ns, action, arg) -> str`
raises `ValueError` outside the grammar; `parse_callback(data) -> tuple[str, str, str] | None`. `handlers.CALLBACKS:
dict[str, CallbackHandler]` maps a namespace to its handler; M2a registers `run` (actions `cancel`, `stop`,
`continue`, `arg` a `RUN_ID`); M3-6 adds `gate` and `q`.

### 9.6 Attachments (`gateway/inbox.py`, M2-1; M2a-D9)

- A document, or the largest size of a photo. Size known and over `MAX_DOWNLOAD = 20 * 1024 * 1024` bytes, or
  `getFile` failing with "file is too big": no download, reply `This file is {size}; the bot can receive at most 20 MB.
  Put it in the workspace\inbox folder on the PC instead.` (`{size}` as ARGUS `_fmt_bytes`).
- Otherwise: download to memory, `sha256`, write `inbox/<yyyy-mm-dd>/.part-<message_id>` (date: the message's own
  `date`, UTC), `fsync`, `os.replace` to `inbox/<yyyy-mm-dd>/<message_id>_<safe_name>`. An existing final file with the
  same sha256 is kept (a redelivered update); a different one is an error (logged, reply `⚠️ Could not save the file
  ({reason}).`).
- `safe_name(name)`: NFC; the last path component only (both `/` and `\`); every character that is not a Unicode
  letter or digit, `.`, `-`, `_` or space becomes `_`; runs of `_` collapse; leading dots and spaces and trailing dots
  and spaces are stripped; Windows reserved names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9`, any case,
  with or without an extension) get a leading `_`; at most 120 characters, keeping the extension (at most 16
  characters); empty → `file`. *Erratum (c34, L-172):* also at most 234 UTF-8 bytes, cut on a whole character, so
  `<message_id>_<safe_name>` fits Linux's 255-byte name limit for any 64-bit message id. A photo is named `photo_{file_unique_id}.jpg`.
- The `ingest` row: `Ingest(inbox_path="<yyyy-mm-dd>/<message_id>_<safe_name>", file_name=<original or photo name>,
  size_bytes, sha256, media_type=<mime_type or "image/jpeg">, tg_file_unique_id, caption=<caption or "">, reply_to)`.
- Reply: `📥 Saved to the inbox: {inbox_path} ({size}, sha256 {first 12 hex}…). Attaching inbox files to a project is
  not built yet; the file waits in the inbox.`, plus §9.5's stale-orchestrator line when it applies.

*Note (2026-11-26, the lead), F8 of the owner's session.* A file and its request sent as two messages made a data card and
a run with `files` [] (run ...F2R). Ruling: a text that replies to a message that carried a file binds that file, as a
captioned file would; a text that replies to nothing binds nothing, as before. Built in `handlers.py`'s text path, after the
tracked-card check: a reply to the owner's own message with a document or photo runs this section's path on the replied-to
message (fetched and saved again under its own date and message id, so the same inbox file, kept as a redelivery is) and
records `Ingest(..., caption=<the text>, reply_to=<the text's ref>)` under `tg:<chat_id>:<the text's message_id>`;
`engine/ingest.py` then makes the run with `RunRequest.files` holding the file. A text over 1,024 characters (the
`caption` bound) gets `A request about a file is at most 1024 characters; this one has <n>. Shorten it, or send it without
replying to the file.` and records nothing. A reply to a file the bot sent binds nothing. **Not built: a reply to the
file's data card** (a bot message; Telegram gives no nested `reply_to_message`, so the file is found only in the database):
it needs a `GatewayStore` read of the tracked message's run's `request.files` (`gateway/store.py`, outside this fix's
files), and until then such a reply binds nothing, as before.

### 9.7 What the gateway never does

It holds no run state (TRD), never reads `core.journal`, `core.ledger` or `core.outbox` directly, never sends to a
chat other than the owner's (setup-mode `/whoami` replies to the asker's own private chat), never logs message content
from strangers, and never edits a card more than once per 3 s.

### 9.8 Logging (`ds_agents/logs.py`, M2-1)

```python
def setup_logging(service: str, *, fmt: str | None = None, stream: TextIO | None = None) -> None: ...
    # fmt: DSA_LOG_FORMAT ("json" | "text"; default "text"); anything else raises ValueError naming the variable.
    # One stderr handler on the root logger, level INFO; httpx and httpcore at WARNING. The message and the traceback
    # and stack text each pass through redact.scrub_text and then through _TG_TOKEN
    # (r"bot\d{5,}:[A-Za-z0-9_-]{30,}" -> "bot<redacted>") before the line is formatted (in json mode before the object
    # is encoded, so an escaped quote or backslash cannot hide a secret; text mode: the whole line).
    # json: one object per line {"ts": ISO-8601 UTC, "level", "logger", "service", "msg", "exc"?}. sys.excepthook and threading.excepthook log
    # through it (KeyboardInterrupt keeps Python's handling). Calling it twice adds no second handler.
```

M2b's orchestrator uses the same function.

## 10. Health (Frozen; `ds_agents/health/`, M2-6)

### 10.1 Heartbeats (`heartbeats.py`)

```python
INTERVAL_S = 15
from ds_agents.payloads import STALE_AFTER_S      # 45 (§11), re-exported
async def beat(conn, service: str, instance: str, detail: HeartbeatDetail) -> None: ...
    # INSERT INTO core.heartbeats (service, instance, beat_at, detail) VALUES (%s, %s, now(), %s)
    # ON CONFLICT (service, instance) DO UPDATE SET beat_at = now(), detail = EXCLUDED.detail
class Heartbeater:
    def __init__(self, pool, service: str, *, detail: Callable[[], HeartbeatDetail | Awaitable[HeartbeatDetail]],
                 instance: str | None = None, interval_s: float = INTERVAL_S) -> None: ...   # instance: "<hostname>:<pid>"
    async def run(self) -> None: ...      # beats at once, then every interval; a failed beat is logged (warning; error
                                          # from the second consecutive one) and retried at the next tick
```

`service` is one of `gateway`, `orchestrator`, `api`, `sandboxd`.

### 10.2 Reading health (`status.py`)

```python
@dataclass(frozen=True)
class ComponentHealth:
    service: str
    state: Literal["up", "down", "absent"]
    age_s: float | None            # now() - beat_at of the freshest instance (database clock); None when absent
    instance: str | None
    detail: HeartbeatDetail | None # None when absent or unparseable (logged)
EXPECTED = ("gateway", "orchestrator")
async def read_health(conn) -> tuple[list[ComponentHealth], datetime]: ...   # (one entry per service in EXPECTED,
                                   # then any other service with a row, by name; the database's now())
```

A service is `up` when its freshest instance's age is at most `STALE_AFTER_S`, `down` when older, `absent` when it has
no row. Rows of other instances are ignored (a restarted service has a new pid).

### 10.3 `/status` (`render_status`)

```python
def render_status(health: list[ComponentHealth], db_now: datetime | None, *, outbox_dead: int = 0,
                  db_error: str | None = None) -> str: ...
```

```
DS Agents status (database clock {HH:MM:SS}Z)
{🟢|🔴|⚪} {service} — {up, beat {age} ago | down, last beat {age} ago | no heartbeat yet}
🟢 postgres — reachable
Probes (from the orchestrator, {age} ago):
{🟢|🔴} {name} — {ms} ms | {detail}
Outbox: {n} messages could not be delivered in the last 24 h (see the gateway log).
```

The probes block lists the `probes` of the orchestrator's `detail` (§10.5); without any: `Probes: none reported (the
orchestrator reports them).` The outbox line appears only when `outbox_dead` is above 0. With `db_error`: `🔴 postgres
— unreachable ({db_error})` and nothing else. The gateway's `deps.status()` is `read_health` and
`core.outbox_dead_count('gateway')` (§3.1, the store of M2-1) on one pool connection, then `render_status`; a
connection error becomes `db_error`, a text built with `describe()` and the exception type only. `db_error` covers a
failed pool connection while the gateway runs; in a full outage the gateway is restarting (§9.2 step 2) and has told
the owner so.

### 10.4 The health watcher (`watcher.py`; M2a-D18)

```python
class HealthWatcher:
    def __init__(self, pool, notify: Callable[[str], Awaitable[None]], *, announced: Iterable[str] = (),
                 on_change: Callable[[frozenset[str]], Awaitable[None]] | None = None,
                 interval_s: float = INTERVAL_S, clock: Callable[[], float] = time.monotonic) -> None: ...
    announced_down: frozenset[str]        # what it has told the owner is down; goes into the gateway's heartbeat detail
    async def tick(self) -> None: ...     # one observation (tests call it directly); never raises
    async def run(self) -> None: ...
```

- Watches every service of `read_health` except `gateway` itself.
- **Down:** a service not in `announced_down` that is `down` on consecutive ticks spanning at least `2 × interval_s`
  (by `clock`; three ticks at the normal cadence) → `notify("🔴 {service} is down: no heartbeat for {age}.")` and it
  joins `announced_down`. A short run of stale observations never announces: after a PC sleep every heartbeat is old
  for a moment, and a service's next beat can come up to one interval after the watcher's first tick.
- **Back:** a service in `announced_down` that is `up` → `notify("🟢 {service} is back.")` and it leaves the set.
- A service joins or leaves `announced_down` only after `notify` returned. A `notify` that raises (any Bot API error,
  `RetryAfter` included) is logged at warning and changes nothing, so the next tick that still sees the transition
  announces it.
- After each change of `announced_down` the watcher awaits `on_change(announced_down)`; the gateway passes a function
  that writes its heartbeat at once (`beat()`, §10.1). `absent` services are never announced. At start the gateway
  builds the watcher from the freshest `gateway` row's `detail.announced_down`, before its heartbeat task starts
  (§9.2 step 5), so a restart never forgets an announcement and repeats at most one message (a crash between its send
  and the beat).
- A failed read (database down) is logged and changes nothing.

### 10.5 Probes (`probes.py`)

Synchronous (`httpx.Client`, 5 s timeout), so `dsa doctor` calls them directly. The orchestrator (M2b) runs them with
`asyncio.to_thread` in a task of their own, one round every `INTERVAL_S`; its heartbeat's `detail` returns the latest
results (`detail.probes`) without waiting for a round, so a probe never delays a beat:

```python
def probe_noetrix(prov: ProviderSpec, *, transport: httpx.BaseTransport | None = None) -> ProbeResult: ...   # GET /health
def probe_argus(base_url: str, *, transport=None) -> ProbeResult: ...     # GET {base}/ : any 2xx is ok (the console
                                                                          # page; its API needs a token)
def probe_provider(prov: ProviderSpec, *, transport=None) -> ProbeResult: ...   # GET {base_url}/models with its key;
                                                                                # 401/403: "key rejected"
```

`ProbeResult(ok, ms, detail, at)` (§11); `detail` never holds a key, a token or a URL with credentials (scrubbed). The
ARGUS base URL is `ARGUS_API_URL`, default `http://127.0.0.1:8787` on the host.

`at` is the one host-clock timestamp of M2a (UTC, ISO 8601), an exception to "timestamps from the database clock": a probe
result is telemetry, nothing orders or compares by it, and `dsa doctor` probes without a database. `ms` is measured with the
host's monotonic clock. Heartbeat rows (`beat_at`) keep the database clock.

### 10.6 `dsa doctor` (`doctor.py`, `cli_doctor.py`; M2a-D19)

Moved from `cli.py` (M0) with its dataclass `DoctorCheck(name, status, detail)`, statuses `ok | warn | fail | skip`,
`run_checks(only)`, flags `--json` and `--only NAME…`, and exit codes (0 when no check fails, 1 otherwise, 2 on bad
arguments) unchanged; `cli_doctor.register(subparsers)` adds the command and `cli.py` no longer defines it.
`CHECK_NAMES`, in output order:

| Check | ok | warn | fail | skip |
|---|---|---|---|---|
| `python`, `home`, `engines`, `docker` | as M0 | as M0 | as M0 | — |
| `postgres` | conninfo configured (`DSA_DB_ADMIN_URL` or `PGHOST`), TCP reachable and a login works (`current_user`, server version) | TCP reachable, no conninfo configured | unreachable, or the login fails (detail: `describe()` and the SQLSTATE, never the URL) | — |
| `schema` | every migration file is recorded in `core.schema_migrations` | — | versions missing or a checksum differs (named) | no conninfo |
| `wsl_memory` | `docker info` reports the VM's memory (detail in GiB) | on Windows, `%USERPROFILE%\.wslconfig` sets no `memory=` under `[wsl2]` (ADR-0006 is open) | docker unreachable | — |
| `volumes` | the compose project's volume `dsagents_dsa_pg` exists (detail lists the project's volumes) | — | it is missing | docker unreachable |
| `clock` | database `now()` within 2 s of the host clock | within 60 s | further apart | no conninfo |
| `noetrix` | `probe_noetrix` of the active profile's Noetrix provider is ok | it fails (grounding degrades with a banner) | — | none configured |
| `argus` | `probe_argus` is ok | it fails (ARGUS degrades, D15) | — | — |
| `providers` | every provider of the active profile with a models endpoint and a key answers | some fail (named) | all fail | none to probe |
| `secrets` | no variable whose name matches `SECRET_NAME`, other than the shell's `PWD` and `OLDPWD` (paths), has a value of 1 to 7 characters | — | some have (named; M1 §9.6: the scrubber cannot redact them) | — |

No output contains a secret value, a token or a password; keys appear by variable name only.

## 11. Shared models (Frozen; `ds_agents/payloads.py`)

Transcribed verbatim at the start of the build (W0, §13). Every model subclasses M1's `Frozen` (frozen, `extra="forbid"`,
NFC). Each has a JSON Schema in `contracts/schemas/<file>.v1.json` (M1 §2.7's rule: `json.dumps(schema, indent=2,
sort_keys=True, ensure_ascii=True) + "\n"`, byte-compared, `DSA_WRITE_SCHEMAS=1` rewrites), written by M2-3's test.

```python
TG_LIMIT = 4096
def tg_len(text: str) -> int: ...                       # len(text.encode("utf-16-le")) // 2
def tg_cut(text: str, limit: int = TG_LIMIT) -> str: ...  # §8.1
def cut_chars(text: str, limit: int) -> str: ...        # code points: text if len(text) <= limit, else
                                                        #   text[:limit - 1] + "…" (the "…" counted inside the limit)
STALE_AFTER_S = 45                                      # §10.2
RUN_GLYPH: dict[str, str]                               # run status -> glyph, the §8.3 table
RUN_LABEL: dict[str, str]                               # run status -> label, the §8.3 table
def short_ref(run_id: str) -> str: ...                  # "…" + run_id[-6:]
def fmt_duration(s: float) -> str: ...                  # n = s rounded half up to whole seconds; n < 60: "{n} s";
                                                        #   else m = (n + 30) // 60; m < 60: "{m} min";
                                                        #   else "{m // 60} h {m % 60} min"
def fmt_usd(usd: Decimal | None) -> str | None: ...     # None or 0: None; 0 < usd < 0.005: "<$0.01";
                                                        #   else "$" + str(usd.quantize(Decimal("0.01"), ROUND_HALF_UP))

Tier = Literal["T0", "T1", "T2", "T3"]

class TgRef(Frozen):                       # tg_ref.v1.json
    chat_id: int
    message_id: int

class Button(Frozen):                      # button.v1.json: exactly one target
    text: str                              # 1..64 characters
    callback_data: str | None = None       # the §9.5 grammar
    url: str | None = None                 # https:// only
    web_app_url: str | None = None         # https:// only

class Track(Frozen):                       # track.v1.json: what core.tg_messages records for a sent message
    kind: Literal["gate", "question", "result", "problem", "notice"]   # never "progress": the follower's alone (§6.2)
    run_id: str | None = None              # RUN_ID; required for result and problem
    gate_id: str | None = None             # GATE_ID; required for gate
    batch_id: str | None = None            # required for question
    step_id: str | None = None
    revision: int | None = None

class TgSend(Frozen):                      # outbox_tg_send.v1.json (outbox kind tg.send)
    chat_id: int
    text: str                              # 1..TG_LIMIT by tg_len
    buttons: tuple[tuple[Button, ...], ...] = ()   # at most 8 rows of at most 4
    track: Track | None = None
    reply_to_message_id: int | None = None

class TgTarget(Frozen):                    # tg_target.v1.json: (chat_id and message_id) xor (kind and its id)
    chat_id: int | None = None
    message_id: int | None = None
    kind: Literal["gate", "question", "result", "problem", "notice"] | None = None
    run_id: str | None = None
    gate_id: str | None = None
    batch_id: str | None = None

class TgEdit(Frozen):                      # outbox_tg_edit.v1.json (outbox kind tg.edit)
    target: TgTarget
    text: str                              # 1..TG_LIMIT by tg_len
    buttons: tuple[tuple[Button, ...], ...] = ()

class CommandPayload(Frozen):
    reply_to: TgRef | None = None

class StartRun(CommandPayload):            # command_start_run.v1.json
    text: str                              # 1..4096 characters after strip
    tier: Tier | None = None               # forced by the owner (/ask = T0); None = intake decides
    project_id: str | None = None          # PROJECT_ID; None = setting projects.default
    attachments: tuple[str, ...] = ()      # art:// references (none from the M2a gateway)

class Cancel(CommandPayload):              # command_cancel.v1.json
    run_ref: str | None = None             # §4.3
    mode: Literal["drain", "now"] = "drain"

class Continue(CommandPayload):            # command_continue.v1.json
    run_ref: str | None = None

class Ingest(CommandPayload):              # command_ingest.v1.json
    inbox_path: str                        # POSIX path relative to the inbox: "<yyyy-mm-dd>/<message_id>_<safe_name>"
    file_name: str
    size_bytes: int                        # 0..20 MiB
    sha256: str                            # SHA256
    media_type: str
    source: Literal["telegram"] = "telegram"
    tg_file_unique_id: str
    caption: str = ""                      # at most 1024 characters

class CommandResult(Frozen):               # command_result.v1.json (core.commands.result)
    ok: bool
    code: Literal["applied", "already", "not_found", "ambiguous", "invalid_state", "invalid_payload", "internal_error"]
    message: str                           # at most 500 characters; what the owner is told
    run_id: str | None = None
    candidates: tuple[str, ...] = ()       # RUN_IDs, for "ambiguous" (at most 5)

class RunRequest(Frozen):                  # run_request.v1.json (core.runs.request)
    text: str
    attachments: tuple[str, ...] = ()
    tier_forced: Tier | None = None
    reply_to: TgRef | None = None
    actor: str                             # telegram:<id> | console:<id> | cli | system
    command_id: int | None = None

class RunCreatedData(Frozen):              # event_run_created.v1.json (event run.created)
    tier: Tier
    origin: Literal["telegram", "console", "cli", "bench", "fork"]
    project_id: str
    title: str
    actor: str

class RunStatusData(Frozen):               # event_run_status.v1.json: run.started, .draining, .paused, .paused_quota,
    status: str                            #   .resumed, .completed, .failed, .cancelled (TRD §Events)
    reason: str | None = None              # at most 500 characters
    resumable: bool | None = None
    mode: Literal["drain", "now"] | None = None
    fork_of: dict[str, Json] | None = None

class ProbeResult(Frozen):                 # probe_result.v1.json
    ok: bool
    ms: int | None = None
    detail: str = ""                       # at most 200 characters, scrubbed
    at: str                                # ISO-8601 UTC

class HeartbeatDetail(Frozen):             # heartbeat_detail.v1.json (core.heartbeats.detail)
    version: str                           # importlib.metadata.version("ds-agents")
    pid: int
    started_at: str                        # ISO-8601 UTC
    mode: str | None = None                # gateway: "owner" | "setup"
    probes: dict[str, ProbeResult] = {}    # orchestrator (M2b): noetrix, argus, provider:<name>, ...
    announced_down: tuple[str, ...] = ()   # gateway: §10.4
    counters: dict[str, int] = {}          # gateway: outbox_sent, outbox_deferred, outbox_dead
```

Validators: `Button` has exactly one of its three targets and `callback_data` matches §9.5; `TgSend.text` and
`TgEdit.text` are non-empty and fit `TG_LIMIT` by `tg_len`; `TgTarget` is one of its two forms, and the kind form names
the id its kind needs (`run_id` for result, problem; `gate_id` for gate; `batch_id` for question); `Track`
likewise; `StartRun.text` is non-blank after strip; `Ingest.inbox_path` matches
`^[0-9]{4}-[0-9]{2}-[0-9]{2}/[0-9]+_[^/\\]+$`; every `run_id` field matches `RUN_ID`.

## 12. Tests (Frozen rules)

- **Hermetic by default.** The Bot API is faked behind `httpx.MockTransport` (§2): `tests/gateway/fakebot.py` (M2-1)
  provides `FakeBotApi` (records every call as `(method, params)`; answers `getMe`, `deleteWebhook`, `getUpdates`,
  `sendMessage`, `editMessageText`, `answerCallbackQuery`, `leaveChat`, `setMyCommands`, `getFile` and the file
  download; `push(update)` queues an update and `getUpdates` serves the queue honouring `offset` (an update below the
  offset is confirmed and dropped), returning `[]` after at most 0.1 s when nothing is due; keeps the messages it holds
  so an edit can be "not modified" or "not found"; `fail(method, kind, *, times=1, retry_after=None,
  description=None)` with `kind` in `retry_after`, `bad_request`, `forbidden`, `network`, `timeout`, `conflict`),
  `make_bot(api)`, `make_request(api)` (an `HTTPXRequest` over its transport, for `serve(make_request=…)`), and update
  builders `message_update`, `command_update`, `callback_update`, `member_update`, `document_update`, `photo_update`.
  Handler tests drive a real PTB `Application` with `process_update`. No test reaches the network or the real bot.
- **Database tests** use M1's `pg` fixtures (throwaway databases, never `dsa`). Every SQL statement the gateway runs is
  executed under `SET ROLE dsa_gateway` in at least one test.
- **Crash tests (kill -9):** a child process (`sys.executable`, its own helper module under `tests/`) runs the real code
  and calls `os._exit(137)` at a named point; the parent restarts a second child and checks the rows:
  - pump (M2-3), with a `start_run`, a `cancel` drain and a `cancel now` (each with `reply_to`): after the handler's
    writes before the commit, and after the commit before the nudges. Every command is applied once (one run, one
    `run.created`), ends `done`, and has §4.5's notices at most once (none for a `start_run` that settles `ok`, one
    `cmd:<id>` row for each cancel). At the first point the second child applies it from scratch and runs its nudges;
    at the second the nudges are lost and the command stays `done` (a `reconcile` is left to M2-4, M2a-D13), except
    that the second child's sweep (§4.4 step 4) issues `cancel_step` for the `cancel now` (each child prints the
    nudges its `FakeSubstrate` received);
  - outbox consumer (M2-2): after the send before the settlement: the message is sent again by the next gateway (at
    least once: exactly two sends of it, one `done` row); before the send: exactly one send.
- **Unconfirmed updates** (M2-2, in process with the fake): an update whose text handler fails with
  `psycopg.OperationalError` before its insert is never confirmed (no `getUpdates` with a greater offset) and the
  gateway stops; a second `serve()` over the same fake inserts exactly one row for it. A handler raising another error
  advances the offset.
- **Sleep tests:** a database clock jump is simulated by moving `beat_at` and `next_attempt_at` back by the jump, and
  monotonic time by a `clock` fake:
  - watcher (M2-6): after a 10-minute jump, a service that beats again within `2 × interval_s` of the first stale tick
    (its first beat arriving `interval_s` + ε after that tick included) is never announced; one that does not is
    announced exactly once; `back` once;
  - consumer and cards (M2-2): rows deferred before the jump are sent once after it; a card dirty before the jump is
    edited once, not once per missed window.
- **ARGUS intents kept** (each has a test): an edit that changes nothing is a success and is not repeated; a failed send
  is logged and retried; `RetryAfter` is honoured and blocks only its chat; a gone card is not edited again and is logged
  once; a long text is cut to fit and the cut terminates for every limit (UTF-16, emoji count 2); a missing token refuses
  to start; a stale or garbage button is answered "no longer valid"; strangers are ignored (their callbacks get no
  `answerCallbackQuery`); the bot token never appears in a log line (message, traceback or httpx URL); a 409 `Conflict`
  from `getUpdates` (the fake's `conflict` kind) is a warning and polling goes on; shutdown closes every connection even
  when a task failed.

## 13. Work packages (Frozen)

**W0** (the M2a lead, after merging M1's build): transcribe §11 into `src/ds_agents/payloads.py` exactly; commit. Then
**wave 1** M2-1, M2-3, M2-6 in parallel → **wave 2** M2-2. At most four agents at once. A package edits only its owned
paths and imports another package's module only if that module exists before its wave (W0's `payloads.py`, M1's
modules, and in wave 2 everything of wave 1). One commit per package when it passes review.

| WP | Owns | Depends on | Acceptance tests |
|---|---|---|---|
| M2-1 Gateway handlers | `src/ds_agents/gateway/__init__.py`, `config.py`, `callbacks.py`, `handlers.py`, `store.py` (the `PgGatewayStore`: command inserts, `/runs` and heartbeat reads), `inbox.py`; `src/ds_agents/logs.py`; `tests/gateway/__init__.py`, `tests/gateway/fakebot.py`, `tests/gateway/test_handlers.py`, `tests/gateway/test_inbox.py`, `tests/gateway/test_callbacks.py`, `tests/gateway/test_gateway_sql.py`; `tests/test_logs.py` | W0 | §9.1, §9.3-§9.6: other users dropped (logged by id only), a stranger's callback unanswered; setup mode answers only `/whoami`; a group join and any later group update → `leaveChat`; each §4.1 row with its dedupe key, a redelivered update inserts nothing and replies nothing; callback answered, stale callback "no longer valid"; stale-orchestrator warning only when absent or announced down (a heartbeat 10 minutes old but not announced: the row is inserted, no warning); 25 MB file refused with guidance, a 1 MB file saved atomically with its sha256 and an `ingest` row, `safe_name` cases (traversal, reserved names, Armenian, length, empty); `/runs`, `/help`, `/start`, `/whoami` texts; `setMyCommands`-ready list; `GatewayConfig` errors name the variable; every store statement (the dead count included) under `SET ROLE dsa_gateway`; `logs.py`: the token and an env secret never appear (message, traceback, httpx URL; in json mode also a secret holding a double quote and a backslash, and a non-ASCII one), JSON shape, idempotent setup |
| M2-3 Commands and lifecycle | `src/ds_agents/engine/commands.py`, `lifecycle.py`; `src/ds_agents/ids.py`; `src/ds_agents/outbox.py`; `src/ds_agents/db/migrations/0010_outbox_gateway.sql`, `0011_gateway_reads.sql`, `0012_chat_project.sql` (committed with this contract; not edited); `contracts/schemas/` the §11 files; `tests/engine/test_commands.py`, `tests/engine/test_lifecycle.py`, `tests/engine/test_pump_crash.py`, `tests/engine/pump_child.py`, `tests/engine/test_m2a_sql.py`; `tests/test_ids.py`; `tests/test_payloads.py` | W0 | pump: dedupe (one row per key), one transaction per command on the lock connection (a lost connection before the commit leaves the row `new` with nothing applied), only registered kinds applied, singleton lock, `invalid_payload` and `internal_error` (the handler's savepoint rolled back, the rejection committed), notices with their texts and dedupe keys (none without `reply_to`), nudges after the commit and their failures logged, the sweep re-issuing `cancel_step` for a draining run with mode `now` and leaving a `drain` one alone; lifecycle: every `ALLOWED` row and a refused one, the §5.3/§5.4 tables, `drain` with and without live attempts, `now` → `cancel_step` per live attempt with `FakeSubstrate` (the in-flight call finishes, is recorded, and the next call raises `StepCancelled`), `drain` then `now` appends a second `run.draining`, `settle_drain`, `continue` of a cancelled run → `created`, of a paused run → `running`, both nudging `reconcile`; `event_actor` mapping (an unknown actor raises); run refs (§4.3 table, `short_ref` and `...` forms resolve); ids (alphabet, length, order by ms, determinism; a `created_at` with 0.501 ms gives one run id); kill -9 (§12); the migrations' pinned sha256 and every check of the evidence script as `pg` tests; payload validators (a `progress` `Track` or `TgTarget` is rejected), `cut_chars`, `fmt_duration` (59.5, 150, 3570, 7170 s) and `fmt_usd` (0.004, 0.005, 0.165), schemas regenerate byte-equal |
| M2-6 Health and doctor | `src/ds_agents/health/__init__.py`, `heartbeats.py`, `status.py`, `watcher.py`, `probes.py`, `doctor.py`; `src/ds_agents/cli_doctor.py`; `src/ds_agents/cli.py` (only the doctor command's code and its registration, nothing else in the file, and only once the merged M1 build contains M1-1's `cli.py`; granted by the lead, M2a-D21); `tests/test_cli_doctor.py` (handover: deleted, its cases moved); `tests/health/**` | W0 | stale heartbeat → `down`, freshest instance wins, `absent`; `/status` text for up, down, absent, probes, dead outbox rows and db error; watcher: debounce over `2 × interval_s`, one message per transition, a failing `notify` retried at the next tick (`tick()` never raises), `on_change` after each change, restart keeps `announced_down`, sleep (§12); probes with `MockTransport` (ok, timeout, 401, no secret in detail); doctor: every row of §10.6 with injected runners (`secrets` ignores `PWD`/`OLDPWD`), exit codes 0/1/2, `--only` order, `--json` shape, no secret in any output; M0's doctor cases kept as scenarios, with their expected outcomes per §10.6 (no conninfo → `warn`; `ok` needs an injected login; the fail detail is `describe()`) |
| M2-2 Cards, outbox consumer, assembly | `src/ds_agents/gateway/cards.py`, `outbox_consumer.py`, `app.py`; `src/ds_agents/cli_serve.py`; `contracts/golden/progress_card.v1.json`; `tests/gateway/test_cards.py`, `tests/gateway/test_outbox_consumer.py`, `tests/gateway/test_card_follower.py`, `tests/gateway/test_outbox_crash.py`, `tests/gateway/consumer_child.py`, `tests/gateway/test_app.py` | M2-1, M2-3, M2-6 | fold and render per §8.3 and the golden (scrubbed text); render-sha skip; edits coalesced to one per 3 s; `RetryAfter` defers and never blocks another chat; `dead`/`retry`/`defer` per §6.3 (a 400 "chat not found" ends `dead`); owner-only refusal; `tg.edit` by target and by `track`, and an edit whose send is still retrying for longer than 20 s applied once the send succeeds; gone cards; the follower survives `network` and `forbidden` failures (the card is edited once the fake recovers; the forbidden run is dropped); recovery at start; kill -9, unconfirmed updates and sleep (§12); the polling loop (offsets, `conflict` as a warning, the confirming `getUpdates` on a clean stop); `dsa serve gateway` exit codes 2, 3 and 70 (with its one direct message) and its clean stop; the "back" message after a stale previous heartbeat; setup mode starts no consumer; the assembly runs against the fake Bot API (`serve(make_request=…)`) and a `pg` database end to end (a `start_run` row from a text message, a card from a `run.created` event, a notice from an outbox row) |

## 14. Live acceptance

Sessions never poll the real bot (one `getUpdates` consumer per token; the lead's Telegram helper polls on demand, and
the lead keeps every other poller off during L1-L5) and never touch the
owner's compose project, `dsa-reconciler-run`, `dsagents-postgres-1` or `dsa_bakeoff_runner`. **No command runs `docker
compose` without `-p dsa-m2a-check`**, in any directory: `compose.yaml` declares `name: dsagents`, and after M1's merge a
bare command recreates the owner's `postgres` container. A containerised check follows M1 §10.3/§12: the image tag
`dsa/core:m2a-check` (never `:dev`), `-p dsa-m2a-check` on every command, one invocation with a `trap` teardown. M2a's
checks need none of this: the `pg` tests and the evidence script use `dsa-test-pg` directly. 🖐 = the owner's hands.

| # | Check | Who | How | Pass |
|---|---|---|---|---|
| S1 | Full suite | session | `uv run pytest -q` (`pg` tests on `dsa-test-pg`) | all pass |
| S2 | Lint | session | `uv run ruff check src tests prototypes scripts` | clean |
| S3 | Migrations on a throwaway database | session | `docs/notes/M2a-evidence/ddl_check.py` against `dsa-test-pg` | every check passes |
| S4 | Doctor on the host | session | `uv run dsa doctor --json` in the worktree (no `.env` there) | runs; every row has a named status; no secret printed |
| L1 | 🖐 `/whoami`, `/start`, `/help` | lead with the owner | the lead stops its own poller, runs `uv run dsa serve gateway` with `DSA_DB_URL` pointing at a throwaway database migrated to 0012 | the owner's id with "(allowed)"; the guide lists the eight commands; the command menu shows them |
| L2 | 🖐 `/status` | lead with the owner | as L1 | gateway up, orchestrator "no heartbeat yet", postgres reachable, "Probes: none reported" |
| L3 | 🖐 Progress card live | lead with the owner | as L1, plus a script that creates a run with `reply_to` = the owner's chat and appends a scripted burst of step events in that database | one card appears, updates at most every 3 s, ends ✅ |
| L4 | 🖐 Attachments | lead with the owner | send a small CSV, then a file over 20 MB | the CSV is under `workspace\inbox\<date>\` with the reply's sha256; the large file is refused with the guidance |
| L5 | 🖐 Groups and strangers | lead with the owner | add the bot to a group; a second account sends `/whoami` | the bot leaves at once; the stranger gets no reply; the log names ids only |
| L6 | Token never logged | lead | count the token's occurrences in the L1-L5 gateway log without printing it | 0 |

## 15. Deferred (not M2a)

- **M2b:** `dsa serve orchestrator` (the pump with the real substrate, heartbeats with probes in their own task, and
  the worker loop that finds runs in `created`, new and resumed, without a nudge and drives them through its normal
  path, which skips what the run already has: its `run.classified`, an approved plan revision; M2a-D13, M2a-D26);
  `cancel_step`, `reconcile` and `settle_drain` in the reconciler driver (M2-4). M2-4 also owes three things M2a relies
  on: `start_step` raises `RunNotStartable` instead of inserting when the run is not `planning`/`running` or has
  `drain_requested` (§5.3; one contract-suite case: cancel a run with no live attempt, then `start_step` inserts no row
  and appends no `step.started`); `cancel_step` works from the pump's process, which claims no run (or the worker loop
  runs §4.4's sweep for the runs it drives); `run.failed.reason` comes from the journal's scrubbed `error.message`,
  never `str(exc)`. The T0 path enqueuing `result_t0_card` (M2-5); compose services `gateway` and `orchestrator`,
  service logins, the gateway's write mount on `workspace\inbox`, `dsa secrets split` (M2-7); problem cards enqueued
  by the driver on `run.failed` and `run.paused_quota`.
- **Later:** the `ingest` handler (attaching inbox files to projects); gate and question cards and their callbacks
  (M3-6); the menu button and console links (M7, once `DS_WEBAPP_PUBLIC_URL` exists); `/budget`, `/engines`, `/kb`,
  `/research`, `/data`, `/project`, `/task`, `/plan`, `/team`, `/recipes`, `/hooks` (their milestones); documents and
  media groups in result cards (the publisher, M4-5); L3/L4 outbox consumption (M4).
- **Docs sync** at Close (the docs keeper): TRD "Telegram gateway" and "Observability" (Health) to this contract; the
  pinned-versions row (`python-telegram-bot` without `[ext]`), the `M2 → 0010-0019` text and the api's dedupe key
  (`api:<request id>`, §4.1) are outside M2's sections, so they go to the lead.

## 16. Revisions

**Revision 1 (2026-11-11, work package GW-W1, approved by the lead; plan in `docs/notes/WIDGETS_PLAN.md`).** A run's
progress card may be a Telegram widget (Bot API 10.4) instead of a text message, behind a variable that is off by default.
With the variable off, nothing in this file changes. No table, grant, shared model, outbox kind, update type or handler
changes. CONSENSUS D2 already covers the calls ("core methods + `do_api_request` for gaps").

- **§9.1.** `GatewayConfig` gains `widgets: frozenset[str] = frozenset()`, read from `DSA_TELEGRAM_WIDGETS`: unset, empty
  or `off` gives the empty set; `progress` gives `{"progress"}`; the value is trimmed and lower-cased; anything else raises
  `GatewayConfigError` naming the variable.
- **§8.4.** `CardFollower(..., widgets: bool = False)`. With `widgets` true, the progress card of a run whose tier is not
  `T0` is a widget; a `T0` run keeps the text card. Which runs get a card, the fold, the triggers, the 3 s window, the
  start rules and the handling of `RetryAfter`, `NetworkError` and a gone message are unchanged.
  - **Tier is read when the card is first sent:** a card already shown as a widget stays one if intake later sets the run
    to `T0` (the `t1_none` "ask" answer); only a card not yet a widget is held back by `T0`.
  - **Compose:** the gateway service forwards `DSA_TELEGRAM_WIDGETS: "${DSA_TELEGRAM_WIDGETS:-}"` (empty = off), also M2b §10.1.
  - **Send:** `sendWidget` with `chat_id` (the owner's), `html` (the constant file `gateway/widget_progress.html`, the
    same bytes for every run), `chat_data` (the state), `caption`, `protect_content` true and, when the card has buttons,
    `reply_markup`. Never `allow_queries`, `is_shared`, `public_data` or `parse_mode`. The row in `core.tg_messages` is
    kind `progress`, as for a text card.
  - **State** (`chat_data`; `contracts/schemas/widget_progress_state.v1.json`, model `gateway.widgets.ProgressState`):
    RFC 8785 JSON of `v` (1), `ref` (`short_ref`), `title`, `tier`, `status`, `label` (`RUN_LABEL`), `steps` (objects
    `i` step id, `s` state, and, when present, `a` attempt above 1 and `d` degradation; fold order), and, when present,
    `more` (steps left out), `eta` (§8.3's ETA text), `spend` (`fmt_usd`), `note` (while the run is not terminal) and
    `err` (a failed run). It holds no field §8.3's text card does not show. `title`, `note`, `err`, step ids and
    degradations pass `redact.scrub_text(text, secrets={})`. At most `MAX_WIDGET_STEPS` steps (the newest) are kept. The
    state is fitted to `STATE_MAX_BYTES` of UTF-8, in this order until it fits: drop `note`; drop the oldest step and
    count it in `more`, one at a time; cut `err` to 100 characters; cut `title` to 30. A state that still does not fit
    raises `ValueError`.
  - **Caption** (plain text, M2a-D2; what an app without widgets shows): §8.3's first two lines, then `⚠️ {error}` for a
    failed run with a reason; scrubbed, then `tg_cut` to `CAPTION_MAX`.
  - **Buttons:** `render_progress(...).buttons`, unchanged, so §9.5's callbacks are unchanged.
  - **Update:** `editMessageWidgetData` (`chat_id`, `message_id`, `chat_data`) when the state differs from the one shown;
    `editMessageCaption` (`caption`, `reply_markup`) when the caption or the buttons differ. A card read from the database
    gets both. "message is not modified" is success; "message to edit not found" is a gone card (§6.4).
  - **`widgets_unavailable`** (a named degradation; the gateway writes no events, so it is one WARNING log line and one
    notice to the owner per process: "⚠️ widgets_unavailable: Telegram refused the status widget ({error type}). Progress
    cards are text until the gateway restarts."). It happens when the widget file cannot be read or fails
    `check_widget_html`, when `sendWidget` answers `BadRequest` or `EndPointNotFound`, and when an edit of a widget this
    process sent or edited answers a `BadRequest` other than the two above. From then on every new card is a text card; a
    widget this process already shows, and a card read from the database, is still edited as a widget first (a text card
    falls back as below). A refused send is followed at once by the text card of that run; a refused edit drops the run as
    §8.4 says. The notice is sent under §6.3's rules until Telegram takes it: `RetryAfter` blocks the chat (the run's text
    card waits for the block too) and a network error retries after `retry_delay_s`; any other refusal is logged and ends it.
  - **A card from before the variable changed.** With `widgets` true, a card read from the database whose first widget
    edit answers `BadRequest` is a text message: it is edited as text from then on, without `widgets_unavailable`. With
    `widgets` false, a leftover widget's `editMessageText` is refused and the run is dropped as §8.4 says.
  - **`check_widget_html(html)`** raises `ValueError` unless the UTF-8 size is 1 to `HTML_MAX_BYTES`, `len(zlib.compress(
    html_bytes, 9))` is at most `HTML_MAX_ZLIB_BYTES` and there is no NUL. The limits are Telegram's (`sendWidget`, read
    2026-11-11): 32768 and 4096 bytes; `chat_data` 1024 bytes; caption 1024.
  - **The widget file** draws only from `TelegramWidget.chatData`, at start and on `chatDataChanged`, with `textContent`;
    it sends no request, opens no link, stores nothing and reads no clock.
- **§7.** For a widget, `last_render_sha256` is `digest({"caption", "chat_data", "buttons"})`.
- **§9.7.** "Never edits a card more than once per 3 s" reads, for a widget: one update per 3 s, an update being at most
  one `editMessageWidgetData` and one `editMessageCaption`.
- **§12.** `FakeBotApi` also answers `sendWidget`, `editMessageWidgetData` and `editMessageCaption`, and refuses
  `editMessageText` on a widget message. The follower's widget tests run on an in-memory pool (`tests/gateway/
  test_widgets.py`); they add no SQL statement, so §12's `SET ROLE dsa_gateway` rule has nothing new to cover.
  `contracts/golden/widget_progress.v1.json` holds, for each case of `progress_card.v1.json`, `{name, chat_data, caption,
  buttons, sha256}`, plus the sha256 of the widget file; it is written by `DSA_WRITE_SCHEMAS=1`.
- **Live acceptance** (the owner, on the real bot, later): rows W1-W9 of `docs/notes/WIDGETS_PLAN.md` §4.3.
