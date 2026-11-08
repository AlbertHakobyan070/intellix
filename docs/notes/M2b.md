# M2b build log

The run substrate, the T0 path, the orchestrator process and compose (`docs/contracts/M2b.md`, M2b-D1 to D23), built on
`milestone/M0` at d6ee781 under the lead's rulings of DECISIONS L-57. Work packages in §12's order: W0, M2-4, M2-5, M2-8,
M2-7. One session, at most one subagent at a time, no multi-agent workflow, no Docker before §13.

## Log

| WP | Commit | State | Tests |
|---|---|---|---|
| W0 | d58264d | done | full suite green; schemas regenerated with `DSA_WRITE_SCHEMAS=1`; kinds file equals `core.event_kinds` |
| M2-4 | 23d4bbf | done | full suite 4762 passed, 18 skipped, 6 xfailed; `test_substrate_runs.py` 57, `test_substrate_crash.py` 5 + 1 strict xfail (B-13), `test_substrate_contract.py` 90 + 4 xfailed (M3-7's gates); cases 9 and 11 pass on both implementations |
| M2-4 review | 16db57b | done | the lead's four findings fixed, each with a regression test that fails before the fix (checked); M2b-D25 and D26 in the contract; B-14 hardened; the substrate set (crash, runs, contract, reconciler) 164 passed + 4 xfailed; full suite 4821 passed, 18 skipped, 5 xfailed |
| M2-5 | 21dcff4 | done | `tests/agents/test_intake.py` 55 passed (its crash-in-`finish` test adjusted in 16db57b, B-16) |
| M2-8 | 80e2592 + fc702d1 | done | `tests/engine/test_orchestrator.py` 12 passed; no code change was needed |
| M2-7 | 75171a3 + 000046d | done | `tests/test_secrets_split.py` 11 + 1 skipped (mode 0600, POSIX only), `tests/test_cli_health.py` 8, `tests/infra/test_compose_static.py` 8 cases added (M1's unchanged); no code change was needed |
| §13 S1-S3 | at 000046d | done | S1 `uv run pytest -q`: 4860 passed, 19 skipped, 9 deselected, 5 xfailed; S2 `ruff check src tests prototypes scripts`: clean; S3 (crash and contract files) inside S1, both lease-kill legs, c3, c6, c11 pass |
| M2b-D27 | after merging `milestone/M0` d3039d1 | done | B-17's ruling: two regression tests (a raising `finish` leaves no `running` attempt and no open reservation; D16 cancels the other live attempts with `run_failed`), both failing before the change (checked). Two test-only hardenings found by full runs: the lost-pump-lock test cuts the lock only once the pump waits idle (mid-statement the error is `OperationalError`, also exit 70, not `PumpLockLost`); the polling helpers of `test_substrate_runs.py` and `test_orchestrator.py` keep one connection per wait (a new one per poll exhausted Windows' client ports once, WSAEADDRINUSE). S1: 4862 passed, 19 skipped, 9 deselected, 5 xfailed; ruff clean |

## Decisions (B-rows)

| # | Decision | Why | Owner check |
|---|---|---|---|
| B-1 | W0 edits two lines of `tests/events/test_kinds.py`, which W0 does not own: `test_the_m1_file_holds_exactly_the_kinds_of_0005` now compares only the kinds whose piece is `M1` with 0005, and `test_a_later_piece_adds_kinds_...` compares with the real files' kinds instead of 0005's | Both compared *every* registered kind with 0005, so the first later `kinds.d` file (M2b's, §4) broke them, against `kinds.py`'s own rule that a later piece adds a file of its own. The tests' intent is kept. Precedent: L-55 / B-36 (M2a narrowed an M1 schema test the same way) | lead: approve, or have the architect own it |
| B-2 | W0 regenerated only the ten schema files §12 lists. `DSA_WRITE_SCHEMAS=1` also rewrote seven others with LF line ends; they were restored byte for byte (no content change) | W0 owns only the listed files | — |
| B-3 | `OutputEntry` is defined before `StepEnded` in `events/models.py` (§4 lists it after) | pydantic needs the field type defined first; the fields and names are §4's | — |
| B-4 | In `paused`, `paused_quota` and `awaiting_gate` the driver applies only the program's `StartStep(resume=True)` actions (re-attach a live attempt), not "nothing" (§6.7's table) | §6.6 makes those runs claimable when an attempt is live; with "apply nothing" a re-driven quota-paused T0 would get no task, its driver would return at once and the scan would re-claim it every `CLAIM_POLL_S`, bumping the epoch forever. Re-attaching starts nothing new | done (lead): amendment M2b-D26, which also covers `draining` with mode `drain` (review finding 1) |
| B-5 | `StartStep` for a revision other than the snapshot's approved one raises `NotImplementedError("M3-7: attempts of another revision")` (→ D16) | M2b has only revision 1; replans are M3-7's (§6.9) | — |
| B-6 | A `LeaseLost` raised by a claim's own new session (no held run concerned) retries the probe on every held session, or on a fresh connection when none is held | §6.2 says "the failing session's probe", but a failed claim has already closed its session | — |
| B-7 | `tests/events/support.py` (M1, not M2-4's) `events(run)` leaves out `run.claimed` when no kind is asked for | `claim()` now appends `run.claimed` (§6.2, frozen), and three M1 integration tests compared the whole stream of a claimed run; the one-line helper change keeps their intent | lead: approve |
| B-8 | The intake step id is `intake.t0`, not §8.1's `intake`; one constant, `agents/intake.py` `STEP_ID` | `Step.id` is M1's frozen `STEP_ID` pattern, which needs a dot, and §8.3's alias needs the same; `intake` fails validation. The lead approved it, and the contract carries it as amendment M2b-D24 (§0, §8.1-§8.3) | done (lead) |
| B-9 | The run's engines snapshot is read back from the CAS with `resolved_at=""` | §8.1 stores it without `resolved_at`, which `EnginesSnapshot` requires; the pin's digest is unchanged | — |
| B-10 | `cancel_step`'s holder path settles a drain only when it ended an attempt (a repeat writes nothing at all) | §6.4 step 2: "any other status writes nothing, so a repeat is a no-op" | — |
| B-11 | `wait_run`'s baseline is the status this drive last read *or wrote*, so a `pause_quota` is not seen as a change at the next re-read | otherwise the first wait after a pause returns at once with `paused_quota` and the call is retried without waiting | — |
| B-12 | `substrate_child.py` takes `--blobs DIR` (a `LocalCas`); the crash parents share one directory between their children | A restarted worker replays the `ok` calls of a killed one from the CAS; in-memory bodies die with the process (the test engineer's finding) | — |
| B-13 | The probe leg keeps a strict xfail, `test_lease_kill_probe_leg_has_no_run_fenced_at_all`: A appends one `run.fenced` with `at = "load"` | §11 says the probe leg has "no `run.fenced`", but B's `run.claimed` NOTIFY wakes A's driver within the 5 s probe and §6.7 step 2 / D10 make a deposed driver append `run.fenced` at `load`. The passing probe-leg test asserts what §11's pass list does require: A writes nothing else, exits 70, and every write check excludes `run.fenced`. The contract conflicts with itself | done (lead): amendment M2b-D25 exempts `load` in both legs; the strict xfail is deleted |
| B-14 | Two M2-4 tests were load-sensitive (`test_a_lost_listener_dies_70`, `test_lease_kill_probe_leg_the_deposed_attempts_no_write`), and so were the `4.5 < t < 9` window of `test_a_claim_behind_a_fenced_transaction…` and the `sleep(5.6)` of `test_the_worker_retries_a_claim_cancelled…` | Fixed with events, not tuned sleeps: the test `die` sets an `asyncio.Event` that the listener test awaits (60 s bound); the lease-kill child's call is also held on a file (`substrate_child.py --hold`), so B's start-up on a loaded PC can never let A's 20 s call end before the cut: the probe leg never opens it (only the probe can end A), the fence leg opens it after B finished (A's commit is fenced); the claim test checks the cause (`QueryCanceled` "statement timeout", lower bound kept, `wait_for` 60 s instead of an upper bound); the retry test waits for the cancel's own log line | done |
| B-15 | Review finding 2 is fixed as the lead said in `_reap` (any task exception is raised: `Fenced`/`LeaseLost` end the drive, anything else goes to D16). `_drain_tasks` does **not** take the literal `task.exception() is not None`: it re-raises `LeaseLost`, ignores `Fenced`, and logs any other exception at critical | `_drain_tasks` runs in the deposed path, where D10 *expects* each task to end `Fenced`; re-raising that would escape `_Driver.run` past `Worker._drive`'s `LeaseLost` handler, skip the release, and so lose the `die(70)` that follows a deposed driver's failed release (`test_a_deposed_driver…_dies_70`). In the D16 path the run has already failed. Either way the drive cannot act on another exception, but it is no longer dropped unlogged | lead: confirm |
| B-16 | `tests/agents/test_intake.py`'s `FlakyFinish` (M2-5's re-drive-after-a-crash-in-`finish` test) now imitates the crash with `psycopg.OperationalError` (a lost connection, which the attempt turns into `LeaseLost`: recover, re-claim, re-drive) instead of `RuntimeError` | With finding 2 fixed, an ordinary exception in `finish` fails the run (D16), which is the point of the fix; the test relied on the old drop-and-re-drive. §12's M2-5 row means a crash, and a lost connection is the in-process crash the worker re-drives from rows | — |
| B-17 | D16 failed the run but left the attempt whose `finish` raised `running`, with its reservations held | Lead ruling M2b-D27: D16's transaction now ends that attempt `failed` and cancels any other live attempt with reason `run_failed`, each with its `step.<end>` and `release_calls`. One deviation from the ruling's words: `failure="error"`, not `"internal_error"`, which M3a's frozen `Failure` (`engine/state.py`) does not have; the message carries `internal_error:<Type>: …` | done (lead); the `failure` value: lead to confirm, or ask the architect for a `Failure` member |

| B-18 | Open (low): `serve`'s pump loop sets `pump_active = 1` before `CommandPump.run` has taken the lock, so a standby's heartbeat can show 1 for a moment between its attempts; and two `serve`s in one process (tests only) put back each other's signal handlers in the wrong order, so `test_orchestrator.py`'s fixture saves and restores them itself | Neither is a production path's error, and both are outside a test's reach to fix without changing `engine/orchestrator.py`; setting the counter after the lock would need `CommandPump` to say when it holds it | lead: leave, or fix in M2-8 |

## Open items

- B-18: `pump_active` reads 1 on a standby for a moment (low).
- B-15: `_drain_tasks` logs instead of re-raising non-`Fenced` exceptions (lead: confirm).
- B-17 (M2b-D27): done; its `failure` is `error`, since `internal_error` is not a frozen `Failure` member (lead: confirm).
- Out-of-ownership test edits for the lead's approval: B-1 (`tests/events/test_kinds.py`), B-7 (`tests/events/support.py`).
- The crash tests' "0 double ledger charges" is checked over the test program's empty ledger; the ledger path is covered in-process
  by the cross-instance `/cancel now` test (a reservation released, the in-flight call committed and charged once).
- A stray one-byte file `A:/DS_Rault_placeholder/x` (written by the test subagent by mistake; the safety check blocked my removal):
  the owner may delete it and its folder.

## State at 000046d (second session, 2026-11-05)

Every work package is committed with its tests on `claude/intelligent-pike-fe0293`; the first session's hand-over below is done
(steps 1-4). Worked in the worktree `eager-zhukovsky-6d3750`; the first session's worktree `intelligent-pike-fe0293` was left on a
detached HEAD at 5573c17 (clean) to free the branch. Left for the lead: the merge review (B-1, B-7, B-15 to B-18), and §13's
L1-L7 (Docker, the owner), none of which this session ran.

## Hand-over (2026-11-05, context near its limit) — done

Worktree `A:\DS_Agentspp\.claude\worktrees\intelligent-pike-fe0293`, branch `claude/intelligent-pike-fe0293` (reset onto
`milestone/M0` d6ee781). The tree is clean; a fresh session can amend or squash the two WIP commits. `var/env.example.proposed` is local (gitignored).

| WP | State | Files |
|---|---|---|
| W0 | committed d58264d | program.py, models, schemas, 0015, kinds file |
| M2-4 | committed 23d4bbf, green; the lead reviews it | substrate_reconciler.py, substrate_child.py, test_substrate_{runs,crash,contract,reconciler}.py |
| M2-5 | committed 21dcff4, `tests/agents/test_intake.py` 55 passed | `agents/__init__.py`, `agents/intake.py`, `agents/charters/intake.md`, `gateway/cards.py` (row), `contracts/golden/progress_card.v1.json` (one case), `tests/gateway/test_cards.py` (one case), `docs/contracts/M2b.md` (amendment M2b-D24) |
| M2-8 | WIP commit 80e2592, code only, no tests yet | `engine/orchestrator.py`, `cli_serve.py` |
| M2-7 | WIP commit 75171a3, code only, no tests yet | `compose.yaml` (gateway, orchestrator, `dsa_cas`), `cli_secrets.py`, `cli_health.py`; `var/env.example.proposed` (gitignored, local) |

Next steps, in §12's order:
1. B-14: harden the two load-sensitive M2-4 tests, then fold in the lead's M2-4 review findings.
2. M2-8: write `tests/engine/test_orchestrator.py` (§12 row: config errors exit 2 naming the variable; `SchemaNotReady` exit 2;
   pump standby takes over; `PumpLockLost` exit 70; a heartbeat with probes and counters within `interval_s`, a slow probe never
   delays a beat (`serve(..., probes=slow_fake)`); SIGTERM -> `stop` -> exit 0; end to end on `pg` with a fake facade:
   `IntakeProgram(acomplete=fake)` through `serve(..., program=..., blobs=MemoryBlobs())`, a text `start_run` command becomes a
   completed run, a result card and a progress event stream). `serve` takes `program`, `blobs`, `die`, `pump_poll_s`,
   `interval_s`, `stop_grace_s` and `probes` for tests. Commit M2-8.
3. M2-7: `tests/test_secrets_split.py`, `tests/test_cli_health.py`, cases added to `tests/infra/test_compose_static.py` (M1's
   cases unchanged): split writes exactly the allow-listed names, atomically, prints no value, refuses a missing password
   (exit 2); `logins` sends verifiers (check the statement text holds `SCRAM-SHA-256$`, never the password); static compose
   checks of §10.1; `healthcheck` exit codes. Commit M2-7.
4. S1-S3 of §13 and the report to the lead.

Untested assumptions to check while writing those tests: `cli_secrets._split` calls `registry.load_config_sync()` for the
`api_key_env` names (the default engines path); `cli_health` uses `conninfo_from_env("DSA_DB_URL")`, which is `""` under `PGHOST`.

## §13 live checks not run by this session

All of L1-L7 (the lead's and the owner's; no Docker in this session). S1-S3 run at each WP commit.

## Live acceptance (2026-11-07, L-62)

On the isolated project `dsa-m2b-check`. `dsa/core:m2b-check` was built from the working tree with the fixes of L-62.

| # | Result | Evidence |
|---|---|---|
| S1, S2, S3 | see the commit | the full suite, ruff, and the substrate set inside it |
| L1 | pass | postgres, gateway and orchestrator healthy; migrations applied; logins set on the isolated database. `/status` itself is part of L3 |
| L2 | pass | after the owner gave the two DB passwords different values, `docker inspect` of each container shows its own secrets and 0 of any other service's, over the 8 secret names set in `.env` |
| L3 | pass | the owner, through the real bot, on Noetrix after its reranker fix: 10 of 10 T0 answers, each ending `📚 From your vault (Noetrix, 6 excerpts)`; from the message to the sent card, p90 18.5 s, median 17.7 s, max 19.1 s against the 30 s limit; 12 outbox rows all `done`, 0 `service.degraded`. Most of the time is Noetrix's CPU reranker. Everything measured on this stack cost 0.107 USD |
| L4 | pass | SIGKILL with call 2 `issued`: epochs [1, 2]; call 1 served from the journal (`issue_count` 1, one `llm.call`); call 2 re-issued with one `call.reissued_uncommitted`; one result card |
| L5 | pass | through the real pump and worker, the test program mounted (4 calls of 20 s): the three notices of M2a §4.5; the call in flight ended `ok`; `/continue` completed the run with one effect. B-19 opened |
| L6 | pass | two test-program containers, three runs, the holder of two killed: both reclaimed with epochs [1, 2], no stale journal write, one effect each, no double `ok`; then two real replicas healthy with two heartbeats |
| L7 | pass (2026-11-08) | the owner slept the PC from 13:57:52Z to 14:08:04Z (10 min 12 s; Windows Power-Troubleshooter event 1, woken by the power button) during a 10 × 90 s test-program run (`run_00000000000000000000000971`) on the isolated project with `dsa/core:m2b-check` and its gateway in owner mode (the real gateway stopped meanwhile). Call 2 was issued 21 s before the sleep and finished `ok` once after the wake; the run completed with 10 distinct `ok` calls, none doubled, all on epoch 1 (one `run.claimed`, no re-claim, no `call.reissued_uncommitted`), one effect row, 0 "down" announcements, 0 restarts of either container, and no WARNING or ERROR in either log. The effect row ends `failed: refused: not the owner's chat` because the test program addresses chat 1: the owner-only guard, as intended |

Changed from §13's table: L4 restarts the container by hand (`docker kill` counts as a manual stop), L4 and L5 use `core.commands` rows instead of the owner's hands, and L5 runs the test program inside the service instead of on the host.
