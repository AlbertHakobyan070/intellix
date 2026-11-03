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
| M2a-D5 | The gateway reaches the outbox only through three `SECURITY DEFINER` functions that serve consumer `gateway` and side effect `L1`; the consumer sends only to the owner's private chat and refuses any other `chat_id` | §3, §6 |
| M2a-D6 | The gateway is a singleton (advisory lock `dsa:gateway`), so its outbox needs no lease logic while running; in-flight rows of a dead predecessor are recovered at start | §6, §9.2 |
| M2a-D7 | A permanent delivery failure is `failed` with `next_attempt_at = 'infinity'` ("dead"); network errors retry without limit (backoff capped at 300 s); `RetryAfter` defers the row without counting an attempt and blocks only its chat | §6.3 |
| M2a-D8 | Setup mode: with `DSA_TELEGRAM_ALLOWED_USER_ID` unset, only `/whoami` answers (anyone, in a private chat). With it set, every other user is dropped and logged by id only, private chats only, groups and channels are left | §9.3 |
| M2a-D9 | Attachments of at most 20 MiB are saved to `inbox/<UTC date of the message>/<message_id>_<safe name>` and recorded as an `ingest` command; M2a registers no `ingest` handler, so the command waits for the milestone that builds ingest, and the owner is told so | §9.6 |
| M2a-D10 | The command pump takes only kinds with a registered handler (M2a: `start_run`, `cancel`, `continue`); every other kind stays `new` until a later piece registers its handler | §4.4 |
| M2a-D11 | The pump is a singleton (advisory lock `dsa:command-pump`) with three phases, take → apply → settle; a dead pump's `taken` rows are re-applied at start, so every handler is idempotent; `start_run` derives its run id from the command | §4.4 |
| M2a-D12 | Cancel has two modes: `drain` (the default: no new step starts, running steps finish, state is kept; FR-64, SPEC §6) and `now` (`RunSubstrate.cancel_step` for each live attempt: the call in flight finishes and stays recorded, the attempt stops at its next call boundary). The plan's "drain finishes the current call" is `now` | §5.3 |
| M2a-D13 | `reconcile` (after `start_run` and `continue`) and `cancel_step` (after `cancel now`) are nudges issued after the commit; the database rows are the truth. M2-4's worker loop must find runs in `created` and resumed runs without a nudge | §4.4, §15 |
| M2a-D14 | A default project `chat` (data policy `redacted`) and the setting `projects.default`; a run's tier is the forced tier, else a provisional `T0` until `run.classified` | §3, §5.2 |
| M2a-D15 | A run reference is the full run id or the last 6 or more characters of its ULID; without one, the single run the command can apply to, else an `ambiguous` rejection listing the candidates | §4.3 |
| M2a-D16 | The pump tells the owner every outcome through the outbox (dedupe key `cmd:<id>`); the gateway replies directly only to its own commands, and warns when the orchestrator's heartbeat is stale | §4.5, §9.5 |
| M2a-D17 | A service's health is its freshest instance's heartbeat: up while `beat_at` is at most 45 s old (database clock). Probes need keys, so they run in the orchestrator and travel in its heartbeat `detail`; the gateway's `/status` reads heartbeats only | §10 |
| M2a-D18 | Health-change messages are debounced: a service is announced down only after two consecutive watcher ticks see it stale (the sleep rule); the announced state persists in the gateway's own heartbeat `detail` | §10.4 |
| M2a-D19 | `dsa doctor` keeps M0's checks, flags and exit codes and adds `schema`, `wsl_memory`, `volumes`, `clock`, `noetrix`, `argus`, `providers`, `secrets`, each with a fixed fail/warn rule | §10.6 |
| M2a-D20 | Ownership: `gateway/app.py` and `cli_serve.py` (the assembly) belong to M2-2, the last wave, not M2-1; the shared models `ds_agents/payloads.py` are transcribed from §11 at the start of the build (W0); `ds_agents/ids.py`, `outbox.py` (M2-3) and `logs.py` (M2-1) are new | §13 |
| M2a-D21 | M2-6 needs `src/ds_agents/cli.py` (M1-1's) and `tests/test_cli_doctor.py` (M0's) handed over under SCHEDULE rule 6 to move `dsa doctor` out of `cli.py` | §13 |
| M2a-D22 | The gateway reads spend through a view `core.run_spend` (committed `llm_usd` per run), not through `llm.call` events, whose `data` may be offloaded to the CAS above 8 KB (M1 §8.2) | §3.2 |
| M2a-D23 | `core.tg_messages` gains `gone_at` and `created_at`, one progress card per (chat, run), and lookup indexes | §3.2, §7 |
| M2a-D24 | The gateway gets `SELECT` on the single column `core.commands.dedupe_key`, because `ON CONFLICT (dedupe_key)` needs it (measured); the untargeted form would swallow future unique indexes | §3.2 |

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
| `ds_agents.redact.scrub_text`, `secret_values`, `SECRET_NAME` | log redaction (§9.8), error texts, the doctor's `secrets` check |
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
| `src/ds_agents/db/migrations/0010_outbox_gateway.sql` | `core.outbox_take`, `core.outbox_settle`, `core.outbox_recover` (§3.1) and their grants |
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
    --   'dead'  -> status failed, next_attempt_at 'infinity' (never taken again), result p_result
    -- lease_until is cleared in every case. Any other p_outcome, or p_delay_s outside 0..86400 for retry and defer,
    -- raises SQLSTATE 22023.
core.outbox_recover(p_consumer text) RETURNS integer
    -- p_consumer must be 'gateway'. Every in_flight row goes back to pending, next_attempt_at now(), lease_until
    -- NULL; returns the count. Called once at gateway start, after the singleton lock (§9.2).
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
- A redelivered update (after a crash before the offset moved) hits the unique `dedupe_key` and inserts nothing; the
  gateway then sends nothing either (§9.5).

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
compared upper-case). The short form shown everywhere is `…` + the last 6 characters (`short_ref(run_id)` in
`ds_agents/ids.py`). Resolution (`resolve_run(conn, ref, *, candidates: set[RunStatus])`):

| `run_ref` | Exactly one match | None | Several |
|---|---|---|---|
| given | that run (any status: the handler then checks the status) | `not_found` | `ambiguous` |
| absent | the single run whose status is in `candidates` | `not_found` | `ambiguous`, listing up to 5 candidates as `…<short> <title>` |

### 4.4 The pump (`ds_agents/engine/commands.py`, M2a-D10, M2a-D11)

```python
Handler = Callable[[PumpContext, CommandRow], Awaitable[CommandResult]]

@dataclass(frozen=True)
class CommandRow:
    id: int
    kind: str
    run_id: str | None
    payload: dict[str, Json]
    actor: str
    dedupe_key: str | None
    status: Literal["new", "taken", "done", "rejected"]
    created_ms: int                 # created_at in Unix milliseconds (database clock)

@dataclass(frozen=True)
class PumpContext:
    conninfo: str
    substrate: RunSubstrate
    engines_profile: Callable[[], str]     # the active engines profile name (the orchestrator wires the registry)
    owner_chat: int | None                 # the owner's chat id for notices without reply_to (None: no notice)

class PumpLockUnavailable(RuntimeError): ...   # another pump holds dsa:command-pump
class PumpLockLost(RuntimeError): ...          # the lock connection failed its probe

def register_handler(kind: str, handler: Handler) -> None: ...   # kind must be in the core.commands.kind CHECK;
                                                                 # registering a kind twice raises ValueError
class CommandPump:
    def __init__(self, ctx: PumpContext, *, poll_s: float = 5.0, probe_s: float = 5.0) -> None: ...
    async def run(self) -> None: ...       # until cancelled; raises PumpLockUnavailable / PumpLockLost
    async def run_once(self) -> int: ...   # take and process every due command, then return how many (tests)
```

1. **Singleton.** A dedicated connection (`pool.connect`, keepalives) takes
   `pg_try_advisory_lock(hashtextextended('dsa:command-pump', 0))`; false raises `PumpLockUnavailable`. Every `probe_s`
   it runs `SELECT 1`; a failure is retried twice, 1 s apart, then `PumpLockLost` is raised (the service exits 70, as
   ADR-0001's lease does).
2. **Recovery.** Before the first take, every row with status `taken` is processed again from phase (b), oldest first:
   its pump died after taking it.
3. **Take** (phase a, its own transaction): `UPDATE core.commands SET status = 'taken', taken_at = now() WHERE id =
   (SELECT id FROM core.commands WHERE status = 'new' AND kind = ANY(<registered kinds>) ORDER BY id LIMIT 1 FOR UPDATE
   SKIP LOCKED) RETURNING …`. Commands are applied one at a time, in id order.
4. **Apply** (phase b): the payload is validated with the kind's model (`invalid_payload` lists the failing field paths,
   never values); then the handler runs. Handlers are idempotent: applying a command a second time (after a crash)
   changes nothing more and returns a result of the same code (an `applied` may become `already`).
5. **Settle** (phase c, one transaction): `status = 'done'` (result `ok`) or `'rejected'` (not `ok`), `result =
   CommandResult.model_dump(mode="json")`, `done_at = now()`; plus the owner notice of §4.5 in the same transaction.
6. **After the commit** the handler's nudges run (§5): `substrate.reconcile(run_id)` and `substrate.cancel_step(ref,
   reason)`, each under a 30 s timeout. A nudge that raises or times out is logged at error level with the command id;
   the command stays settled, because the rows are the truth (M2a-D13).
7. **Errors.** `psycopg.OperationalError` (the database is unreachable) propagates out of `run()`: the command stays
   `taken` and is recovered by the next pump. Any other exception from a handler settles the command `rejected` with code
   `internal_error`, message `"<ExceptionType>: <scrub_text(str(exc))[:300]>"`, and is logged with its traceback.
8. **Wake-up.** `LISTEN commands` on its own connection; a notification only wakes the loop, which takes until nothing
   is due; it also wakes every `poll_s`.

`run_id_for_command(command_id, created_ms)` (`ids.py`) is `"run_" + ulid(created_ms,
sha256(b"dsa:run:command:%d" % command_id).digest()[:10])`, so a re-applied `start_run` finds its run already inserted.

### 4.5 Command results and owner notices (Frozen texts)

`CommandResult(ok, code, message, run_id=None, candidates=())` with `code` one of `applied`, `already`, `not_found`,
`ambiguous`, `invalid_state`, `invalid_payload`, `internal_error`.

After settling, a notice `TgSend(chat_id=reply_to.chat_id, text=…)` is enqueued with `dedupe_key = "cmd:<id>"`,
`run_id` of the command's run (if any), for every command whose `payload.reply_to` is set, **except** an `applied`
`start_run` (its progress card is the answer). `{t}` is the run title cut to 40 characters, `{r}` its short ref (`…` +
6 characters):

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
{status label}; it cannot be {verb}ed.` (`cancel` → `cancelled`, `continue` → `resumed`, §8.3 labels);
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
| `running` | `awaiting_gate`, `draining`, `paused`, `paused_quota`, `completed`, `failed`, `cancelled` |
| `draining` | `cancelled`, `completed`, `failed` |
| `paused`, `paused_quota` | `running`, `draining`, `cancelled` |
| `cancelled` | `running` (continue only, §5.4) |
| `completed`, `failed` | — (terminal) |

```python
TERMINAL = frozenset({"completed", "failed", "cancelled"})
CANCELLABLE = frozenset({"created", "planning", "awaiting_gate", "running", "paused", "paused_quota"})
RESUMABLE = frozenset({"cancelled", "paused", "paused_quota"})        # cancelled only with resumable = true (§5.4)
LIVE_ATTEMPT = ("running", "waiting_gate")                            # core.step_attempts statuses (step_one_live)

class LifecycleError(RuntimeError): ...
class RunNotFound(LifecycleError): ...            # run_id
class UnknownProject(LifecycleError): ...         # project_id
class InvalidTransition(LifecycleError): ...      # run_id, current, to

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
  `status = 'created'`, `title` = the first line of the text, whitespace collapsed, cut to 80 characters with `…`,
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
| `draining` | `now` | nothing | `applied` | `cancel_step` for each live attempt |
| `cancelled` | any | nothing | `already` | — |
| `completed`, `failed` | any | nothing | `invalid_state` | — |

`reason` is `"owner"` for actor `telegram:*`. `settle_drain` (called by the driver, M2-4, after any attempt of a draining
run ends): if the run is `draining` and has no live attempt, it moves to `cancelled` with `run.cancelled` `{status,
reason: "drained", resumable: true}`; otherwise it does nothing. Running steps finishing while draining is the driver's
part: `schedule()` emits no `StartStep` while draining (TRD §Scheduling), and M2-4 calls `settle_drain`.

### 5.4 `continue` (`resume`)

| Current status | Effect, in one transaction | Result | Nudge |
|---|---|---|---|
| `cancelled` whose latest `run.cancelled` event has `resumable = true`, `paused`, `paused_quota` | `drain_requested = false`; `running` with `run.resumed` `{status: "running", reason}` | `applied` | `reconcile(run_id)` |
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
def short_ref(run_id: str) -> str: ...             # "…" + run_id[-6:]
```

`ms` always comes from the database clock (a row's timestamp or `clock_timestamp()`), never from Python. M3 uses
`new_ulid` for `gate_` and `q_` ids.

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
  the row `done` with `{"message_id": n}`.
- `tg.edit`: the target is `chat_id`+`message_id`, or the newest live (`gone_at IS NULL`) `core.tg_messages` row matching
  `kind` and its `run_id` / `gate_id` / `batch_id`. No row yet: `retry` after 5 s, at most 5 attempts, then `dead`
  `{"error": "edit target not found"}`. The edit follows §6.4; a gone message sets `gone_at = now()` and settles `done`
  `{"gone": true}`. An edit also updates `last_render_sha256` and `last_edit_at`.
- The consumer keeps counters `sent`, `deferred`, `dead` since start; they go into the gateway's heartbeat `detail`
  (§10.1) and `/status` shows `dead` when it is not 0.

### 6.3 Errors (M2a-D7)

| Error from the Bot API call | Settle | Effect on the chat |
|---|---|---|
| none | `done` | — |
| `RetryAfter(n)` | `defer` by `n` s (not counted) | every row and card edit of that chat waits `n` s; other chats go on |
| `BadRequest` (other than §6.4's), `Forbidden`, `InvalidToken` | `dead` with `{"error": {"type", "message"}}` (message scrubbed, at most 300 characters), logged at error level | — |
| `NetworkError` or `TimedOut` | `retry` after `min(300, 5 · 3^(attempts-1))` s, without limit (a send that timed out may have arrived: at least once) | — |
| any other exception | `dead`, logged with its traceback | — |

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
{step glyph} {step_id}[ (attempt {n})][ — {degradation}]        one line per step, at most 20, in fold order
… and {k} more steps                                            when more than 20 (the newest 20 by fold order stay)
ETA {p50}–{p80} ({basis text})[ · spend {usd}]                  ETA only while the run is not terminal
spend {usd}                                                     when there is spend but no ETA line
Last: {last_note}                                               while the run is not terminal
⏹ Cancelling: the running steps finish, then the run stops.     status draining
⚠️ {error, cut to 300 characters}                               status failed
```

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

Step glyphs: `ready` ⏳, `queued` ⏳ (with ` (queued)` after the id), `running` 🔄, `waiting_gate` ⏸ (with ` — waiting
for you`), `waiting_question` ❓ (with ` — question for you`), `succeeded` ✅, `degraded` ⚠️, `failed` ❌, `skipped` ⏭,
`cancelled` 🚫. Durations: under 60 s `{s} s`; under 1 h `{m} min` (rounded); else `{h} h {m} min`. `basis text` is
`from {n} past runs` for `history` and `prior` for `prior`. Spend: `$` with two decimals, or `<$0.01` for 0 < usd <
0.005; no spend part when usd is 0 or None. `{r}` is `short_ref`.

Buttons (one row, in this order): `⏹ Cancel` → `run:cancel:<id>` while the status is in `CANCELLABLE`; `⏹ Stop now` →
`run:stop:<id>` while `draining`; `▶ Continue` → `run:continue:<id>` when `paused`, `paused_quota`, or `cancelled` with
`resumable` true; `Open in console` → `web_app_url = {console_url}/#/runs/{id}` when `console_url` is set.

`contracts/golden/progress_card.v1.json` (written by M2-2's test from this section, never edited to make a test pass)
holds at least: a T0 run created and answered; a three-step run with a retry, a degradation, a gate wait and ETA; a
draining run; a failed run; a run with 25 steps; a run whose title holds emoji, Armenian text and `_*[`; each as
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

- `problem_card`, failed: `❌ {title} ({r}) failed.\n{detail cut to 1000}`; paused_quota: `⏸ {title} ({r}) is paused:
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
closes) runs `asyncio.run(serve(config), loop_factory=SelectorEventLoop on win32)` (M1 §3.2):

1. `setup_logging("gateway")`; `GatewayConfig.from_env()`; a `GatewayConfigError` or `DbConfigError` exits 2 with
   its message.
2. A dedicated lock connection takes `pg_try_advisory_lock(hashtextextended('dsa:gateway', 0))`: false exits 3
   ("another gateway is running"). It is probed every 5 s; a failure is retried twice, 1 s apart, then the process exits
   70 (a container restart recovers, §6.2).
3. A pool (`make_pool(conninfo, name="gateway", max_size=4)`) and one listener connection (`LISTEN run_events`, `LISTEN
   outbox`).
4. The PTB `Application` with `HTTPXRequest(connect_timeout=10, read_timeout=30, write_timeout=30, pool_timeout=10)`,
   `handlers.register(app, deps)`, an error handler that logs a 409 `Conflict` as a warning ("another poller uses this
   bot token") and everything else at error level; `setMyCommands` with §9.4's list; long polling with `timeout=50`,
   `allowed_updates=["message", "callback_query", "my_chat_member"]`, `drop_pending_updates=False` (updates kept by
   Telegram while the PC slept are processed).
5. Owner mode starts four tasks: the outbox consumer (§6.2), the card follower (§8.4), the heartbeat (§10.1) and the
   health watcher (§10.4). Setup mode starts only the heartbeat.
6. SIGTERM, SIGINT or Ctrl-C stop polling, let in-flight sends finish for up to 10 s, close every connection and exit 0.
   Any other exception is logged (critical) and exits 1. A task that dies stops the process (exit 1): nothing runs half.

### 9.3 Access (M2a-D8; `handlers.py`, M2-1)

A `TypeHandler(Update, …)` in group −1 runs first and stops (`ApplicationHandlerStop`) every update that is not allowed:

| Update | Owner mode | Setup mode |
|---|---|---|
| from the owner, in a private chat | allowed | — |
| `/whoami` from anyone, in a private chat | dropped unless from the owner | allowed |
| `my_chat_member` adding the bot to a group, supergroup or channel | handled: `leave_chat`, logged with the chat id and the adder's user id | same |
| anything else | dropped, logged at info as `dropped update {update_id} from user {id}` (no content) | same |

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
| `/runs` | — | `Recent runs:` then, for the 10 newest runs, `{run glyph} {r} {tier} {status label} — {title cut to 40}[ · {spend}]`; no run: `No runs yet. Send a question to start one.` |
| another command | — | `Unknown command. /help lists the commands.` |
| a sticker, voice note, video or other message | — | `I understand text messages, documents and photos for now.` |
| a document or photo | §9.6 | §9.6 |

### 9.5 Replies after a command row

- Inserted, orchestrator healthy (its freshest heartbeat at most 45 s old): no reply. The pump's notice (§4.5) or the
  progress card answers.
- Inserted, orchestrator stale or absent: `⏳ Queued. The orchestrator is not running (last heartbeat {age} ago), so
  nothing happens until it is back.` (`(no heartbeat yet)` instead of the parenthesis when it never beat; `{age}` in §8.3's
  duration format).
- Not inserted (a redelivered update): no reply.
- A callback is always answered within the handler (`answer_callback_query`, at most 200 characters): `Cancel
  requested`, `Stop requested`, `Resume requested`; a malformed, unknown or not-allowed callback: `This button is no
  longer valid.`.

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
  characters); empty → `file`. A photo is named `photo_{file_unique_id}.jpg`.
- The `ingest` row: `Ingest(inbox_path="<yyyy-mm-dd>/<message_id>_<safe_name>", file_name=<original or photo name>,
  size_bytes, sha256, media_type=<mime_type or "image/jpeg">, tg_file_unique_id, caption=<caption or "">, reply_to)`.
- Reply: `📥 Saved to the inbox: {inbox_path} ({size}, sha256 {first 12 hex}…). Attaching inbox files to a project is
  not built yet; the file waits in the inbox.`, plus §9.5's stale-orchestrator line when it applies.

### 9.7 What the gateway never does

It holds no run state (TRD), never reads `core.journal`, `core.ledger` or `core.outbox` directly, never sends to a
chat other than the owner's (setup-mode `/whoami` replies to the asker's own private chat), never logs message content
from strangers, and never edits a card more than once per 3 s.

### 9.8 Logging (`ds_agents/logs.py`, M2-1)

```python
def setup_logging(service: str, *, fmt: str | None = None, stream: TextIO | None = None) -> None: ...
    # fmt: DSA_LOG_FORMAT ("json" | "text"; default "text"); anything else raises ValueError naming the variable.
    # One stderr handler on the root logger, level INFO; httpx and httpcore at WARNING. Every formatted line (message,
    # traceback and stack) passes through redact.scrub_text and then through _TG_TOKEN
    # (r"bot\d{5,}:[A-Za-z0-9_-]{30,}" -> "bot<redacted>"). json: one object per line
    # {"ts": ISO-8601 UTC, "level", "logger", "service", "msg", "exc"?}. sys.excepthook and threading.excepthook log
    # through it (KeyboardInterrupt keeps Python's handling). Calling it twice adds no second handler.
```

M2b's orchestrator uses the same function.

## 10. Health (Frozen; `ds_agents/health/`, M2-6)

### 10.1 Heartbeats (`heartbeats.py`)

```python
INTERVAL_S = 15
STALE_AFTER_S = 45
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
def render_status(health: list[ComponentHealth], db_now: datetime | None, *, db_error: str | None = None) -> str: ...
```

```
DS Agents status (database clock {HH:MM:SS}Z)
{🟢|🔴|⚪} {service} — {up, beat {age} ago | down, last beat {age} ago | no heartbeat yet}
🟢 postgres — reachable
Probes (from the orchestrator, {age} ago):
{🟢|🔴} {name} — {ms} ms | {detail}
Outbox: {n} messages could not be delivered (see the gateway log).
```

The probes block lists the `probes` of the orchestrator's `detail` (§10.5); without any: `Probes: none reported (the
orchestrator reports them).` The outbox line appears only when the gateway's `detail.counters["outbox_dead"]` is above 0.
With `db_error`: `🔴 postgres — unreachable ({db_error})` and nothing else. The gateway's `deps.status()` is
`read_health` then `render_status` on a pool connection; a connection error becomes `db_error`, a text built with
`describe()` and the exception type only.

### 10.4 The health watcher (`watcher.py`; M2a-D18)

```python
class HealthWatcher:
    def __init__(self, pool, notify: Callable[[str], Awaitable[None]], *, announced: Iterable[str] = (),
                 interval_s: float = INTERVAL_S, clock: Callable[[], float] = time.monotonic) -> None: ...
    announced_down: frozenset[str]        # what it has told the owner is down; goes into the gateway's heartbeat detail
    async def tick(self) -> None: ...     # one observation (tests call it directly)
    async def run(self) -> None: ...
```

- Watches every service of `read_health` except `gateway` itself.
- **Down:** a service not in `announced_down` that is `down` on two consecutive ticks at least `interval_s` apart (by
  `clock`) → `notify("🔴 {service} is down: no heartbeat for {age}.")` and it joins `announced_down`. One stale
  observation never announces: after a PC sleep every heartbeat is old for a moment, and the services beat again within
  one interval.
- **Back:** a service in `announced_down` that is `up` → `notify("🟢 {service} is back.")` and it leaves the set.
- `absent` services are never announced. At start the gateway passes the `announced_down` of its previous instance's
  heartbeat `detail` (the freshest `gateway` row), so a restart neither repeats nor forgets an announcement.
- A failed read (database down) is logged and changes nothing.

### 10.5 Probes (`probes.py`)

Synchronous (`httpx.Client`, 5 s timeout), so `dsa doctor` calls them directly and the orchestrator (M2b) runs them
with `asyncio.to_thread` before each beat, putting the results in `detail.probes`:

```python
def probe_noetrix(prov: ProviderSpec, *, transport: httpx.BaseTransport | None = None) -> ProbeResult: ...   # GET /health
def probe_argus(base_url: str, *, transport=None) -> ProbeResult: ...     # GET {base}/ : any 2xx is ok (the console
                                                                          # page; its API needs a token)
def probe_provider(prov: ProviderSpec, *, transport=None) -> ProbeResult: ...   # GET {base_url}/models with its key;
                                                                                # 401/403: "key rejected"
```

`ProbeResult(ok, ms, detail, at)` (§11); `detail` never holds a key, a token or a URL with credentials (scrubbed). The
ARGUS base URL is `ARGUS_API_URL`, default `http://127.0.0.1:8787` on the host.

### 10.6 `dsa doctor` (`doctor.py`, `cli_doctor.py`; M2a-D19)

Moved from `cli.py` (M0) with its dataclass `DoctorCheck(name, status, detail)`, statuses `ok | warn | fail | skip`,
`run_checks(only)`, flags `--json` and `--only NAME…`, and exit codes (0 when no check fails, 1 otherwise, 2 on bad
arguments) unchanged; `cli_doctor.register(subparsers)` adds the command and `cli.py` no longer defines it.
`CHECK_NAMES`, in output order:

| Check | ok | warn | fail | skip |
|---|---|---|---|---|
| `python`, `home`, `engines`, `docker` | as M0 | as M0 | as M0 | — |
| `postgres` | TCP reachable and, when `DSA_DB_ADMIN_URL` or `PGHOST` is set, a login works (`current_user`, server version) | TCP reachable, no conninfo configured | unreachable, or the login fails (detail: `describe()` and the SQLSTATE, never the URL) | — |
| `schema` | every migration file is recorded in `core.schema_migrations` | — | versions missing or a checksum differs (named) | no conninfo |
| `wsl_memory` | `docker info` reports the VM's memory (detail in GiB) | on Windows, `%USERPROFILE%\.wslconfig` sets no `memory=` under `[wsl2]` (ADR-0006 is open) | docker unreachable | — |
| `volumes` | the compose project's volume `dsagents_dsa_pg` exists (detail lists the project's volumes) | — | it is missing | docker unreachable |
| `clock` | database `now()` within 2 s of the host clock | within 60 s | further apart | no conninfo |
| `noetrix` | `probe_noetrix` of the active profile's Noetrix provider is ok | it fails (grounding degrades with a banner) | — | none configured |
| `argus` | `probe_argus` is ok | it fails (ARGUS degrades, D15) | — | — |
| `providers` | every provider of the active profile with a models endpoint and a key answers | some fail (named) | all fail | none to probe |
| `secrets` | no variable named like `SECRET_NAME` has a value of 1 to 7 characters | — | some have (named; M1 §9.6: the scrubber cannot redact them) | — |

No output contains a secret value, a token or a password; keys appear by variable name only.

## 11. Shared models (Frozen; `ds_agents/payloads.py`)

Transcribed verbatim at the start of the build (W0, §13). Every model subclasses M1's `Frozen` (frozen, `extra="forbid"`,
NFC). Each has a JSON Schema in `contracts/schemas/<file>.v1.json` (M1 §2.7's rule: `json.dumps(schema, indent=2,
sort_keys=True, ensure_ascii=True) + "\n"`, byte-compared, `DSA_WRITE_SCHEMAS=1` rewrites), written by M2-3's test.

```python
TG_LIMIT = 4096
def tg_len(text: str) -> int: ...                       # len(text.encode("utf-16-le")) // 2
def tg_cut(text: str, limit: int = TG_LIMIT) -> str: ...  # §8.1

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
    kind: Literal["progress", "gate", "question", "result", "problem", "notice"]
    run_id: str | None = None              # RUN_ID; required for progress, result and problem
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
    kind: Literal["progress", "gate", "question", "result", "problem", "notice"] | None = None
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
the id its kind needs (`run_id` for progress, result, problem; `gate_id` for gate; `batch_id` for question); `Track`
likewise; `StartRun.text` is non-blank after strip; `Ingest.inbox_path` matches
`^[0-9]{4}-[0-9]{2}-[0-9]{2}/[0-9]+_[^/\\]+$`; every `run_id` field matches `RUN_ID`.

## 12. Tests (Frozen rules)

- **Hermetic by default.** The Bot API is faked behind `httpx.MockTransport` (§2): `tests/gateway/fakebot.py` (M2-1)
  provides `FakeBotApi` (records every call as `(method, params)`; answers `getMe`, `sendMessage`, `editMessageText`,
  `answerCallbackQuery`, `leaveChat`, `setMyCommands`, `getFile` and the file download; keeps the messages it holds so an
  edit can be "not modified" or "not found"; `fail(method, kind, *, times=1, retry_after=None, description=None)` with
  `kind` in `retry_after`, `bad_request`, `forbidden`, `network`, `timeout`), `make_bot(api)`, and update builders
  `message_update`, `command_update`, `callback_update`, `member_update`, `document_update`, `photo_update`. Handler tests
  drive a real PTB `Application` with `process_update`. No test reaches the network or the real bot.
- **Database tests** use M1's `pg` fixtures (throwaway databases, never `dsa`). Every SQL statement the gateway runs is
  executed under `SET ROLE dsa_gateway` in at least one test.
- **Crash tests (kill -9):** a child process (`sys.executable`, its own helper module under `tests/`) runs the real code
  and calls `os._exit(137)` at a named point; the parent restarts a second child and checks the rows:
  - pump (M2-3): after the take, after the apply, after the settle commit before the nudge: each command is applied once
    (one run, one `run.created`, one notice row), ends `done`, and its nudge ran at least once;
  - outbox consumer (M2-2): after the send before the settlement: the message is sent again by the next gateway (at
    least once: exactly two sends of it, one `done` row); before the send: exactly one send.
- **Sleep tests:** a database clock jump is simulated by moving `beat_at` and `next_attempt_at` back by the jump, and
  monotonic time by a `clock` fake:
  - watcher (M2-6): after a 10-minute jump, a service that beats again before the second tick is never announced; one
    that does not is announced exactly once; `back` once;
  - consumer and cards (M2-2): rows deferred before the jump are sent once after it; a card dirty before the jump is
    edited once, not once per missed window.
- **ARGUS intents kept** (each has a test): an edit that changes nothing is a success and is not repeated; a failed send
  is logged and retried; `RetryAfter` is honoured and blocks only its chat; a gone card is not edited again and is logged
  once; a long text is cut to fit and the cut terminates for every limit (UTF-16, emoji count 2); a missing token refuses
  to start; a stale or garbage button is answered "no longer valid"; strangers are ignored; the bot token never appears
  in a log line (message, traceback or httpx URL); a 409 `Conflict` is a warning; shutdown closes every connection even
  when a task failed.

## 13. Work packages (Frozen)

**W0** (the M2a lead, after merging M1's build): transcribe §11 into `src/ds_agents/payloads.py` exactly; commit. Then
**wave 1** M2-1, M2-3, M2-6 in parallel → **wave 2** M2-2. At most four agents at once. A package edits only its owned
paths and imports another package's module only if that module exists before its wave (W0's `payloads.py`, M1's
modules, and in wave 2 everything of wave 1). One commit per package when it passes review.

| WP | Owns | Depends on | Acceptance tests |
|---|---|---|---|
| M2-1 Gateway handlers | `src/ds_agents/gateway/__init__.py`, `config.py`, `callbacks.py`, `handlers.py`, `store.py` (the `PgGatewayStore`: command inserts, `/runs` and heartbeat reads), `inbox.py`; `src/ds_agents/logs.py`; `tests/gateway/__init__.py`, `tests/gateway/fakebot.py`, `tests/gateway/test_handlers.py`, `tests/gateway/test_inbox.py`, `tests/gateway/test_callbacks.py`, `tests/gateway/test_gateway_sql.py`; `tests/test_logs.py` | W0 | §9.1, §9.3-§9.6: other users dropped (logged by id only); setup mode answers only `/whoami`; group join → `leaveChat`; each §4.1 row with its dedupe key, a redelivered update inserts nothing and replies nothing; callback answered, stale callback "no longer valid"; stale-orchestrator warning; 25 MB file refused with guidance, a 1 MB file saved atomically with its sha256 and an `ingest` row, `safe_name` cases (traversal, reserved names, Armenian, length, empty); `/runs`, `/help`, `/start`, `/whoami` texts; `setMyCommands`-ready list; `GatewayConfig` errors name the variable; every store statement under `SET ROLE dsa_gateway`; `logs.py`: the token and an env secret never appear (message, traceback, httpx URL), JSON shape, idempotent setup |
| M2-3 Commands and lifecycle | `src/ds_agents/engine/commands.py`, `lifecycle.py`; `src/ds_agents/ids.py`; `src/ds_agents/outbox.py`; `src/ds_agents/db/migrations/0010_outbox_gateway.sql`, `0011_gateway_reads.sql`, `0012_chat_project.sql` (committed with this contract; not edited); `contracts/schemas/` the §11 files; `tests/engine/test_commands.py`, `tests/engine/test_lifecycle.py`, `tests/engine/test_pump_crash.py`, `tests/engine/pump_child.py`, `tests/engine/test_m2a_sql.py`; `tests/test_ids.py`; `tests/test_payloads.py` | W0 | pump: dedupe (one row per key), idempotent re-apply of every handler, only registered kinds taken, `taken` recovery, singleton lock, `invalid_payload` and `internal_error` paths, notices with their texts and dedupe keys, nudges after the commit and their failures logged; lifecycle: every `ALLOWED` row and a refused one, the §5.3/§5.4 tables, `drain` with and without live attempts, `now` → `cancel_step` per live attempt with `FakeSubstrate` (the in-flight call finishes, is recorded, and the next call raises `StepCancelled`), `settle_drain`, `continue` → `reconcile`; run refs (§4.3 table); ids (alphabet, length, order by ms, determinism); kill -9 (§12); the migrations' pinned sha256 and every check of the evidence script as `pg` tests; payload validators and schemas regenerate byte-equal |
| M2-6 Health and doctor | `src/ds_agents/health/__init__.py`, `heartbeats.py`, `status.py`, `watcher.py`, `probes.py`, `doctor.py`; `src/ds_agents/cli_doctor.py`; `src/ds_agents/cli.py` (only: remove the doctor command and its helpers; handover under M2a-D21); `tests/test_cli_doctor.py` (handover: deleted, its cases moved); `tests/health/**` | W0 | stale heartbeat → `down`, freshest instance wins, `absent`; `/status` text for up, down, absent, probes and db error; watcher: two-tick debounce, one message per transition, restart keeps `announced_down`, sleep (§12); probes with `MockTransport` (ok, timeout, 401, no secret in detail); doctor: every row of §10.6 with injected runners, exit codes 0/1/2, `--only` order, `--json` shape, no secret in any output; M0's doctor cases kept |
| M2-2 Cards, outbox consumer, assembly | `src/ds_agents/gateway/cards.py`, `outbox_consumer.py`, `app.py`; `src/ds_agents/cli_serve.py`; `contracts/golden/progress_card.v1.json`; `tests/gateway/test_cards.py`, `tests/gateway/test_outbox_consumer.py`, `tests/gateway/test_card_follower.py`, `tests/gateway/test_outbox_crash.py`, `tests/gateway/consumer_child.py`, `tests/gateway/test_app.py` | M2-1, M2-3, M2-6 | fold and render per §8.3 and the golden; render-sha skip; edits coalesced to one per 3 s; `RetryAfter` defers and never blocks another chat; `dead`/`retry`/`defer` per §6.3; owner-only refusal; `tg.edit` by target and by `track`; gone cards; recovery at start; kill -9 and sleep (§12); `dsa serve gateway` exit codes 2, 3 and 70 and its clean stop; setup mode starts no consumer; the assembly runs against the fake Bot API and a `pg` database end to end (a `start_run` row from a text message, a card from a `run.created` event, a notice from an outbox row) |

## 14. Live acceptance

Sessions never poll the real bot (one `getUpdates` consumer per token; the lead's is running) and never touch the
owner's compose project, `dsa-reconciler-run`, `dsagents-postgres-1` or `dsa_bakeoff_runner`. 🖐 = the owner's hands.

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

- **M2b:** `dsa serve orchestrator` (the pump with the real substrate, heartbeats with probes, and the worker loop that
  finds `created` and resumed runs without a nudge, M2a-D13); `cancel_step`, `reconcile` and `settle_drain` calls in the
  reconciler driver (M2-4); the T0 path enqueuing `result_t0_card` (M2-5); compose services `gateway` and
  `orchestrator`, service logins, the gateway's write mount on `workspace\inbox`, `dsa secrets split` (M2-7); problem
  cards enqueued by the driver on `run.failed` and `run.paused_quota`.
- **Later:** the `ingest` handler (attaching inbox files to projects); gate and question cards and their callbacks
  (M3-6); the menu button and console links (M7, once `DS_WEBAPP_PUBLIC_URL` exists); `/budget`, `/engines`, `/kb`,
  `/research`, `/data`, `/project`, `/task`, `/plan`, `/team`, `/recipes`, `/hooks` (their milestones); documents and
  media groups in result cards (the publisher, M4-5); L3/L4 outbox consumption (M4).
- **Docs sync** at Close (the docs keeper): TRD "Telegram gateway" and "Observability" (Health) to this contract; the
  pinned-versions row (`python-telegram-bot` without `[ext]`) and the `M2 → 0010-0019` text are outside M2's sections,
  so they go to the lead.
