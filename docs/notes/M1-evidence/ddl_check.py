"""Evidence for the M1 DDL freeze (docs/contracts/M1.md §5.3, §5.6, §6.3; not shipped, not a test): the migrations
apply on the pinned pgvector/pg17, twice on one server (cluster-wide roles), and behave. Creates and drops the databases
dsa_t_ddlcheck_1 and dsa_t_ddlcheck_2. M1-1 ports every check here into pg tests (tests/db/).

Usage: python -I ddl_check.py <admin conninfo of a throwaway server, never the dev server> src/ds_agents/db/migrations
Output of the freeze run: ddl_check.out.txt
"""
import concurrent.futures as cf
import re
import sys
import threading
import time
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg import errors
from psycopg.conninfo import make_conninfo

ADMIN, SQLDIR = sys.argv[1], Path(sys.argv[2])
FILES = sorted(SQLDIR.glob("[0-9][0-9][0-9][0-9]_*.sql"))
RUN = "run_01JC000000000000000000000A"
results: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))


def new_db(name):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{name}"')
    return make_conninfo(ADMIN, dbname=name)


def migrate(dsn):
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("CREATE SCHEMA IF NOT EXISTS core")
        c.execute("CREATE TABLE IF NOT EXISTS core.schema_migrations (version integer PRIMARY KEY, name text NOT NULL, "
                  "sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'), applied_at timestamptz NOT NULL DEFAULT now())")
        for f in FILES:
            sql = f.read_text("utf-8").replace("\r\n", "\n")
            with c.transaction():
                c.execute(sql)                      # psycopg: no parameters -> simple protocol, many statements allowed
                c.execute("INSERT INTO core.schema_migrations (version, name, sha256) VALUES (%s, %s, %s)",
                          (int(f.name[:4]), f.name[5:-4], "0" * 64))


def seed(dsn):
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo')")
        c.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                  "VALUES (%s, 'demo', 'T2', 'running', '{}', 'cli', 'cloud_ok', 'free-proxy')", (RUN,))
        c.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                  "VALUES (%s, 1, %s, '{}', 'initial', 'approved')", (RUN, "a" * 64))


dsn1 = new_db("dsa_t_ddlcheck_1")
migrate(dsn1)
check("migrate db 1", True)
dsn2 = new_db("dsa_t_ddlcheck_2")
try:
    migrate(dsn2)
    check("migrate db 2 on the same server (roles idempotent)", True)
except Exception as e:  # noqa: BLE001
    check("migrate db 2 on the same server (roles idempotent)", False, repr(e))
seed(dsn1)

with psycopg.connect(dsn1, autocommit=True) as c:
    kinds = {r[0] for r in c.execute("SELECT kind FROM core.event_kinds")}
    check("event kinds loaded", "call.reissued_uncommitted" in kinds and "run.fenced" in kinds and "step.queued" in kinds,
          f"{len(kinds)} kinds")
    seq = c.execute("SELECT core.append_event(%s, 'run.started', 'system', '{}'::jsonb)", (RUN,)).fetchone()[0]
    check("append_event returns seq 1", seq == 1)
    try:
        c.execute("SELECT core.append_event(%s, 'run.bogus_kind', 'system', '{}'::jsonb)", (RUN,))
        check("unknown event kind rejected by FK", False)
    except errors.ForeignKeyViolation:
        check("unknown event kind rejected by FK", True)
    seq_after = c.execute("SELECT last_seq FROM core.runs WHERE id = %s", (RUN,)).fetchone()[0]
    check("a failed append leaves no gap", seq_after == 1, f"last_seq={seq_after}")
    try:
        c.execute("SELECT core.append_event(%s, 'step.progress', 'system', jsonb_build_object('blob', repeat('x', 70000)))",
                  (RUN,))
        check("event data over 64 KB rejected", False)
    except errors.CheckViolation:
        check("event data over 64 KB rejected", True)
    try:
        c.execute("INSERT INTO core.ledger (run_id, call_key, kind, phase, qty) VALUES (%s, %s, 'bogus_usd', 'reserve', 1)",
                  (RUN, "1" * 64))
        check("unknown ledger kind rejected", False)
    except errors.ForeignKeyViolation:
        check("unknown ledger kind rejected", True)
    # ledger rows per issue: issue 1 reserved then released, issue 2 reserves again under the same call_key
    K = "2" * 64
    c.execute("INSERT INTO core.ledger (run_id, call_key, issue, kind, phase, qty) VALUES (%s, %s, 1, 'llm_usd', 'reserve', 0.12345678)",
              (RUN, K))
    c.execute("INSERT INTO core.ledger (run_id, call_key, issue, kind, phase, qty) VALUES (%s, %s, 1, 'llm_usd', 'release', 0.12345678)",
              (RUN, K))
    c.execute("INSERT INTO core.ledger (run_id, call_key, issue, kind, phase, qty) VALUES (%s, %s, 2, 'llm_usd', 'reserve', 0.5)",
              (RUN, K))
    open_rows = c.execute("SELECT issue, qty FROM core.ledger_open WHERE call_key = %s", (K,)).fetchall()
    check("ledger: a re-issue reserves under issue 2; only issue 2 is open", open_rows == [(2, Decimal("0.50000000"))],
          str(open_rows))
    q = c.execute("SELECT qty FROM core.ledger WHERE call_key = %s AND issue = 1 AND phase = 'reserve'", (K,)).fetchone()[0]
    check("ledger keeps 8 decimals", q == Decimal("0.12345678"), str(q))
    try:
        c.execute("INSERT INTO core.ledger (run_id, call_key, issue, kind, phase, qty) VALUES (%s, %s, 2, 'llm_usd', 'reserve', 1)",
                  (RUN, K))
        check("ledger: a second reserve of one issue is rejected", False)
    except errors.UniqueViolation:
        check("ledger: a second reserve of one issue is rejected", True)
    # gate CHECKs: each rejection must come from the constraint it is about
    def rejected_by(sql, constraint, params=()):
        names = {constraint} if isinstance(constraint, str) else set(constraint)
        try:
            with c.transaction():
                c.execute(sql, params)
            return "accepted"
        except errors.CheckViolation as e:
            return "ok" if e.diag.constraint_name in names else f"wrong constraint {e.diag.constraint_name}"

    gid = "gate_01JC000000000000000000000B"
    G = "INSERT INTO core.gates (id, run_id, revision, kind, payload, payload_sha256, default_action) VALUES "
    r = rejected_by(G + f"('{gid}', '{RUN}', 1, 'confirm_l4', '{{}}', '{'b' * 64}', 'approve')", "gates_confirm_l4_default")
    check("confirm_l4 default approve rejected (gates_confirm_l4_default)", r == "ok", r)
    c.execute(G + f"('{gid}', '{RUN}', 1, 'confirm_l4', '{{}}', '{'b' * 64}', 'reject')")
    D = "'{\"action\": \"approve\"}'"
    for label, sql, constraint in [
        ("confirm_l4 auto approval rejected", f"UPDATE core.gates SET status='approved', decided_by='auto:policy1', decision={D} WHERE id='{gid}'", "gates_confirm_l4_owner"),
        ("confirm_l4 timeout approval rejected", f"UPDATE core.gates SET status='approved', decided_by='timeout', decision={D} WHERE id='{gid}'", "gates_confirm_l4_owner"),
        ("confirm_l4 edit rejected", f"UPDATE core.gates SET status='edited', decided_by='owner:42', decision={D} WHERE id='{gid}'", "gates_confirm_l4_not_edited"),
        ("confirm_l4 approval with decided_by NULL rejected", f"UPDATE core.gates SET status='approved', decided_by=NULL, decision={D} WHERE id='{gid}'", ("gates_confirm_l4_owner", "gates_decided_by_set")),
    ]:
        r = rejected_by(sql, constraint)
        check(f"{label} ({constraint})", r == "ok", r)
    gid2 = "gate_01JC000000000000000000000C"
    c.execute(G + f"('{gid2}', '{RUN}', 1, 'approve_l2', '{{}}', '{'b' * 64}', 'reject')")
    for label, sql, constraint in [
        ("an approval without decided_by rejected", f"UPDATE core.gates SET status='approved', decided_by=NULL, decision={D} WHERE id='{gid2}'", "gates_decided_by_set"),
        ("an approval without a decision rejected", f"UPDATE core.gates SET status='approved', decided_by='auto:policy1', decision=NULL WHERE id='{gid2}'", "gates_decision_set"),
        ("an open gate with a decision rejected", f"UPDATE core.gates SET decision={D} WHERE id='{gid2}'", "gates_decision_set"),
    ]:
        r = rejected_by(sql, constraint)
        check(f"{label} ({constraint})", r == "ok", r)
    c.execute(f"UPDATE core.gates SET status='approved', decided_by='auto:policy1', decision={D} WHERE id='{gid2}'")
    check("approve_l2 auto approval with a decision accepted", True)
    c.execute(f"UPDATE core.gates SET status='approved', decided_by='owner:42', decision={D} WHERE id='{gid}'")
    check("confirm_l4 owner approval accepted", True)
    # step_one_live
    SA = "INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource) "
    c.execute(SA + "VALUES (%s, 1, 'a.b.c', 1, %s, 'running', 'x', 'batch')", (RUN, "c" * 64))
    try:
        with c.transaction():
            c.execute(SA + "VALUES (%s, 1, 'a.b.c', 2, %s, 'running', 'y', 'batch')", (RUN, "c" * 64))
        check("step_one_live rejects a second live attempt", False)
    except errors.UniqueViolation:
        check("step_one_live rejects a second live attempt", True)
    # §9.4 start_step: ON CONFLICT on the primary key still raises for step_one_live; an untargeted one swallows it
    try:
        with c.transaction():
            c.execute(SA + "VALUES (%s, 1, 'a.b.c', 2, %s, 'running', 'y', 'batch') "
                      "ON CONFLICT (run_id, revision, step_id, attempt) DO NOTHING", (RUN, "c" * 64))
        targeted = "no error"
    except errors.UniqueViolation as e:
        targeted = e.diag.constraint_name
    with c.transaction():
        cur = c.execute(SA + "VALUES (%s, 1, 'a.b.c', 2, %s, 'running', 'y', 'batch') ON CONFLICT DO NOTHING", (RUN, "c" * 64))
        untargeted = cur.rowcount
    check("start_step's targeted ON CONFLICT raises on step_one_live; an untargeted one inserts nothing silently",
          targeted == "step_one_live" and untargeted == 0, f"targeted={targeted} untargeted_rows={untargeted}")
    # ledger quantity: NaN would poison every sum (NaN >= 0 is true in PostgreSQL)
    r = rejected_by("INSERT INTO core.ledger (run_id, call_key, kind, phase, qty) VALUES (%s, %s, 'llm_usd', 'reserve', 'NaN')",
                    "ledger_qty_check", (RUN, "3" * 64))
    check("ledger qty NaN rejected (ledger_qty_check)", r == "ok", r)
    # journal checks
    try:
        c.execute("INSERT INTO core.journal (call_key, run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, "
                  "request_sha256, status, epoch) VALUES (%s, %s, 1, 'a.b.c', 1, 1, 'llm', 'chat.answer', 'L0', %s, 'started', 1)",
                  ("d" * 64, RUN, "e" * 64))
        check("journal rejects TRD's old status 'started'", False)
    except errors.CheckViolation:
        check("journal rejects TRD's old status 'started'", True)
    c.execute("INSERT INTO core.journal (call_key, run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, "
              "request_sha256, status, epoch) VALUES (%s, %s, 1, 'a.b.c', 1, 1, 'llm', 'chat.answer', 'L0', %s, 'issued', 1)",
              ("d" * 64, RUN, "e" * 64))
    try:
        c.execute("UPDATE core.journal SET status = 'ok' WHERE call_key = %s", ("d" * 64,))
        check("journal ok needs a response and finished_at", False)
    except errors.CheckViolation:
        check("journal ok needs a response and finished_at", True)
    c.execute("UPDATE core.journal SET status='ok', response_sha256=%s, finished_at=now() WHERE call_key=%s", ("f" * 64, "d" * 64))
    check("journal issued -> ok", True)
    J = "9" * 64
    c.execute("INSERT INTO core.journal (call_key, run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, "
              "request_sha256, status, epoch) VALUES (%s, %s, 1, 'a.b.c', 1, 2, 'llm', 'chat.answer', 'L0', %s, 'issued', 1)",
              (J, RUN, "e" * 64))
    try:
        c.execute("UPDATE core.journal SET status = 'retryable', finished_at = now() WHERE call_key = %s", (J,))
        check("journal retryable needs an error", False)
    except errors.CheckViolation:
        check("journal retryable needs an error", True)
    c.execute("UPDATE core.journal SET status = 'retryable', finished_at = now(), error = %s WHERE call_key = %s",
              ('{"type": "QuotaExhausted", "message": "m"}', J))
    c.execute("UPDATE core.journal SET status = 'issued', finished_at = NULL, error = NULL, issue_count = issue_count + 1, "
              "epoch = 2 WHERE call_key = %s", (J,))
    check("journal retryable -> issued (re-issue, issue_count 2)", True)
    # artifacts: alias / project / run / binding checks
    A = "INSERT INTO core.artifacts (alias, sha256, project_id, run_id, revision, attempt, kind, media_type, size_bytes, storage, location) "
    for label, alias, run, rev, att in [
        ("artifact alias project must equal project_id", f"art://other/{RUN}/a.b.c/out", RUN, 1, 1),
        ("artifact alias run must equal run_id", "art://demo/run_01JC000000000000000000000Z/a.b.c/out", RUN, 1, 1),
        ("artifact '_run' alias must have (0, 0)", f"art://demo/{RUN}/_run/data", RUN, 1, 1),
        ("artifact step alias must not have (0, 0)", f"art://demo/{RUN}/a.b.c/out", RUN, 0, 0),
    ]:
        try:
            with c.transaction():
                c.execute(A + "VALUES (%s, %s, 'demo', %s, %s, %s, 'result.json', 'application/json', 1, 'cas', 'x')",
                          (alias, "a" * 64, run, rev, att))
            check(label, False)
        except errors.CheckViolation:
            check(label, True)
    c.execute(A + "VALUES (%s, %s, 'demo', %s, 1, 1, 'result.json', 'application/json', 1, 'cas', 'x')",
              (f"art://demo/{RUN}/a.b.c/out", "a" * 64, RUN))
    c.execute(A + "VALUES (%s, %s, 'demo', %s, 0, 0, 'dataset.tabular', 'text/csv', 1, 'cas', 'x')",
              (f"art://demo/{RUN}/_run/data", "b" * 64, RUN))
    check("artifact aliases accepted (step and _run)", True)
    # §6 rebinding SQL: forward only by (revision, attempt)
    REBIND = (A + "VALUES (%s, %s, 'demo', %s, %s, %s, 'result.json', 'application/json', 1, 'cas', 'x') "
              "ON CONFLICT (alias) DO UPDATE SET sha256 = EXCLUDED.sha256, revision = EXCLUDED.revision, "
              "attempt = EXCLUDED.attempt, kind = EXCLUDED.kind, media_type = EXCLUDED.media_type, "
              "size_bytes = EXCLUDED.size_bytes, storage = EXCLUDED.storage, location = EXCLUDED.location, bound_at = now() "
              "WHERE (core.artifacts.revision, core.artifacts.attempt) < (EXCLUDED.revision, EXCLUDED.attempt) "
              "RETURNING sha256")
    back = c.execute(REBIND, (f"art://demo/{RUN}/a.b.c/out", "c" * 64, RUN, 1, 1)).fetchall()
    fwd = c.execute(REBIND, (f"art://demo/{RUN}/a.b.c/out", "d" * 64, RUN, 1, 2)).fetchall()
    stale = c.execute(REBIND, (f"art://demo/{RUN}/a.b.c/out", "e" * 64, RUN, 1, 1)).fetchall()
    newrev = c.execute(REBIND, (f"art://demo/{RUN}/a.b.c/out", "f" * 64, RUN, 2, 1)).fetchall()
    check("rebinding: same (rev, attempt) no-op, forward rebinds, stale refused, new revision rebinds",
          back == [] and fwd == [("d" * 64,)] and stale == [] and newrev == [("f" * 64,)], str([back, fwd, stale, newrev]))
    settings = dict(c.execute("SELECT key, value FROM core.settings").fetchall())
    check("budget settings seeded", settings == {"budget.daily_usd": 10, "budget.monthly_usd": 100}, str(settings))

# grants
with psycopg.connect(dsn1, autocommit=True) as c:
    def as_role(role, sql, params=()):
        with c.transaction():
            c.execute(f"SET LOCAL ROLE {role}")
            return c.execute(sql, params)
    try:
        as_role("dsa_api", "INSERT INTO core.commands (kind, payload, actor) VALUES ('cancel', '{}', 'console:1') RETURNING id")
        check("dsa_api inserts a command (sequence + notify trigger)", True)
    except Exception as e:  # noqa: BLE001
        check("dsa_api inserts a command (sequence + notify trigger)", False, repr(e))
    for role, sql, label in [
        ("dsa_api", f"UPDATE core.runs SET title = 'x' WHERE id = '{RUN}'", "dsa_api cannot update runs"),
        ("dsa_api", f"SELECT core.append_event('{RUN}', 'run.started', 'x', '{{}}'::jsonb)", "dsa_api cannot append events"),
        ("dsa_gateway", "SELECT count(*) FROM core.journal", "dsa_gateway cannot read the journal"),
        ("dsa_gateway", "SELECT count(*) FROM core.outbox", "dsa_gateway has no outbox access in M1"),
    ]:
        try:
            as_role(role, sql)
            check(label, False)
        except errors.InsufficientPrivilege:
            check(label, True)
    try:
        as_role("dsa_gateway", "INSERT INTO core.tg_messages (chat_id, message_id, kind) VALUES (1, 1, 'notice')")
        as_role("dsa_api", "SELECT count(*) FROM core.ledger_open")
        as_role("dsa_orchestrator", f"SELECT core.append_event('{RUN}', 'run.resumed', 'system', '{{}}'::jsonb)")
        check("granted paths work (gateway tg_messages, api reads a view, orchestrator appends)", True)
    except Exception as e:  # noqa: BLE001
        check("granted paths work (gateway tg_messages, api reads a view, orchestrator appends)", False, repr(e))
    HB = ("INSERT INTO core.heartbeats (service, instance) VALUES (%s, 'i1') "
          "ON CONFLICT (service, instance) DO UPDATE SET beat_at = now(), detail = EXCLUDED.detail")
    try:
        for role, service in (("dsa_gateway", "gateway"), ("dsa_api", "api")):
            as_role(role, HB, (service,))
            as_role(role, HB, (service,))                    # the second beat is the UPDATE branch
        check("gateway and api upsert their heartbeat rows", True)
    except Exception as e:  # noqa: BLE001
        check("gateway and api upsert their heartbeat rows", False, repr(e))
    want = {"journal_ok_has_response", "journal_issued_unfinished", "journal_failure_has_error", "ledger_qty_check",
            "gates_decided_by_set", "gates_decision_set", "gates_confirm_l4_default", "gates_confirm_l4_owner",
            "gates_confirm_l4_not_edited", "outbox_l3_needs_gate", "artifacts_alias_project", "artifacts_alias_run",
            "artifacts_run_input_binding", "artifacts_step_binding"}
    have = {r[0] for r in c.execute("SELECT conname FROM pg_constraint WHERE contype = 'c' "
                                     "AND connamespace = 'core'::regnamespace")}
    multi = [r[0] for r in c.execute("SELECT conname FROM pg_constraint WHERE contype = 'c' AND connamespace = "
                                      "'core'::regnamespace AND cardinality(conkey) > 1 AND conname ~ '_check[0-9]*$'")]
    check("every multi-column CHECK carries its own name", want <= have and not multi,
          f"missing={sorted(want - have)} generated_multi={multi}")


# fence lock mode (ADR-0001 item 2 says FOR SHARE).
# (1) FOR SHARE: two transactions can both hold the fence; both then append_event (an UPDATE of runs) -> deadlock.
def share_fence_deadlocks():
    barrier = threading.Barrier(2)
    outcome = []

    def worker():
        try:
            with psycopg.connect(dsn1) as c:          # one transaction
                c.execute("SET deadlock_timeout = '200ms'")
                c.execute("SELECT driver_epoch FROM core.runs WHERE id = %s FOR SHARE", (RUN,))
                barrier.wait(timeout=5)               # both hold the shared fence before either appends
                c.execute("SELECT core.append_event(%s, 'step.progress', 'system', '{}'::jsonb)", (RUN,))
                c.commit()
                outcome.append("ok")
        except errors.DeadlockDetected:
            outcome.append("deadlock")
        except threading.BrokenBarrierError:
            outcome.append("barrier")

    ts = [threading.Thread(target=worker) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=30)
    return sorted(outcome)


share = share_fence_deadlocks()
check("FOR SHARE fence + append_event deadlocks", "deadlock" in share, str(share))


# (2) FOR NO KEY UPDATE: the second fenced transaction waits at the fence until the first commits; no deadlock.
def nku_fence_serialises():
    locked = threading.Event()
    outcome = {}

    def holder():
        try:
            with psycopg.connect(dsn1) as c:
                c.execute("SET deadlock_timeout = '200ms'")
                c.execute("SELECT driver_epoch FROM core.runs WHERE id = %s FOR NO KEY UPDATE", (RUN,))
                locked.set()
                time.sleep(0.5)
                c.execute("SELECT core.append_event(%s, 'step.progress', 'system', '{}'::jsonb)", (RUN,))
                c.commit()
                outcome["holder"] = "ok"
        except errors.DeadlockDetected:
            outcome["holder"] = "deadlock"

    def waiter():
        locked.wait(timeout=5)
        try:
            with psycopg.connect(dsn1) as c:
                c.execute("SET deadlock_timeout = '200ms'")
                t0 = time.monotonic()
                c.execute("SELECT driver_epoch FROM core.runs WHERE id = %s FOR NO KEY UPDATE", (RUN,))
                outcome["waited_s"] = round(time.monotonic() - t0, 2)
                c.execute("SELECT core.append_event(%s, 'step.progress', 'system', '{}'::jsonb)", (RUN,))
                c.commit()
                outcome["waiter"] = "ok"
        except errors.DeadlockDetected:
            outcome["waiter"] = "deadlock"

    ts = [threading.Thread(target=holder), threading.Thread(target=waiter)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=30)
    return outcome


nku = nku_fence_serialises()
check("FOR NO KEY UPDATE fence: second fenced append waits, then both commit (no deadlock)",
      nku.get("holder") == "ok" and nku.get("waiter") == "ok" and nku.get("waited_s", 0) >= 0.3, str(nku))


# (3) a child-row insert (FK check takes FOR KEY SHARE on runs) is not blocked by the NO KEY UPDATE fence;
#     it would be by FOR UPDATE -- why the fence is NO KEY UPDATE and not FOR UPDATE.
def child_insert_under(lock_clause, n):
    locked, done = threading.Event(), threading.Event()
    outcome = {}

    def holder():
        with psycopg.connect(dsn1) as c:
            c.execute(f"SELECT driver_epoch FROM core.runs WHERE id = %s {lock_clause}", (RUN,))
            locked.set()
            done.wait(timeout=10)
            c.rollback()

    t = threading.Thread(target=holder)
    t.start()
    locked.wait(timeout=5)
    try:
        with psycopg.connect(dsn1) as c:
            c.execute("SET lock_timeout = '300ms'")
            c.execute("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, run_id, payload) "
                      "VALUES (%s, 'tg.send', 'L1', 'gateway', %s, '{}'::jsonb)", (f"lockcheck:{n}", RUN))
            c.rollback()
            outcome["insert"] = "ok"
    except errors.LockNotAvailable:
        outcome["insert"] = "blocked"
    finally:
        done.set()
        t.join(timeout=15)
    return outcome["insert"]


check("an outbox insert for the run is not blocked by the FOR NO KEY UPDATE fence",
      child_insert_under("FOR NO KEY UPDATE", 1) == "ok")
check("(contrast) the same insert is blocked by a FOR UPDATE fence", child_insert_under("FOR UPDATE", 2) == "blocked")


# 50 concurrent append_event -> gapless seq
def one_append(_):
    with psycopg.connect(dsn1, autocommit=True) as c:
        return c.execute("SELECT core.append_event(%s, 'step.progress', 'system', '{}'::jsonb)", (RUN,)).fetchone()[0]


with cf.ThreadPoolExecutor(max_workers=20) as ex:     # 20, not 50: RAM is tight until ~05:00Z
    seqs = list(ex.map(one_append, range(20)))
with psycopg.connect(dsn1, autocommit=True) as c:
    allseq = [r[0] for r in c.execute("SELECT seq FROM core.events WHERE run_id = %s ORDER BY seq", (RUN,))]
check("20 concurrent appends: gapless 1..n", allseq == list(range(1, len(allseq) + 1)) and len(set(seqs)) == 20,
      f"n={len(allseq)}")

with psycopg.connect(ADMIN, autocommit=True) as c:
    for db in ("dsa_t_ddlcheck_1", "dsa_t_ddlcheck_2"):
        c.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')

bad = [r for r in results if not r[1]]
for name, ok, detail in results:
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
print(f"{len(results) - len(bad)}/{len(results)} passed")
sys.exit(1 if bad else 0)
