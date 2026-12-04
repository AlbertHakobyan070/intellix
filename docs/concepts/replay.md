# Replay and determinism

Every run can be re-executed from its own record, offline, and compared byte for byte. If the replay sends a model
request that differs from the recorded one, or produces an artifact with a different hash, the audit says where.

## What is recorded

- **The plan revision**: a digest over canonical JSON (RFC 8785) of everything the compiler used
  ([from request to plan](plans.md)).
- **The journal**: one row per durable call (model, tool, knowledge route). Request and response bodies are stored as
  canonical JSON in the content-addressed store, with secrets redacted *before* hashing so the hashes stay stable
  ([TRD § Journal, replay, fork](../TRD.md#journal-replay-fork)).
- **Artifacts**: every step output is identified by its sha256. A readable alias
  (`art://<project>/<run>/<step>/<name>`) points to the content address; database rows never hold host paths.
- **Events**: an append-only log with a gapless sequence per run. The chat card, the console and the 3D studio view are
  projections of it.

## The audit

```bash
dsa replay <run> --audit
```

`src/ds_agents/cli_replay.py` re-drives every recorded attempt of the run. Its model provider fails on any call, so
every response must come from the journal, matched by run, revision, step, attempt, call sequence and the request's
hash. It writes nothing. It exits 0 only when every comparison is equal and something was compared; 1 on any
divergence, any attempted provider call, or nothing compared; 2 when the run or the store cannot be read. The last line
of its output holds the counts.

`--cells` goes further: it re-executes the run's recorded sandbox cells on a fresh kernel and compares them with the
journal.

On the reference deployment the audit runs inside the orchestrator container:
`docker exec dsagents-orchestrator-1 dsa replay <run> --audit`.

## Results from the C1 demos

Recorded in `docs/notes/DECISIONS.md` (L-168), all with zero provider calls during the audit:

| Chain | Run | Requests equal | Artifacts equal |
|---|---|---|---|
| (b) A/B readout | `run_01M8Z9T62RC94ZR9TVKJX18QJT` | 31 of 31 | 12 of 12 |
| (c) held-out classifier | `run_01M8ZQ5KH4PF4FW92JWNCTRXAG` | 106 of 106 | 42 of 42 |
| (d) vault-grounded test | `run_01M90C1VHC8GFS7BHBTJ8PR7P4` | 94 of 94 | 15 of 15 |
| (e) vault + ARGUS literature | `run_01M90NWNK0X2FVERKSMMGCZ5RV` | 30 of 30 | 10 of 10 |

## Crash safety rests on the same record

The journal is also what makes a run survive a crash, a reboot or a sleep:

- **A completed call is never re-issued or re-charged.** Each call has a key,
  `sha256(run_id:step_key:attempt:call_seq)` ([ADR-0011](../adr/0011-call-key-includes-run-id.md)). After a restart,
  completed calls are served from the journal. The cost ledger reserves before each call and commits after.
- **External writes happen at most once.** L3 and L4 effects go through an outbox: a row moves to `in_flight` under a
  lease before the effect runs, and a crash in that window leaves it `unknown`, which is reconciled against the target
  or put to you, never retried blindly.
- **Two workers never drive one run.** The run substrate holds a lease per run.
- **Steps start as soon as their inputs exist.** The scheduler is a pure function `schedule(plan, state) → actions`, so
  a slow branch never holds back an independent one, and a gate blocks only its own branch.

## Why an in-house substrate

The run substrate was chosen by measurement. A bake-off ran the same seven-step plan on DBOS Transact and on a
LangGraph kernel against scripted tests: a dependent starts within 5 s while a slow sibling runs; a gate on one branch
does not freeze another; `kill -9` after call 3 of 5 re-issues only calls 4 and 5; an offline replay reproduces the
artifact digests; two workers never drive one run. LangGraph failed the first two (its supersteps are barriers), and
DBOS failed the single-driver test. Neither met the selection rule, so the in-house reconciler on Postgres was built and
then passed the same scenarios ([ADR-0001](../adr/0001-run-substrate.md); results in `prototypes/bakeoff/results/`).
DBOS stays documented as plan B.

The property and crash tests that guard this live in `tests/engine/` (for example `test_schedule_props.py`,
`test_substrate_crash.py`, `test_pump_crash.py`, `test_replay.py`).

Next: [data policy](data-policy.md).
