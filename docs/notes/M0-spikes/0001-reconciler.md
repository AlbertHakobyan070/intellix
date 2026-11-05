# Spike 0001: the in-house reconciler prototype and its confirming run
- **Question:** Does the in-house reconciler of ADR-0001 (the parts of `proto_langgraph` that passed c3-c6, plus ADR-0001
  items 1-10, without LangGraph) pass criteria 1-9 and 11 on the PC at `time_scale` 1.0 with both image digests recorded? If
  it does and the owner signs off (ADR-0001, "Confirming re-run"), ADR-0001 becomes Accepted in full.
- **Method:** ADR-0001 Follow-up 1 built `prototypes/bakeoff/proto_reconciler/` (`kernel.py`, `store.py`, `criteria.py`,
  `adapter.py`, `worker.py`) with hermetic self-tests, and the harness support for it. Follow-up 2 is the live run,
  `python -m harness.run --proto reconciler --time-scale 1.0` in the `bakeoff-runner` container (about 1.6 h plus the real
  24 h c7 leg). `harness.results.decide_reconciler` accepts the result only if 1-9 and 11 pass; c10 (DBOS system-database
  coexistence) is n/a. The steps are under "Starting the live run".
- **Built:** by the `proto-reconciler` session on 2026-11-03, on branch `claude/proto-reconciler-97d920` on top of
  `39dc3e2`: `cab4288` (harness and compose support, review #26), `999611a` (`proto_reconciler`), `009702c` (docstrings
  only). The lead merged it into `milestone/M0` as `11df276` (`docs/notes/DECISIONS.md` L-13).
- **Status:** built, merged, and pre-flighted twice (an embedded PostgreSQL 16.2, then the container). The confirming run is
  running ("Live run"). `prototypes/bakeoff/results/reconciler.json` does not exist yet, so this note claims no result for it.
- **Acceptance:** OPEN: no `reconciler.json` yet. The restarted run is due about 2026-11-04T14:15Z.
- **Decision:** open. ADR-0001's Status row reads "Owner-accepted 2026-11-02; Accepted in full when the confirming re-run
  below passes". Its "Confirming re-run" paragraph is stricter: it becomes Accepted "only when that file passes **and** the owner
  signs off". `docs/blueprints/SCHEDULE.md` plans that sign-off for owner slot 2 on Wed 11-04 and requires it before M2 signs
  off. So ADR-0001 stays Owner-accepted until the file passes and the owner signs off. The session's decisions 1-27 are below
  and are indexed in `docs/notes/DECISIONS.md`.

## Live run (2026-11-03)
Times are UTC. The sources are the lead's record, `docs/notes/DECISIONS.md` L-14 to L-16, and the logs under `var/`, which
are not committed.

| When | Event |
|---|---|
| about 04:20 | The lead creates the CREATEDB-only role `dsa_bakeoff_runner` in `dsagents-postgres-1` (L-14). |
| about 04:30 | The container pre-flight passes: `pytest -m live` over `proto_reconciler`, which runs c1-c6, c8, c9 and c11 at scale 0.05 and c7 at 0.0005 (c7 must fail only on the shortened timer). |
| 04:30:55 | The first live run starts, at `time_scale` 1.0. |
| 06:05 | c1-c6 have passed (c6's log was last written at 06:05:35, the same second the run truncated c7's log, which the pre-flight had created at 04:29:10). |
| 12:23:29 | The run is killed (exit 255) when Docker Desktop restarts, about 6 h into c7's 24 h leg. The restart belongs to the commit-limit incident in `docs/notes/M0.md` (L-15). |
| 12:31:37 | The lead restarts the run from the start, as container `dsa-reconciler-run` (L-16). The harness cannot resume, and `decide_reconciler` reads one complete result. |
| about 2026-11-04 14:15 | Expected end of the restarted run. |

- The first run's logs are in `var/bakeoff-results-killed-2026-11-03T1223Z/logs/reconciler/`. `c1.log` to `c6.log` each
  hold a result block with `"status": "pass"`. `c7.log` is empty: c7 never finished. The directory also holds `c8.log`, `c9.log` and
  `c11.log` written at 04:28-04:29, before the run started, so they are not from it (most likely the pre-flight's, at
  scale 0.05).
- **Result: pending.** When the run ends, `reconciler.json` and `logs/reconciler/` are in `var/bakeoff-results`; step 4
  below says what to do with them. If `decide_reconciler` says "rejected", ADR-0001 re-opens (its Follow-up 2): `adr-panel`,
  plan B, and the authoritative DBOS result, `prototypes/bakeoff/results/dbos.json` (`94b18f3`).

## Build state
- **Tests** (dated measurements, 2026-11-03; not re-run for this note): on `009702c` (the session), `uv run pytest -q` gave
  472 passed, 7 skipped and 9 deselected (`-m live`), and `uv run ruff check src tests prototypes scripts` was clean. On the
  merged tree the lead recorded 472 passed and ruff clean (L-13). The new skip is the LOC-vs-result check, which waits for
  `results/reconciler.json`.
- **CI** (read with `gh` on 2026-11-03): both runs on `11df276` failed; both runs on `94b18f3` passed.
- **Open: a flaky hermetic test.**
  `prototypes/bakeoff/proto_reconciler/tests/test_reconciler_criteria_hermetic.py::test_each_seeded_fault_fails_its_criterion[6-no_fence-...]`
  seeds the `no_fence` fault and expects `run.fenced by it [] (want one)` in the lease-kill fence leg's evidence. The
  pattern misses when the cut worker is fenced at `load` (the driver's own epoch check when it re-reads its rows,
  `kernel.Driver.run`) instead of at a write; that is the session's diagnosis. It is what failed CI on `11df276` (the
  assertion at line 105). The `proto-reconciler` session is fixing it on its branch. A fix outside `tests/` merges only
  after the live run ends, because the run mounts this checkout's `prototypes/` read-only and spawns workers that import it.

## Starting the live run (lead / owner)
The run mounts `./prototypes`, `./src` and the rest from the checkout `docker compose` is started in. Start it from the
checkout at the merged commit (`A:\DS_Agents\app`, `milestone/M0`), never from a git worktree: `compose.yaml` names the
project `dsagents` and a worktree has no `.env`, so compose could try to recreate `dsagents-postgres-1` with different
settings.

1. One-time role (review M0 #26; creating a role in `dsagents-postgres-1` is an owner or lead action). The password never
   goes on a command line or into a file:

   ```bash
   PW=$(python -c "import secrets; print(secrets.token_urlsafe(24))")
   printf "CREATE ROLE dsa_bakeoff_runner LOGIN CREATEDB NOSUPERUSER NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '%s';\n" "$PW" | docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U dsa_admin -d dsa
   export DSA_BAKEOFF_DB_URL="postgresql://dsa_bakeoff_runner:$PW@postgres:5432/postgres"
   ```

   The lead did this on 2026-11-03 (L-14): its password is generated at each start, held only in the run's process env, sent
   to psql on stdin and rotated on restart.

2. Same shell, from the repo root at the merged commit. These are the images the runner records: `compose.bakeoff.yaml` pins
   the runner image and `compose.yaml` pins `pgvector/pgvector:0.8.7-pg17`. `decide_reconciler` refuses a result without
   both digests.

   ```bash
   export BAKEOFF_RUNNER_IMAGE_DIGEST=python@sha256:aa943ce411423c7582288f18707ff66eddcbaeb510502d747a72aeb34f30d159 BAKEOFF_PG_IMAGE_DIGEST=pgvector/pgvector@sha256:7d0a41464797aeb9862dfdc0bbf1526b82cfd324cdd8036df19e3545f4a9ccb8
   ```

3. Pre-flight, about 10 minutes, recommended first (passed on 2026-11-03, see "Live run"). It runs criteria 1-6, 8, 9 and 11
   at scale 0.05, and c7 at 0.0005, which must fail only on the shortened timer:

   ```bash
   docker compose -f compose.yaml -f prototypes/bakeoff/compose.bakeoff.yaml run --rm bakeoff-runner python -m pytest -m live -q -p no:cacheprovider prototypes/bakeoff/proto_reconciler
   ```

4. The run itself (time_scale 1.0 is the default; about 1.6 h plus the real 24 h c7 leg):

   ```bash
   docker compose -f compose.yaml -f prototypes/bakeoff/compose.bakeoff.yaml run --rm bakeoff-runner python -m harness.run --proto reconciler --time-scale 1.0
   ```

   Results land in `./var/bakeoff-results` (`reconciler.json`, `logs/reconciler/c*.log`). Copy them to
   `prototypes/bakeoff/results/`. `results.decide_reconciler(BakeoffResult.model_validate_json(...))` then says accepted or
   rejected (1-9 and 11 must pass; c10 is n/a).

The runner refuses `dsa_admin` (or any non-CREATEDB-only role) for `--proto reconciler` before it resets anything. It resets
only `dsa_bakeoff_reconciler`, so it does not touch `dsa_bakeoff` or `dsa_bakeoff_dbos_sys`.

## Pre-flight on a real PostgreSQL 16.2 (no Docker)
The criteria ran against an embedded PostgreSQL 16.2 (`pgserver` from PyPI, in an ephemeral `uv run --with pgserver` overlay;
nothing was added to the lock or the venv). The script was scratch and is not committed. It used the real `harness.db` role
gate and `reset`, a CREATEDB-only role, real `PgStore`, `PgLease`, `LISTEN`/`NOTIFY` and `PgRecorder`, and in-thread
`kernel.Worker`s. A "death" (kill point, exit 70, terminate) ended all of that worker's server sessions and froze its thread.
Windows has no SIGKILL kill points, so the subprocess path itself (`worker.py`, `os._exit`, SIGKILL) was exercised only by the
container pre-flight, which has since passed (see "Live run").

Final pass, on the committed code (`999611a`; `009702c` changes docstrings only), 03:47-04:00Z:

| Criterion | Scale | Result |
|---|---|---|
| c1, c2, c3, c5, c6 (shared + both lease-kill legs), c8, c9, c11 | 0.05 | pass |
| c4 (shared) | 0.2 | pass |
| c7 | 0.0005 | fail, as the live test requires: only the shortened timer fails it (`timer: shortened 86400→30`, `approve_effects: 1`) |

c7 at 0.0005 in detail:
- the approve leg applies its effect once;
- the short leg resolves after 30.3 s on a 30 s timer, with no live worker for 11.1 s of it (database clock), so the timer is
  durable: a timer restarted at takeover would have resolved after more than 41 s;
- the scaled real leg resolves after 42.9 s on a 43 s timer.

Earlier passes, before the fixes:
- c4 at 0.05 failed with "s5 had already finished when the replan was issued". One recorder snapshot took 0.3-4.9 s on this
  Windows setup, and s5 lasts 2.5 s at 0.05. The DBOS live test runs c4 at 0.05 in the container, where snapshots take
  milliseconds. If c4 fails there anyway, look at snapshot latency first. (In the container the reconciler's c4 passed: in the
  pre-flight at 0.05, and in the first run at 1.0.)
- The c6 `fence` leg failed until its in-flight call was lengthened from 3 s to 20 s (decision 21).

## Adversarial review (02:30-03:50Z)
Four read-only Opus reviewers covered fencing and durability, SQL and psycopg on PG17, criteria fidelity, and the fidelity of
the hermetic mirror. Each dimension then had one refuter.

| Finding | Verdict | Action |
|---|---|---|
| `finish` wrote the terminal status from a stale view: a replan in the window was lost, a cancel crashed the worker (found by two reviewers) | confirmed, major, reproduced | fixed: `finish(d, status, revision)` with `AND revision = %s` and `Superseded`; the driver re-reads on `Superseded`/`Cancelled`; 2 race tests + 1 SQL-shape test |
| gate wait computed once from the DB clock, then a monotonic timer | confirmed, minor | fixed: decision 24, test |
| applied effect recorded `unknown` when a cancel or replan lands during the write | confirmed, minor | fixed: decision 22, tests |
| server-side keepalives missing on the lease connection | confirmed, minor (not reachable in the bake-off) | not done: decision 27, M2 |
| `decide` accepts a decision after the deadline that never counts; no gate-row lock (found by two reviewers) | confirmed, minor | fixed: decision 23, tests |
| `decide_reconciler` accepts unrecorded image digests | confirmed, minor | fixed: decision 25, test |
| c7 waits 24 h after its only worker died | confirmed, minor | fixed: decision 26 |
| c7 evidence printed the configured 10 s as dead time | refuted (it is labelled a setting) | changed anyway to the measured value, which is cheap and traces to rows |
| seeded-fault "causes" are labels every evidence carries (review M0 #17) | confirmed, minor (the c6 case; c3 and c4 were overstated) | fixed: patterns now match only a non-empty fault list or a failed fence leg, and no "timed out" anywhere |
| the fake muted a zombie's LISTEN after a lease cut (real PG keeps it) | confirmed, minor (latent) | fixed in `MemStore.notify` |
| the same gate-timer and late-decision issues, found again from the hermetic side | confirmed, minor | covered by decisions 23 and 24; the `poke`/`_notified` docstrings no longer claim that a clock change is notified |

The reviewers also recorded what they checked and found clean:
- every write is fenced, and lock order is always the runs row first;
- claim vs fence under READ COMMITTED;
- slots never leak or double-release;
- the journal never re-issues or re-charges an `ok` row;
- re-drive covers every state;
- the NOTIFY wake-up has no lost-wakeup window;
- the die paths release the server locks;
- parameter typing and function signatures on PG17 with psycopg 3.3.6;
- the CREATEDB-only role's permissions;
- the compose entrypoint and hashes;
- the 24 h leg's connections;
- no URL or password reaches logs.

## Decisions taken without the owner, and why (2026-11-03, UTC)
The `proto-reconciler` session took these without the owner. They are indexed, with the owner's review state, in
`docs/notes/DECISIONS.md`.

1. **01:34Z - The reconciler gets its own database, `dsa_bakeoff_reconciler`.** `db.reset` creates no DBOS system database
   for it.
   - *Alternatives:* reuse `dsa_bakeoff`, which would also recreate an unused `dsa_bakeoff_dbos_sys`.
   - *Why:* `db.reset` drops and recreates its databases `WITH (FORCE)`. The `m0rr-dbos` bake-off was still running on
     `dsa_bakeoff` (expected to end about 05:00Z; it ended 2026-11-03T04:16Z), so a shared database would have destroyed its
     evidence. ADR-0001 also says the reconciler needs no system database.
   - *Lead's note:* the first reason did not apply. `m0rr-dbos` was a throwaway compose project with its own Postgres
     container, `m0rr-dbos-postgres-1` (`docs/notes/M0.md` at `94b18f3`, "Jobs still running at close"), and the reconciler's
     run uses `dsagents-postgres-1` (L-14), so the two never shared a server. The decision does not depend on it: ADR-0001
     has no second system database.
   - *Reverse:* delete the `"reconciler"` entry in `harness/run.py` `DATABASES`.
2. **01:34Z - Review #26 is a hard gate for the reconciler.** `harness.run --proto reconciler` refuses any role that is not
   CREATEDB-only: a superuser, CREATEROLE, REPLICATION, BYPASSRLS, any role membership, or no CREATEDB. It refuses before it
   resets anything, and the message names only the role, never the URL. dbos and langgraph re-runs still accept `dsa_admin`.
   - *Alternatives:* document the rule only, or enforce it for every proto.
   - *Why:* #26 asks for a CREATEDB-only role. Enforcing it for dbos would have changed the in-flight DBOS run's instructions
     mid-bake-off. Role membership is refused so the role cannot inherit `pg_*` powers.
   - *Evidence:* the pre-flight above ran entirely as that role. As that role, `DROP DATABASE ... WITH (FORCE)` of its own
     database, `CREATE SCHEMA`, `LISTEN`/`NOTIFY`, advisory locks and `pg_terminate_backend` of its own lease sessions all
     work.
   - *Reverse:* remove `"reconciler"` from `run.CREATEDB_ONLY`.
   - *Not decided by me:* creating the role in `dsagents-postgres-1` is the owner's or the lead's action (the lead did it:
     L-14).
3. **01:34Z / 01:41Z - The claimant ends the superseded epoch's drive span.** It does this when it bumps `driver_epoch`
   (`rec.close_drives(previous_ident, run_id=...)`). The recorder never extends an already-ended span, and `close_drives`
   also matches `worker@...` identities.
   - *Alternative:* close spans only when the runner sees the process exit, as for dbos and langgraph.
   - *Why the alternative fails:* in the lease-kill scenario the zombie's span would then stay open for up to the in-flight
     call plus the probe (about 25 s) while the successor drives. c6 would report overlapping drive intervals even though the
     fence stopped every write.
   - *What this costs:* the overlap check now relies on the substrate's own claim. Two independent checks carry the guarantee
     instead: no zombie writes after the cut, and the `fenced` / `reissued` events.
   - *Evidence:* the `no_fence` seeded fault still fails c6.
   - *Reverse:* drop the `close_drives` call in `kernel.Worker._claim`.
4. **01:41Z - A `Store` protocol with `PgStore` and a hermetic `MemStore` mirror (`tests/rc_fakes.py`).** It comes with
   in-thread workers and a database clock the tests can jump.
   - *Alternative:* hermetic tests of pure functions only.
   - *Why:* CLAUDE.md says test first and hermetic by default, and no Postgres was reachable without Docker. c7's real 24 h
     leg can only be tested hermetically with a jumpable clock.
   - *Risk:* the mirror can drift from `PgStore`. The fake-connection transaction-shape tests and the real-PG pre-flight above
     cover it.
   - *Reverse:* delete `rc_fakes.py` and the tests that use it.
5. **01:41Z - `kernel.py` and `store.py` were written against ADR-0001 items 1-10.** They are not an edited copy of
   `proto_langgraph/kernel.py`.
   - *Kept from it:* the `Fenced` / epoch-fence pattern, `affected()`, the keepalive connection and the adapter layout.
   - *Alternative:* follow the ADR's wording literally, "`proto_langgraph` minus `kernel.build` and `AsyncPostgresSaver`".
   - *Why:* about 40 of its 260 lines survive that removal. The three-phase `issued`/`ok` journal, gate rows, outbox, slots,
     lease connection and recovery that items 1-10 require do not exist there.
   - *Reverse:* none needed. ADR Follow-up 6 (delete `proto_langgraph` after acceptance) is unaffected.
6. **01:41Z - Journal key = call key + digest of (step inputs, call spec).**
   - *Alternative:* the call key alone (`proto_langgraph`'s `charge_once_key`).
   - *Why:* a replan that changes a call or its upstream inputs must issue a new call. Equal inputs must reuse the old call,
     which c8 replay and c9 fork rely on.
   - *Reverse:* `kernel.call_digest`.
7. **01:44Z - Outbox: an `in_flight` row found by a later driver becomes `unknown`.** It emits `outbox.unknown`, the step
   fails, and the row is never retried.
   - *Alternatives:* retry (at least once), or ask the owner.
   - *Why:* CONSENSUS requires external writes at most once. The bake-off has no target to reconcile against, so a named
     degradation is the only safe end.
   - *TRD difference:* the TRD's lease-expiry and target reconciliation are M2 work.
   - *Reverse:* `store.outbox_claim`.
8. **01:42Z - A rejected gate blocks its branch, and the run ends `cancelled` (not `failed`).** A run is "waiting" while a gate
   of the current revision is waiting.
   - *Why:* rejection is the owner's choice, not a fault. c7's timeout legs expect `cancelled` with the default reject.
   - *Reverse:* `kernel.schedule`.
9. **01:44Z - A gate decision counts only if recorded at or before `deadline_at` (database clock).**
   - *Alternative:* the last decision wins.
   - *Why:* otherwise a decision racing the timeout could flip an outcome that had already defaulted, so the timer would not be
     durable.
   - *Reverse:* the `x.at <= g.deadline_at` filter in `store._gate`.
10. **01:44Z - Explicit errors on the runner side.**
    - `decide_gate` on a resolved gate raises instead of being a silent no-op.
    - `replan` re-opens a finished run (needed by c4 and c8) and refuses a cancelled one.
    - `create_run` cancels any other still-running run, with a `run.cancelled` event. This is bake-off hygiene, the same
      purpose as the DBOS runner's `cancel_pending`: a failed criterion's leftovers are not driven during the next one.
    - *Reverse:* `store.decide`, `store.replan`, `store.create_run`.
11. **01:41Z - Lease loss.**
    - A failed probe cancels the drive tasks and retries the probe twice, 1 s apart. If the session recovers, the worker
      re-claims under a new epoch; otherwise it exits 70. A failed listener also exits 70.
    - *Alternative:* the TRD's "cancel in-flight tasks, then `os._exit`" with no retry.
    - *Why:* a sub-2 s blip should not kill a worker, and a re-claim under a new epoch is always safe. Exit code 70 separates
      lease loss from a crash (1) and a kill (-9).
    - *Reverse:* `kernel.Worker.run`.
12. **01:45Z - `RECONCILER_PROBE_S` (default 5) sets the probe interval.** Only c6's fence leg sets it, to 3600.
    - *Why:* the fence leg must reach its next write before the probe notices the lost lease.
    - *Reverse:* `worker.py`.
13. **01:47Z - c6 = the shared c6 unchanged, plus two lease-kill legs.** It is wired through an `extra_criteria()` override of
    id 6.
    - The `fence` leg's next write must be `Fenced`. The `probe` leg's 5 s probe must notice the loss and exit 70.
    - *Alternatives:* a twelfth criterion, or one leg only.
    - *Why:* with a 5 s probe the zombie usually exits before it writes, so a single leg would leave the fence untested. The
      override keeps the 11 criterion ids of the result schema.
    - *Reverse:* return `SHARED[6]` from `extra_criteria`.
14. **01:47Z - Neutral forms of c7, c8, c9 and c11.**
    - c8 compares the order of the recorder's `finished` events, the artifact trees and the offline replay.
    - c7 polls at 1 s during long waits and keeps DBOS's timer measurement and pass rule ("shortened 86400→30" fails).
    - The criteria read only harness rows and the adapter, which a test enforces.
    - *Why:* ADR-0001 asks for a substrate-neutral port.
    - *Reverse:* `criteria.py`.
15. **02:01Z - Cancel and replan never interrupt a provider call in flight.** The attempt stops at its next boundary, and
    `call_commit` is exempt from the cancel check.
    - *Alternative:* cancel the asyncio tasks at once (the first version did).
    - *Why:* cancelling mid-call leaves a call the provider already billed with no `ok` row and no ledger charge.
    - *Evidence:* `test_a_cancelled_run_stops_at_the_next_call_boundary` cancels during the first of three calls and still
      sees one recorded call, one charge and no writes after it.
    - *Reverse:* `kernel.Driver.run`.
16. **01:34Z - `results.decide_reconciler(result) -> "accepted" | "rejected"`.** It raises unless the proto is `reconciler` and
    the time scale is 1.0; c10 is ignored.
    - *Why:* this is the ADR rule, with no "undecided" state for a single proto.
17. **01:34Z - uv is installed by hash and the lock with `--require-hashes`, for all three protos.**
    - uv is pinned to three wheel hashes (x86_64 manylinux, and two aarch64).
    - *Why:* #26 asks for hash-pinned installs.
    - *Evidence:* the hashes match PyPI's JSON. Every exported requirement carried a hash when checked (45, 52 and 66 for the
      reconciler, dbos and langgraph). A dry run accepts them, and a copy with one hash stripped is refused.
    - *Reverse:* the compose entrypoint.
18. **01:34Z - `proto_reconciler/criteria.py` is excluded from LOC, as `proto_dbos/criteria.py` is (contract §8).**
    - LOC is 5 files and 957 lines (counted with the runner's method at `009702c` for this note; 955 at `999611a`, before the
      docstring commit), against DBOS 588 and LangGraph 356.
    - *Reverse:* `run.LOC_SKIP`.
19. **01:34Z - `versions` records psycopg for the reconciler (`run.DIST`).** It has no substrate library.
20. **02:44Z - Pre-flight on an embedded PostgreSQL** ("Pre-flight on a real PostgreSQL 16.2").
    - *Alternative:* trust the fake-connection tests until the container pre-flight.
    - *Why:* the SQL had never run on a server, and a 26 h run is expensive to restart.
    - *Reverse:* nothing to reverse; it was scratch only.
21. **~03:00Z - Both lease-kill legs cut the lease during one 20 s call (`REAL_S["cut_call"]`).** The fence leg used 3 s
    before.
    - *Why:* on real Postgres the criterion's detection (two recorder snapshots) took longer than 3 s, so `k1:1` had already
      committed when the lease was cut. The leg then re-issued `k1:2` and failed its strict "re-issued == [k1:1]" check,
      although the substrate behaved correctly.
    - *Cost:* about 17 s more per live run.
    - *Reverse:* `criteria._lease_plan`.

22. **~03:33Z (review) - `outbox_done` is exempt from the cancel check, like `call_commit`.** After a cancel or a replan the
    outbox row still becomes `done`; the step row moves only while the attempt is current.
    - *Alternative:* keep the row `in_flight`, which turned a write known to be applied into `unknown` and failed the run.
    - *Evidence:* the regression test, and the real-PG SQL check.
    - *Reverse:* `store.outbox_done`.
23. **~03:38Z (review) - `decide` takes the gate row `FOR UPDATE` and refuses a gate that is resolved or past its deadline.**
    The decision's `at` is the very clock reading the deadline was checked against. `gate_resolve` takes the same lock and
    uses a timely owner decision even if it committed after the driver's read.
    - *Alternative:* the first version silently accepted a late decision that could never count. That broke "nothing degrades
      silently".
    - *Evidence:* two independent reviewers, three regression tests, and the real-PG SQL check.
    - *Reverse:* `store.decide`, `store.gate_resolve`.
24. **~03:30Z (review) - A gate wait re-reads the database clock at least every 5 s (`kernel.GATE_RECHECK_S`).**
    - *Why:* a database-clock step (for example a VM resync) during the 24 h leg would otherwise only be seen when the
      monotonic wait ended, possibly more than c7's +10 s bound late.
    - *Cost:* one query per 5 s per waiting gate.
    - *Reverse:* the constant.
25. **~03:30Z (review) - `decide_reconciler` raises when either image digest is `unrecorded`.**
    - *Why:* ADR-0001 requires "with image digests". The compose header now says to export both.
    - *Reverse:* `results.decide_reconciler`.
26. **~03:30Z (review) - c7's timeout legs fail fast when their only live worker exits.**
    - *Alternative:* restart a worker (the container-restart model).
    - *Why:* without this, a worker death in hour 1 surfaced only as a timeout at hour 24. Restarting would hide the death the
      leg exists to prove does not matter.
    - *Also:* the evidence now prints the measured time with no live worker (database clock) instead of the configured sleep.
    - *Reverse:* `criteria._gate_leg`.
27. **~03:30Z (review) - Not done: server-side TCP keepalives on the lease connection.** This would be
    `-c tcp_keepalives_idle=5 ...`.
    - *Why not:* the bake-off kills workers on the server's host, so the kernel closes the socket. The gap matters for a worker
      on another machine (Stage 2 over Tailscale), which is an M2 contract item.

**Bug fixed in passing (02:53Z):** `kernel.affected()` assumed that plan order is topological. `Plan` validates acyclicity but
not order: a reversed plan validates. A chain listed before its needs therefore lost transitive dependents on replan
(`[c←b, b←a, a]` with `a` changed gave `[b, a]`). It is now a fixpoint, as in `proto_langgraph`, with a regression test.

## Docs that must follow the code
Raised by the session for the lead, who owns them. When this note was written (2026-11-03, after `94b18f3`), this
checkout's working tree held uncommitted edits to `docs/contracts/M0.md`, `docs/adr/0001-run-substrate.md` and
`docs/TRD.md`, and `docs/notes/M0.md` was synced together with this note. Use the list below as a checklist against each doc
as committed; it is the session's list, not a statement of what is still open.

- **`docs/contracts/M0.md`:**
  - §5.6 `Adapter.name` and §7 `BakeoffResult.proto`: add `"reconciler"`; add `decide_reconciler`.
  - §5.7 usage: `--proto {dbos,langgraph,reconciler}`. Note that the reconciler needs a CREATEDB-only role URL and refuses an
    admin one.
  - §8: `LOC_SKIP` now also skips `proto_reconciler/criteria.py`.
  - §12 as-built:
    - `close_drives(worker_id, *, run_id=None)` matches `worker@...`, and `drive()` never extends an ended span;
    - `db.reset(admin_url, *, bakeoff_db=, dbos_sys_db=)`, `RECONCILER_DB`, `role_problems` and `require_createdb_only`;
    - `run.DIST`, `NOT_APPLICABLE`, `DATABASES` and `CREATEDB_ONLY`;
    - compose: uv by hash and `--require-hashes`.
- **`docs/adr/0001-run-substrate.md`:**
  - Follow-up 1: done, with the commit hashes.
  - The "Confirming re-run" paragraph (kernel lineage, decision 5).
  - The two lease-kill legs (decision 13).
  - Follow-up 2's command needs the CREATEDB-only role.
- **`docs/notes/M0.md`:** next-session item 2 is done, and item 4 no longer waits for "the owner's reboots" (the PC runs 24/7).
  The role creation was the lead's (L-14). Synced with this note.
- **`docs/TRD.md`, Run substrate (the "Reconciler" bullets)**, where the prototype differs or adds detail (inputs to the M2
  contract, ADR Follow-up 5):
  - probe failure retries twice, then re-claims or exits 70 (the run-lease bullet);
  - `call_commit` is exempt from the cancel check (the cancellation bullet);
  - one NOTIFY channel `reconciler` with a 0.2 s safety poll, against `NOTIFY gates` (the gates bullet) and the 5 s poll
    (Events, "NOTIFY channels");
  - the journal digest of inputs and spec;
  - the gate decision deadline rule, and a rejected gate cancelling the run;
  - the drive span ending at supersession;
  - the outbox `unknown` without lease expiry (Journal, replay, fork: "Outbox at-most-once").
- **`.env.example`:** no Claude session can read it (a permission rule denies `.env*`). If it describes `DSA_BAKEOFF_DB_URL`
  as an admin URL, add the reconciler's CREATEDB-only role. Unchecked.

## Checked while writing this note (2026-11-03)
Read at `94b18f3`, plus the working tree on top of it:
- The code each decision cites: `harness/run.py` (`DATABASES`, `CREATEDB_ONLY`, `DIST`, `NOT_APPLICABLE`, `LOC_SKIP`),
  `harness/db.py` (`RECONCILER_DB`, `role_problems`, `require_createdb_only`), `harness/results.py` (`decide_reconciler`),
  `proto_reconciler/kernel.py` (`Worker._claim`, `Worker._recover`, `Driver.run`, `GATE_RECHECK_S`, `call_digest`),
  `store.py` (`call_commit`, `outbox_done`, `decide`, `gate_resolve`, `_gate`), `criteria.py` (`REAL_S`, `_lease_plan`,
  `_lease_kill`, `_gate_leg`, `EXTRA`) and `worker.py` (`RECONCILER_PROBE_S`). Each does what the decision says.
- Versions and pins: the runner image digest and uv 0.11.21 with three hashes (`compose.bakeoff.yaml`); the `pgvector` image
  `0.8.7-pg17` and its digest (`compose.yaml`); psycopg 3.3.6 (`uv.lock`).
- The first run's logs: `c1.log` to `c6.log` each hold a result block with `"status": "pass"`; file times as in "Live run". `results/reconciler.json`
  does not exist.
- LOC by the runner's method (a copy of the tree without `criteria.py`, counted by `scripts/loc.py`): 5 files, 957 lines at
  `009702c`; 955 at `999611a`.
- CI with `gh`: both runs on `11df276` failed on the flaky test above; both runs on `94b18f3` passed.
- Not re-checked here: the test counts, the figures of the embedded-PostgreSQL pre-flight and of the review, the container
  pre-flight, the time scale of the first run, and the PyPI hashes. They are the sessions' and the lead's records.
