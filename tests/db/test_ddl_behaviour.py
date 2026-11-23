"""The DDL behaviour suite (docs/contracts/M1.md §5.3, §5.6, §6.3): every check of docs/notes/M1-evidence/ddl_check.py as a
`pg` test on the §3.3 fixtures (a database cloned from the migrated template per test), with 50 concurrent append_event
calls staying gapless instead of the script's 20.

Each test's docstring names the script's checks it carries. The migrations under test are the frozen 0001-0005.
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import psycopg
import pytest
from psycopg import errors
from psycopg.types.json import Jsonb

from ds_agents.db.migrate import MigrateReport, discover, migrate

RUN = "run_01JC000000000000000000000A"
GATE_L4 = "gate_01JC000000000000000000000B"
GATE_L2 = "gate_01JC000000000000000000000C"
APPEND = "SELECT core.append_event(%s, %s, 'system', '{}'::jsonb)"
DECIDED = Jsonb({"action": "approve"})


def connect(dsn: str) -> psycopg.Connection:
    return psycopg.connect(dsn, autocommit=True)


@pytest.fixture
def seeded(pg_dsn: str) -> str:
    """The cloned database with one project, one running run and its approved first plan revision (the script's seed)."""
    with connect(pg_dsn) as conn:
        conn.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo')")
        conn.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                     "VALUES (%s, 'demo', 'T2', 'running', '{}', 'cli', 'cloud_ok', 'free-proxy')", (RUN,))
        conn.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                     "VALUES (%s, 1, %s, '{}', 'initial', 'approved')", (RUN, "a" * 64))
    return pg_dsn


def check_violation(conn, query, constraint, params=()):
    """The statement must be rejected by the named CHECK constraint (or one of several), and by no other."""
    names = {constraint} if isinstance(constraint, str) else set(constraint)
    with pytest.raises(errors.CheckViolation) as err, conn.transaction():
        conn.execute(query, params)
    assert err.value.diag.constraint_name in names, err.value.diag.constraint_name


def add_attempt(conn, attempt=1, status="running", step="a.b.c", ref="x"):
    conn.execute("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource) "
                 "VALUES (%s, 1, %s, %s, %s, %s, %s, 'batch')", (RUN, step, attempt, "c" * 64, status, ref))


# --- migrations on one server -------------------------------------------------------------------------------------------


def test_migrations_apply_to_two_databases_of_one_server_with_idempotent_roles(pg_dsn, pg_empty_dsn):
    """'migrate db 1', 'migrate db 2 on the same server (roles idempotent)': the template clone (db 1) has every version, and a
    second database migrates although the cluster-wide roles of 0004 exist already."""
    files = discover()
    with connect(pg_dsn) as conn:
        versions = [r[0] for r in conn.execute("SELECT version FROM core.schema_migrations ORDER BY version")]
    assert versions == [m.version for m in files]
    assert migrate(pg_empty_dsn) == MigrateReport(applied=tuple(m.version for m in files), out_of_order=(), already=0)


# --- events -------------------------------------------------------------------------------------------------------------


def test_event_kinds_are_loaded(pg_dsn):
    """'event kinds loaded' (the three ADR-0001 kinds among them; the union with the JSON files is M1-5's test)."""
    with connect(pg_dsn) as conn:
        kinds = {r[0] for r in conn.execute("SELECT kind FROM core.event_kinds")}
    assert {"call.reissued_uncommitted", "run.fenced", "step.queued"} <= kinds


def test_append_event_numbers_events_and_rejects_bad_ones_without_a_gap(seeded):
    """'append_event returns seq 1', 'unknown event kind rejected by FK', 'a failed append leaves no gap', 'event data over
    64 KB rejected'."""
    with connect(seeded) as conn:
        assert conn.execute(APPEND, (RUN, "run.started")).fetchone()[0] == 1
        with pytest.raises(errors.ForeignKeyViolation):
            conn.execute(APPEND, (RUN, "run.bogus_kind"))
        assert conn.execute("SELECT last_seq FROM core.runs WHERE id = %s", (RUN,)).fetchone()[0] == 1
        with pytest.raises(errors.CheckViolation):
            conn.execute("SELECT core.append_event(%s, 'step.progress', 'system', "
                         "jsonb_build_object('blob', repeat('x', 70000)))", (RUN,))
        assert conn.execute("SELECT last_seq FROM core.runs WHERE id = %s", (RUN,)).fetchone()[0] == 1


def test_50_concurrent_append_event_calls_stay_gapless(seeded):
    """'20 concurrent appends: gapless 1..n', with 50 connections that all append at the same moment."""
    workers = 50
    start = threading.Barrier(workers)

    def one_append(_: int) -> int:
        with connect(seeded) as conn:
            start.wait(timeout=60)                                  # every connection is open before any appends
            return conn.execute(APPEND, (RUN, "step.progress")).fetchone()[0]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        returned = list(pool.map(one_append, range(workers)))
    with connect(seeded) as conn:
        stored = [r[0] for r in conn.execute("SELECT seq FROM core.events WHERE run_id = %s ORDER BY seq", (RUN,))]
        assert conn.execute("SELECT last_seq FROM core.runs WHERE id = %s", (RUN,)).fetchone()[0] == workers
    assert sorted(returned) == list(range(1, workers + 1))
    assert stored == list(range(1, workers + 1))


# --- ledger -------------------------------------------------------------------------------------------------------------


def test_ledger_rows_are_per_issue_and_exact(seeded):
    """'unknown ledger kind rejected', 'ledger: a re-issue reserves under issue 2; only issue 2 is open', 'ledger keeps 8
    decimals', 'ledger: a second reserve of one issue is rejected'."""
    key = "2" * 64
    ins = "INSERT INTO core.ledger (run_id, call_key, issue, kind, phase, qty) VALUES (%s, %s, %s, 'llm_usd', %s, %s)"
    with connect(seeded) as conn:
        with pytest.raises(errors.ForeignKeyViolation):
            conn.execute("INSERT INTO core.ledger (run_id, call_key, kind, phase, qty) "
                         "VALUES (%s, %s, 'bogus_usd', 'reserve', 1)", (RUN, "1" * 64))
        conn.execute(ins, (RUN, key, 1, "reserve", Decimal("0.12345678")))
        conn.execute(ins, (RUN, key, 1, "release", Decimal("0.12345678")))
        conn.execute(ins, (RUN, key, 2, "reserve", Decimal("0.5")))                       # the re-issue reserves again
        assert conn.execute("SELECT issue, qty FROM core.ledger_open WHERE call_key = %s", (key,)).fetchall() == [
            (2, Decimal("0.50000000"))]
        assert conn.execute("SELECT qty FROM core.ledger WHERE call_key = %s AND issue = 1 AND phase = 'reserve'",
                            (key,)).fetchone()[0] == Decimal("0.12345678")
        with pytest.raises(errors.UniqueViolation):
            conn.execute(ins, (RUN, key, 2, "reserve", 1))


def test_ledger_quantity_never_takes_nan(seeded):
    """'ledger qty NaN rejected (ledger_qty_check)': NaN compares above every number, so qty >= 0 alone would let it in."""
    with connect(seeded) as conn:
        check_violation(conn, "INSERT INTO core.ledger (run_id, call_key, kind, phase, qty) "
                              "VALUES (%s, %s, 'llm_usd', 'reserve', 'NaN')", "ledger_qty_check", (RUN, "3" * 64))


# --- gates --------------------------------------------------------------------------------------------------------------

NEW_GATE = ("INSERT INTO core.gates (id, run_id, revision, kind, payload, payload_sha256, default_action) "
            "VALUES (%s, %s, 1, %s, '{}', %s, %s)")
DECIDE = "UPDATE core.gates SET status = %s, decided_by = %s, decision = %s WHERE id = %s"


def test_confirm_l4_gates_default_to_reject_and_only_an_owner_approves(seeded):
    """'confirm_l4 default approve rejected', 'confirm_l4 auto approval rejected', 'confirm_l4 timeout approval rejected',
    'confirm_l4 edit rejected', 'confirm_l4 approval with decided_by NULL rejected', 'confirm_l4 owner approval accepted'."""
    with connect(seeded) as conn:
        check_violation(conn, NEW_GATE, "gates_confirm_l4_default", (GATE_L4, RUN, "confirm_l4", "b" * 64, "approve"))
        conn.execute(NEW_GATE, (GATE_L4, RUN, "confirm_l4", "b" * 64, "reject"))
        check_violation(conn, DECIDE, "gates_confirm_l4_owner", ("approved", "auto:policy1", DECIDED, GATE_L4))
        check_violation(conn, DECIDE, "gates_confirm_l4_owner", ("approved", "timeout", DECIDED, GATE_L4))
        check_violation(conn, DECIDE, "gates_confirm_l4_not_edited", ("edited", "owner:42", DECIDED, GATE_L4))
        check_violation(conn, DECIDE, ("gates_confirm_l4_owner", "gates_decided_by_set"), ("approved", None, DECIDED, GATE_L4))
        conn.execute(DECIDE, ("approved", "owner:42", DECIDED, GATE_L4))
        decided = conn.execute("SELECT status, decided_by FROM core.gates WHERE id = %s", (GATE_L4,)).fetchone()
        assert decided == ("approved", "owner:42")


def test_a_decided_gate_has_a_decider_and_a_decision_and_an_open_one_has_neither(seeded):
    """'an approval without decided_by rejected', 'an approval without a decision rejected', 'an open gate with a decision
    rejected', 'approve_l2 auto approval with a decision accepted'."""
    with connect(seeded) as conn:
        conn.execute(NEW_GATE, (GATE_L2, RUN, "approve_l2", "b" * 64, "reject"))
        check_violation(conn, DECIDE, "gates_decided_by_set", ("approved", None, DECIDED, GATE_L2))
        check_violation(conn, DECIDE, "gates_decision_set", ("approved", "auto:policy1", None, GATE_L2))
        check_violation(conn, "UPDATE core.gates SET decision = %s WHERE id = %s", "gates_decision_set", (DECIDED, GATE_L2))
        conn.execute(DECIDE, ("approved", "auto:policy1", DECIDED, GATE_L2))
        assert conn.execute("SELECT status FROM core.gates WHERE id = %s", (GATE_L2,)).fetchone()[0] == "approved"


# --- step attempts and the journal --------------------------------------------------------------------------------------

SA = ("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource) "
      "VALUES (%s, 1, 'a.b.c', 2, %s, 'running', 'y', 'batch')")


def test_a_step_has_one_live_attempt_and_start_step_must_name_its_conflict_target(seeded):
    """'step_one_live rejects a second live attempt', 'start_step's targeted ON CONFLICT raises on step_one_live; an untargeted
    one inserts nothing silently'."""
    with connect(seeded) as conn:
        add_attempt(conn)
        with pytest.raises(errors.UniqueViolation), conn.transaction():
            conn.execute(SA, (RUN, "c" * 64))
        with pytest.raises(errors.UniqueViolation) as err, conn.transaction():
            conn.execute(SA + " ON CONFLICT (run_id, revision, step_id, attempt) DO NOTHING", (RUN, "c" * 64))
        assert err.value.diag.constraint_name == "step_one_live"
        with conn.transaction():
            untargeted = conn.execute(SA + " ON CONFLICT DO NOTHING", (RUN, "c" * 64)).rowcount
        assert untargeted == 0                                              # swallowed silently: why the target is required
        assert conn.execute("SELECT count(*) FROM core.step_attempts").fetchone()[0] == 1


JOURNAL_COLUMNS = "call_key, run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, request_sha256, status, epoch"
JOURNAL_VALUES = "%s, %s, 1, 'a.b.c', 1, %s, 'llm', 'chat.answer', 'L0', %s, %s, 1"
JOURNAL = f"INSERT INTO core.journal ({JOURNAL_COLUMNS}) VALUES ({JOURNAL_VALUES})"
JOURNAL_FINISHED = f"INSERT INTO core.journal ({JOURNAL_COLUMNS}, finished_at) VALUES ({JOURNAL_VALUES}, now())"


def test_journal_statuses_and_their_required_columns(seeded):
    """'journal rejects TRD's old status started', 'journal ok needs a response and finished_at', 'journal issued -> ok',
    'journal retryable needs an error', 'journal retryable -> issued (re-issue, issue_count 2)'.

    PostgreSQL evaluates a table's CHECKs in name order and reports the first that fails, so each rejected statement satisfies
    every other CHECK and only the named one can answer: 'started' arrives with finished_at set (without it
    journal_issued_unfinished answers first), and so does the 'ok' that lacks only its response."""
    ok_key, retry_key = "d" * 64, "9" * 64
    with connect(seeded) as conn:
        add_attempt(conn)
        check_violation(conn, JOURNAL_FINISHED, "journal_status_check", ("d" * 64, RUN, 1, "e" * 64, "started"))
        conn.execute(JOURNAL, (ok_key, RUN, 1, "e" * 64, "issued"))
        check_violation(conn, "UPDATE core.journal SET status = 'ok' WHERE call_key = %s",
                        "journal_issued_unfinished", (ok_key,))                                   # 'ok' but not finished
        check_violation(conn, "UPDATE core.journal SET status = 'ok', finished_at = now() WHERE call_key = %s",
                        "journal_ok_has_response", (ok_key,))                                     # finished, but no response
        conn.execute("UPDATE core.journal SET status = 'ok', response_sha256 = %s, finished_at = now() WHERE call_key = %s",
                     ("f" * 64, ok_key))
        assert conn.execute("SELECT status FROM core.journal WHERE call_key = %s", (ok_key,)).fetchone()[0] == "ok"

        conn.execute(JOURNAL, (retry_key, RUN, 2, "e" * 64, "issued"))
        check_violation(conn, "UPDATE core.journal SET status = 'retryable', finished_at = now() WHERE call_key = %s",
                        "journal_failure_has_error", (retry_key,))
        conn.execute("UPDATE core.journal SET status = 'retryable', finished_at = now(), error = %s WHERE call_key = %s",
                     (Jsonb({"type": "QuotaExhausted", "message": "m"}), retry_key))
        conn.execute("UPDATE core.journal SET status = 'issued', finished_at = NULL, error = NULL, "
                     "issue_count = issue_count + 1, epoch = 2 WHERE call_key = %s", (retry_key,))
        assert conn.execute("SELECT status, issue_count, epoch FROM core.journal WHERE call_key = %s",
                            (retry_key,)).fetchone() == ("issued", 2, 2)


# --- artifacts ----------------------------------------------------------------------------------------------------------

ART = ("INSERT INTO core.artifacts (alias, sha256, project_id, run_id, revision, attempt, kind, media_type, size_bytes, storage, "
       "location) VALUES (%s, %s, 'demo', %s, %s, %s, 'result.json', 'application/json', 1, 'cas', 'x')")
STEP_ALIAS = f"art://demo/{RUN}/a.b.c/out"
RUN_ALIAS = f"art://demo/{RUN}/_run/data"


@pytest.mark.parametrize("alias, run, revision, attempt, constraint", [
    (f"art://other/{RUN}/a.b.c/out", RUN, 1, 1, "artifacts_alias_project"),
    ("art://demo/run_01JC000000000000000000000Z/a.b.c/out", RUN, 1, 1, "artifacts_alias_run"),
    (RUN_ALIAS, RUN, 1, 1, "artifacts_run_input_binding"),              # a _run alias is bound at (0, 0)
    (STEP_ALIAS, RUN, 0, 0, "artifacts_run_input_binding"),             # a step alias never is
    (STEP_ALIAS, RUN, 1, 0, "artifacts_step_binding"),
    pytest.param(STEP_ALIAS, RUN, 0, 1, "artifacts_step_binding", marks=pytest.mark.xfail(
        raises=pytest.fail.Exception, strict=True,
        reason="open blocker: the frozen 0001 accepts a step alias at (0, 1), §5.3 says revision >= 1 and attempt >= 1; "
               "the lead amends §5.3 or adds migration 0006, then this case loses its mark")),
])
def test_artifact_alias_rules(seeded, alias, run, revision, attempt, constraint):
    """'artifact alias project must equal project_id', 'artifact alias run must equal run_id', 'artifact _run alias must have
    (0, 0)', 'artifact step alias must not have (0, 0)'; each rejected by the CHECK that is about it."""
    with connect(seeded) as conn:
        check_violation(conn, ART, constraint, (alias, "a" * 64, run, revision, attempt))


def test_artifact_aliases_for_a_step_and_for_a_run_input_are_accepted(seeded):
    """'artifact aliases accepted (step and _run)'."""
    with connect(seeded) as conn:
        conn.execute(ART, (STEP_ALIAS, "a" * 64, RUN, 1, 1))
        dataset = ART.replace("'result.json', 'application/json'", "'dataset.tabular', 'text/csv'")
        conn.execute(dataset, (RUN_ALIAS, "b" * 64, RUN, 0, 0))
        assert conn.execute("SELECT count(*) FROM core.artifacts").fetchone()[0] == 2


def test_rebinding_an_alias_only_moves_forward(seeded):
    """'rebinding: same (rev, attempt) no-op, forward rebinds, stale refused, new revision rebinds' (the §6.3 upsert)."""
    rebind = (ART + " ON CONFLICT (alias) DO UPDATE SET sha256 = EXCLUDED.sha256, revision = EXCLUDED.revision, "
              "attempt = EXCLUDED.attempt, kind = EXCLUDED.kind, media_type = EXCLUDED.media_type, "
              "size_bytes = EXCLUDED.size_bytes, storage = EXCLUDED.storage, location = EXCLUDED.location, bound_at = now() "
              "WHERE (core.artifacts.revision, core.artifacts.attempt) < (EXCLUDED.revision, EXCLUDED.attempt) "
              "RETURNING sha256")
    with connect(seeded) as conn:
        conn.execute(ART, (STEP_ALIAS, "a" * 64, RUN, 1, 1))
        same = conn.execute(rebind, (STEP_ALIAS, "c" * 64, RUN, 1, 1)).fetchall()
        forward = conn.execute(rebind, (STEP_ALIAS, "d" * 64, RUN, 1, 2)).fetchall()
        stale = conn.execute(rebind, (STEP_ALIAS, "e" * 64, RUN, 1, 1)).fetchall()
        new_revision = conn.execute(rebind, (STEP_ALIAS, "f" * 64, RUN, 2, 1)).fetchall()
        assert (same, forward, stale, new_revision) == ([], [("d" * 64,)], [], [("f" * 64,)])
        assert conn.execute("SELECT sha256, revision, attempt FROM core.artifacts WHERE alias = %s",
                            (STEP_ALIAS,)).fetchone() == ("f" * 64, 2, 1)


# --- settings, constraints ----------------------------------------------------------------------------------------------


def test_the_account_budget_settings_are_seeded(pg_dsn):
    """'budget settings seeded'; 0012 seeds `projects.default` (M2a B-37), 0036 `questions.timeout_s` (M3b), 0046 the
    M4b settings (M4b §10), 0050 the M5a settings (M5a §2), 0060 the three knowledge settings (M6 §12.2),
    0080 the three M8 settings (M8 §9.4); nothing else is."""
    with connect(pg_dsn) as conn:
        assert dict(conn.execute("SELECT key, value FROM core.settings").fetchall()) == {
            "budget.daily_usd": 10, "budget.monthly_usd": 100, "projects.default": "chat", "questions.timeout_s": 14400,
            "sandbox.queued_notice_s": 600, "sandbox.poll_s": 2, "profile.pii_sample_rows": 200, "publish.poll_s": 10,
            "t1.result_documents_max": 5, "t1.result_text_chars": 1500, "t1.none_timeout_s": 3600,
            "gates.auto_approve": {"max_usd": 3.0, "max_level": "L1", "confirmatory": False, "report_auto_window_s": 0},
            "method_choice.timeout_s": 14400, "deviation.timeout_s": 86400, "check_gate.timeout_s": 86400,
            "knowledge.noetrix": {"provider": "noetrix", "vault": "DS_AUA_Toolkit"},
            "knowledge.argus": {"mode": "auto", "by_tier": {"T2": {"length": "medium", "depth": "standard"},
                                                            "T3": {"length": "medium", "depth": "standard"}},
                                "wait_busy_s": 900, "reserve_usd": 1.0},
            "knowledge.web": {"providers": ["ddgs", "arxiv"]},
            "eta.method": "monte_carlo", "bench.nightly_usd": 3.0, "bench.judge_usd": 1.0}


def test_every_multi_column_check_carries_its_own_name(pg_dsn):
    """'every multi-column CHECK carries its own name'."""
    want = {"journal_ok_has_response", "journal_issued_unfinished", "journal_failure_has_error", "ledger_qty_check",
            "gates_decided_by_set", "gates_decision_set", "gates_confirm_l4_default", "gates_confirm_l4_owner",
            "gates_confirm_l4_not_edited", "outbox_l3_needs_gate", "artifacts_alias_project", "artifacts_alias_run",
            "artifacts_run_input_binding", "artifacts_step_binding", "evidence_index_conflict_pair",
            "memory_episodes_summary_status"}
    with connect(pg_dsn) as conn:
        have = {r[0] for r in conn.execute("SELECT conname FROM pg_constraint WHERE contype = 'c' "
                                           "AND connamespace = 'core'::regnamespace")}
        generated = [r[0] for r in conn.execute("SELECT conname FROM pg_constraint WHERE contype = 'c' AND connamespace = "
                                                "'core'::regnamespace AND cardinality(conkey) > 1 AND conname ~ '_check[0-9]*$'")]
    assert want <= have, sorted(want - have)
    assert generated == []


# --- roles and grants (§5.7) --------------------------------------------------------------------------------------------


def as_role(conn, role, query, params=()):
    with conn.transaction():
        conn.execute(f"SET LOCAL ROLE {role}")
        return conn.execute(query, params)


def test_the_service_roles_can_do_what_5_7_grants_and_nothing_more(seeded):
    """'dsa_api inserts a command (sequence + notify trigger)', 'dsa_api cannot update runs', 'dsa_api cannot append events',
    'dsa_gateway cannot read the journal', 'dsa_gateway has no outbox access in M1', 'granted paths work (gateway tg_messages,
    api reads a view, orchestrator appends)'."""
    with connect(seeded) as conn:
        as_role(conn, "dsa_api",
                "INSERT INTO core.commands (kind, payload, actor) VALUES ('cancel', '{}', 'console:1') RETURNING id")
        for role, query in [
            ("dsa_api", f"UPDATE core.runs SET title = 'x' WHERE id = '{RUN}'"),
            ("dsa_api", f"SELECT core.append_event('{RUN}', 'run.started', 'x', '{{}}'::jsonb)"),
            ("dsa_gateway", "SELECT count(*) FROM core.journal"),
            ("dsa_gateway", "SELECT count(*) FROM core.outbox"),
        ]:
            with pytest.raises(errors.InsufficientPrivilege):
                as_role(conn, role, query)
        as_role(conn, "dsa_gateway", "INSERT INTO core.tg_messages (chat_id, message_id, kind) VALUES (1, 1, 'notice')")
        as_role(conn, "dsa_api", "SELECT count(*) FROM core.ledger_open")
        as_role(conn, "dsa_orchestrator", f"SELECT core.append_event('{RUN}', 'run.resumed', 'system', '{{}}'::jsonb)")


def test_the_gateway_and_the_api_upsert_their_heartbeat_rows(seeded):
    """'gateway and api upsert their heartbeat rows': the second beat takes the UPDATE branch."""
    beat = ("INSERT INTO core.heartbeats (service, instance) VALUES (%s, 'i1') "
            "ON CONFLICT (service, instance) DO UPDATE SET beat_at = now(), detail = EXCLUDED.detail")
    with connect(seeded) as conn:
        for role, service in (("dsa_gateway", "gateway"), ("dsa_api", "api")):
            as_role(conn, role, beat, (service,))
            as_role(conn, role, beat, (service,))
        assert conn.execute("SELECT count(*) FROM core.heartbeats").fetchone()[0] == 2


# --- the fence (§5.6, M1-D12) -------------------------------------------------------------------------------------------

FENCE = "SELECT driver_epoch FROM core.runs WHERE id = %s "


def test_a_for_share_fence_deadlocks_with_append_event(seeded):
    """'FOR SHARE fence + append_event deadlocks': why ADR-0001's FOR SHARE was replaced."""
    both_hold_the_fence = threading.Barrier(2)
    outcome: list[str] = []

    def worker() -> None:
        try:
            with psycopg.connect(seeded) as conn:                              # one transaction
                conn.execute("SET deadlock_timeout = '200ms'")
                conn.execute(FENCE + "FOR SHARE", (RUN,))
                both_hold_the_fence.wait(timeout=10)
                conn.execute(APPEND, (RUN, "step.progress"))
                conn.commit()
                outcome.append("ok")
        except errors.DeadlockDetected:
            outcome.append("deadlock")

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert "deadlock" in outcome, outcome


def test_a_for_no_key_update_fence_serialises_fenced_transactions_without_deadlock(seeded):
    """'FOR NO KEY UPDATE fence: second fenced append waits, then both commit (no deadlock)'."""
    holding = threading.Event()
    outcome: dict[str, object] = {}

    def holder() -> None:
        with psycopg.connect(seeded) as conn:
            conn.execute("SET deadlock_timeout = '200ms'")
            conn.execute(FENCE + "FOR NO KEY UPDATE", (RUN,))
            holding.set()
            time.sleep(0.5)
            conn.execute(APPEND, (RUN, "step.progress"))
            conn.commit()
            outcome["holder"] = "ok"

    def waiter() -> None:
        holding.wait(timeout=10)
        with psycopg.connect(seeded) as conn:
            conn.execute("SET deadlock_timeout = '200ms'")
            began = time.monotonic()
            conn.execute(FENCE + "FOR NO KEY UPDATE", (RUN,))
            outcome["waited_s"] = time.monotonic() - began
            conn.execute(APPEND, (RUN, "step.progress"))
            conn.commit()
            outcome["waiter"] = "ok"

    threads = [threading.Thread(target=holder), threading.Thread(target=waiter)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert outcome.get("holder") == "ok" and outcome.get("waiter") == "ok", outcome
    assert outcome["waited_s"] >= 0.3, outcome                    # the second fenced transaction waited for the first


def outbox_insert_under(dsn: str, lock_clause: str, dedupe_key: str) -> str:
    """Hold a fence of the given strength on the run in one transaction; try an outbox insert for the run in another."""
    holding, done = threading.Event(), threading.Event()
    outcome: dict[str, str] = {}

    def holder() -> None:
        with psycopg.connect(dsn) as conn:
            conn.execute(FENCE + lock_clause, (RUN,))
            holding.set()
            done.wait(timeout=20)
            conn.rollback()

    thread = threading.Thread(target=holder)
    thread.start()
    holding.wait(timeout=10)
    try:
        with psycopg.connect(dsn) as conn:
            conn.execute("SET lock_timeout = '300ms'")
            conn.execute("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, run_id, payload) "
                         "VALUES (%s, 'tg.send', 'L1', 'gateway', %s, '{}'::jsonb)", (dedupe_key, RUN))
            conn.rollback()
            outcome["insert"] = "ok"
    except errors.LockNotAvailable:
        outcome["insert"] = "blocked"
    finally:
        done.set()
        thread.join(timeout=30)
    return outcome["insert"]


def test_an_outbox_insert_for_the_run_is_not_blocked_by_the_no_key_update_fence_but_is_by_for_update(seeded):
    """'an outbox insert for the run is not blocked by the FOR NO KEY UPDATE fence', '(contrast) the same insert is blocked by a
    FOR UPDATE fence': why the fence is NO KEY UPDATE and not FOR UPDATE."""
    assert outbox_insert_under(seeded, "FOR NO KEY UPDATE", "lockcheck:1") == "ok"
    assert outbox_insert_under(seeded, "FOR UPDATE", "lockcheck:2") == "blocked"
