"""Migrations 0010-0012 (docs/contracts/M2a.md §3): their pinned sha256 (hermetic) and every check of the freeze's evidence script
``docs/notes/M2a-evidence/ddl_check.py`` as ``pg`` tests on a database cloned from the migrated template.

The gateway's statements run under ``SET ROLE dsa_gateway``, the pump's and the lifecycle's as ``dsa_orchestrator``, so a
statement a role may not run fails here as it would in the service."""
import hashlib
from contextlib import contextmanager
from decimal import Decimal

import psycopg
import pytest
from psycopg import errors

from ds_agents.db.migrate import discover

# version -> (name, sha256 of the file's bytes with CRLF replaced by LF), as committed with the M2a contract (981e3db, cffb074)
PINNED = {
    10: ("outbox_gateway", "e742cebbe63cfd112397cdbe280efeaeecff2209f0d3653832c7e457478ffd79"),
    11: ("gateway_reads", "98aa10db7c0f0cf9373ec490a279a1d6f3896f7377ad5cd8bf93d00550180a69"),
    12: ("chat_project", "73b67ecfc973adec02f87a6eaa476324f0b8abe82b32c9de50db523206bff1db"),
}
RUN = "run_01JC000000000000000000000A"
RUN2 = "run_01JC000000000000000000000B"
GATE = "gate_01JC000000000000000000000G"


def test_migrations_0010_to_0012_keep_their_sha256_and_follow_the_five_of_m1():
    found = {m.version: m for m in discover()}
    assert {v: (found[v].name, found[v].sha256) for v in PINNED} == PINNED
    assert [v for v in found if v < 10] == [1, 2, 3, 4, 5]


def test_the_pinned_hash_is_that_of_the_lf_normalised_file():
    from importlib import resources

    folder = resources.files("ds_agents.db.migrations")
    for version, (name, sha) in PINNED.items():
        data = folder.joinpath(f"{version:04d}_{name}.sql").read_bytes()
        assert hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest() == sha


# --- the database ------------------------------------


@contextmanager
def connect_as(dsn, role=None, *, autocommit=True):
    conn = psycopg.connect(dsn, autocommit=autocommit)
    try:
        if role:
            conn.execute(f"SET ROLE {role}")
        yield conn
    finally:
        conn.close()


def as_gateway(dsn, *, autocommit=True):
    return connect_as(dsn, "dsa_gateway", autocommit=autocommit)


@pytest.fixture
def admin(pg_dsn):
    with connect_as(pg_dsn) as conn:
        conn.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                     "VALUES (%s, 'chat', 'T0', 'running', '{}', 'telegram', 'redacted', 'free-proxy'), "
                     "(%s, 'chat', 'T0', 'running', '{}', 'telegram', 'redacted', 'free-proxy')", (RUN, RUN2))
        conn.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                     "VALUES (%s, 1, %s, '{}', 'initial', 'approved')", (RUN, "a" * 64))
        conn.execute("INSERT INTO core.gates (id, run_id, revision, kind, payload, payload_sha256, default_action) "
                     "VALUES (%s, %s, 1, 'approve_l3', '{}', %s, 'reject')", (GATE, RUN, "b" * 64))
        yield conn


def put(admin, key, *, consumer="gateway", side="L1", gate_id=None, due="now()"):
    return admin.execute(
        f"INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, run_id, gate_id, payload, next_attempt_at) "
        f"VALUES (%s, 'tg.send', %s, %s, %s, %s, '{{}}', {due}) RETURNING id", (key, side, consumer, RUN, gate_id)).fetchone()[0]


# --- 0012: seeds ------------------------------------


def test_every_migration_is_applied_in_order(admin):
    versions = [r[0] for r in admin.execute("SELECT version FROM core.schema_migrations ORDER BY version")]
    assert versions == [m.version for m in discover()]


def test_0012_seeds_the_chat_project_and_the_default_project_setting(admin):
    assert admin.execute("SELECT title, data_policy FROM core.projects WHERE id = 'chat'").fetchone() == ("Chat", "redacted")
    assert admin.execute("SELECT value FROM core.settings WHERE key = 'projects.default'").fetchone() == ("chat",)


def test_0012_run_again_keeps_an_owners_edit(admin):
    from importlib import resources

    admin.execute("UPDATE core.projects SET data_policy = 'cloud_ok' WHERE id = 'chat'")
    admin.execute("UPDATE core.settings SET value = '\"other\"' WHERE key = 'projects.default'")
    admin.execute(resources.files("ds_agents.db.migrations").joinpath("0012_chat_project.sql").read_text("utf-8"))
    assert admin.execute("SELECT data_policy FROM core.projects WHERE id = 'chat'").fetchone() == ("cloud_ok",)
    assert admin.execute("SELECT value FROM core.settings WHERE key = 'projects.default'").fetchone() == ("other",)


# --- 0010: the outbox functions ------------------------------------


def test_0010_four_security_definer_functions_with_a_pinned_search_path(admin):
    procs = admin.execute("SELECT proname, prosecdef, proconfig FROM pg_proc WHERE pronamespace = 'core'::regnamespace "
                          "AND proname LIKE 'outbox_%' ORDER BY proname").fetchall()
    assert [p[0] for p in procs] == ["outbox_dead_count", "outbox_recover", "outbox_settle", "outbox_take"]
    assert all(p[1] and p[2] == ["search_path=pg_catalog, pg_temp"] for p in procs), procs


def test_0010_public_cannot_execute_them_and_the_orchestrator_can(admin):
    query = ("SELECT bool_or(has_function_privilege(%s, p.oid, 'EXECUTE')) FROM pg_proc p "
             "WHERE pronamespace = 'core'::regnamespace AND proname LIKE 'outbox_%%'")
    assert admin.execute(query, ("public",)).fetchone()[0] is False
    assert admin.execute(query.replace("bool_or", "bool_and"), ("dsa_orchestrator",)).fetchone()[0] is True


def test_the_gateway_has_no_other_access_to_the_outbox_or_the_ledger(pg_dsn, admin):
    with as_gateway(pg_dsn) as g:
        for statement in ("SELECT 1 FROM core.outbox", "UPDATE core.outbox SET status = 'done'", "SELECT 1 FROM core.ledger"):
            with pytest.raises(errors.InsufficientPrivilege):
                g.execute(statement)


def test_outbox_take_serves_only_due_gateway_l1_rows_in_id_order(pg_dsn, admin):
    g1, g2, g3 = put(admin, "k1"), put(admin, "k2"), put(admin, "k3")
    put(admin, "k-orch", consumer="orchestrator")
    put(admin, "k-l2", side="L2")
    put(admin, "k-l3", side="L3", gate_id=GATE)
    put(admin, "k-future", due="now() + interval '1 hour'")
    with as_gateway(pg_dsn) as g:
        taken = g.execute("SELECT id, status, attempts, lease_until > now() FROM core.outbox_take('gateway', 10, 60)").fetchall()
        assert [t[0] for t in taken] == [g1, g2, g3]
        assert all(t[1:] == ("in_flight", 1, True) for t in taken)
        assert g.execute("SELECT count(*) FROM core.outbox_take('gateway', 10, 60)").fetchone()[0] == 0


@pytest.mark.parametrize("args", [("orchestrator", 10, 60), ("gateway", 0, 60), ("gateway", 101, 60), ("gateway", 10, 5),
                                  (None, 10, 60)])
def test_outbox_take_refuses_bad_arguments(pg_dsn, admin, args):
    with as_gateway(pg_dsn) as g, pytest.raises(errors.InvalidParameterValue):
        g.execute("SELECT * FROM core.outbox_take(%s, %s, %s)", args)


def test_outbox_recover_and_dead_count_refuse_another_consumer(pg_dsn, admin):
    with as_gateway(pg_dsn) as g:
        with pytest.raises(errors.InvalidParameterValue):
            g.execute("SELECT core.outbox_recover('orchestrator')")
        with pytest.raises(errors.InvalidParameterValue):
            g.execute("SELECT core.outbox_dead_count('orchestrator')")


def test_outbox_settle_outcomes(pg_dsn, admin):
    g1, g2, g3, orch = put(admin, "k1"), put(admin, "k2"), put(admin, "k3"), put(admin, "k-orch", consumer="orchestrator")
    with as_gateway(pg_dsn) as g:
        g.execute("SELECT * FROM core.outbox_take('gateway', 10, 60)")
        assert g.execute("SELECT core.outbox_settle(%s, 'done', NULL, '{\"message_id\": 7}')", (g1,)).fetchone()[0] is True
        assert g.execute("SELECT core.outbox_settle(%s, 'done', NULL, '{}')", (g1,)).fetchone()[0] is False      # not in_flight
        g.execute("SELECT core.outbox_settle(%s, 'retry', 30, '{\"error\": \"timeout\"}')", (g2,))
        g.execute("SELECT core.outbox_settle(%s, 'defer', 7, '{\"retry_after\": 7}')", (g3,))
        for outcome, delay in (("bogus", 1), ("retry", -1), ("defer", 86401), ("retry", None), (None, 1)):
            with pytest.raises(errors.InvalidParameterValue):
                g.execute("SELECT core.outbox_settle(%s, %s, %s, '{}')", (g2, outcome, delay))
        assert g.execute("SELECT core.outbox_settle(%s, 'done', NULL, '{}')", (orch,)).fetchone()[0] is False     # never touched
    rows = {r[0]: r[1:] for r in admin.execute(
        "SELECT id, status, attempts, next_attempt_at > now() + interval '20 seconds', "
        "next_attempt_at > now() + interval '5 seconds', done_at IS NOT NULL, lease_until IS NULL, result "
        "FROM core.outbox WHERE id = ANY(%s)", ([g1, g2, g3, orch],))}
    assert rows[g1][0] == "done" and rows[g1][4] and rows[g1][5] and rows[g1][6] == {"message_id": 7}
    assert rows[g2][:3] == ("failed", 1, True)                                  # retry: due in ~30 s, the attempt counted
    assert rows[g3][0] == "pending" and rows[g3][1] == 0 and rows[g3][3] and not rows[g3][2]      # defer: not counted
    assert rows[orch][0] == "pending" and rows[orch][1] == 0


def test_failed_and_pending_rows_are_taken_again_once_due_and_a_dead_row_never(pg_dsn, admin):
    g2, g3 = put(admin, "k2"), put(admin, "k3")
    with as_gateway(pg_dsn) as g:
        g.execute("SELECT * FROM core.outbox_take('gateway', 10, 60)")
        g.execute("SELECT core.outbox_settle(%s, 'retry', 30, '{}')", (g2,))
        g.execute("SELECT core.outbox_settle(%s, 'defer', 7, '{}')", (g3,))
    admin.execute("UPDATE core.outbox SET next_attempt_at = now() - interval '1 second' WHERE id = ANY(%s)", ([g2, g3],))
    with as_gateway(pg_dsn) as g:
        assert sorted(r[0] for r in g.execute("SELECT id FROM core.outbox_take('gateway', 10, 60)")) == sorted([g2, g3])
        g.execute("SELECT core.outbox_settle(%s, 'dead', NULL, '{\"error\": \"chat not found\"}')", (g2,))
        assert g.execute("SELECT core.outbox_recover('gateway')").fetchone()[0] == 1          # g3 was left in_flight
    assert admin.execute("SELECT status, next_attempt_at = 'infinity'::timestamptz, done_at IS NOT NULL FROM core.outbox "
                         "WHERE id = %s", (g2,)).fetchone() == ("failed", True, True)
    recovered = admin.execute("SELECT status, lease_until IS NULL FROM core.outbox WHERE id = %s", (g3,)).fetchone()
    assert recovered == ("pending", True)
    with as_gateway(pg_dsn) as g:
        assert [r[0] for r in g.execute("SELECT id FROM core.outbox_take('gateway', 10, 60)")] == [g3]


def test_concurrent_takers_get_disjoint_rows_and_the_limit_applies_once(pg_dsn, admin):
    batch = [admin.execute("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, payload) "
                           "VALUES (%s, 'tg.send', 'L1', 'gateway', '{}') RETURNING id", (f"skip{i}",)).fetchone()[0]
             for i in range(6)]
    with as_gateway(pg_dsn, autocommit=False) as a, as_gateway(pg_dsn, autocommit=False) as b:
        ta = [r[0] for r in a.execute("SELECT id FROM core.outbox_take('gateway', 3, 60)")]
        tb = [r[0] for r in b.execute("SELECT id FROM core.outbox_take('gateway', 10, 60)")]
        assert len(ta) == 3 and set(ta).isdisjoint(tb) and sorted(ta + tb) == batch
        a.commit()
        b.commit()


def test_a_row_taken_in_an_open_transaction_is_skipped_by_another_taker(pg_dsn, admin):
    put(admin, "slow")          # the row exists before the holder's transaction starts: now() is a transaction's start time
    with as_gateway(pg_dsn, autocommit=False) as hold:
        held = [r[0] for r in hold.execute("SELECT id FROM core.outbox_take('gateway', 1, 60)")]
        with as_gateway(pg_dsn) as g:
            other = [r[0] for r in g.execute("SELECT id FROM core.outbox_take('gateway', 10, 60)")]
        assert held and held[0] not in other
        hold.rollback()


def test_a_retry_settle_notifies_outbox_with_consumer_and_id(pg_dsn, admin):
    row = put(admin, "k1")
    with connect_as(pg_dsn) as listener:
        listener.execute("LISTEN outbox")
        with as_gateway(pg_dsn) as g:
            g.execute("SELECT * FROM core.outbox_take('gateway', 10, 60)")
            g.execute("SELECT core.outbox_settle(%s, 'retry', 1, '{}')", (row,))
        assert [n.payload for n in listener.notifies(timeout=2.0, stop_after=1)] == [f"gateway:{row}"]


def test_the_dead_count_covers_dead_rows_of_the_last_24_hours_only(pg_dsn, admin):
    dead, retried, finished = put(admin, "dead"), put(admin, "retry"), put(admin, "done")
    put(admin, "pending", due="now() + interval '1 hour'")                  # never taken: stays pending
    with as_gateway(pg_dsn) as g:
        g.execute("SELECT * FROM core.outbox_take('gateway', 10, 60)")
        g.execute("SELECT core.outbox_settle(%s, 'dead', NULL, '{}')", (dead,))
        g.execute("SELECT core.outbox_settle(%s, 'retry', 30, '{}')", (retried,))
        g.execute("SELECT core.outbox_settle(%s, 'done', NULL, '{}')", (finished,))
        assert g.execute("SELECT core.outbox_dead_count('gateway')").fetchone()[0] == 1
    admin.execute("UPDATE core.outbox SET done_at = now() - interval '25 hours' WHERE id = %s", (dead,))
    with as_gateway(pg_dsn) as g:
        assert g.execute("SELECT core.outbox_dead_count('gateway')").fetchone()[0] == 0


# --- 0011: gateway reads ------------------------------------


COMMAND = ("INSERT INTO core.commands (kind, run_id, payload, actor, dedupe_key) "
           "VALUES ('cancel', NULL, '{\"mode\": \"drain\"}', 'telegram:1', %s) ON CONFLICT (dedupe_key) DO NOTHING")


def test_the_gateway_inserts_commands_and_dedupes_by_row_count_without_reading_them(pg_dsn, admin):
    with as_gateway(pg_dsn) as g:
        assert (g.execute(COMMAND, ("tg:1:100",)).rowcount, g.execute(COMMAND, ("tg:1:100",)).rowcount) == (1, 0)
        for column in ("payload", "id", "actor", "*"):
            with pytest.raises(errors.InsufficientPrivilege):
                g.execute(f"SELECT {column} FROM core.commands")
        assert g.execute("SELECT count(dedupe_key) FROM core.commands").fetchone()[0] == 1


def test_the_gateway_upserts_its_heartbeat_and_reads_runs_events_and_heartbeats(pg_dsn, admin):
    beat = ("INSERT INTO core.heartbeats (service, instance, beat_at, detail) VALUES ('gateway', 'h:1', now(), %s) "
            "ON CONFLICT (service, instance) DO UPDATE SET beat_at = now(), detail = EXCLUDED.detail")
    with as_gateway(pg_dsn) as g:
        g.execute(beat, ('{"pid": 1}',))
        g.execute(beat, ('{"pid": 2}',))
        assert g.execute("SELECT detail FROM core.heartbeats WHERE service = 'gateway'").fetchone()[0] == {"pid": 2}
        rows = g.execute("SELECT id, status, request, title, tier, last_seq, updated_at FROM core.runs ORDER BY id").fetchall()
        assert [r[0] for r in rows] == [RUN, RUN2]
        g.execute("SELECT seq, kind, step_id, attempt, data FROM core.events WHERE run_id = %s AND seq > 0 ORDER BY seq", (RUN,))
        g.execute("SELECT service, instance, beat_at, detail, now() - beat_at FROM core.heartbeats")


def test_run_spend_sums_committed_llm_usd_per_run_and_the_api_can_read_it(pg_dsn, admin):
    for key, phase, qty in (("1" * 64, "reserve", "0.30"), ("1" * 64, "commit", "0.25"), ("2" * 64, "reserve", "0.10"),
                            ("2" * 64, "release", "0.10"), ("3" * 64, "commit", "0.00001234")):
        admin.execute("INSERT INTO core.ledger (run_id, call_key, kind, phase, qty) VALUES (%s, %s, 'llm_usd', %s, %s)",
                      (RUN, key, phase, qty))
    admin.execute("INSERT INTO core.ledger (run_id, call_key, kind, phase, qty) VALUES (%s, %s, 'llm_calls', 'commit', 1)",
                  (RUN, "4" * 64))
    with as_gateway(pg_dsn) as g:
        assert g.execute("SELECT run_id, usd FROM core.run_spend ORDER BY run_id").fetchall() == [(RUN, Decimal("0.25001234"))]
    with connect_as(pg_dsn, "dsa_api") as api:
        api.execute("SELECT * FROM core.run_spend")


def test_tg_messages_one_progress_card_per_chat_and_run_and_gone_at(pg_dsn, admin):
    insert = ("INSERT INTO core.tg_messages (chat_id, message_id, kind, run_id, last_render_sha256, last_edit_at) "
              "VALUES (%s, %s, %s, %s, %s, now())")
    with as_gateway(pg_dsn) as g:
        g.execute(insert, (1, 10, "progress", RUN, "c" * 64))
        with pytest.raises(errors.UniqueViolation):
            g.execute(insert, (1, 11, "progress", RUN, None))
        g.execute(insert, (1, 12, "progress", RUN2, None))                            # another run
        g.execute(insert, (2, 13, "progress", RUN, None))                             # another chat
        with pytest.raises(errors.CheckViolation):
            g.execute(insert, (1, 14, "progress", None, None))                        # a progress card needs a run
        g.execute(insert, (1, 15, "notice", None, None))
        g.execute("UPDATE core.tg_messages SET gone_at = now(), last_render_sha256 = %s WHERE chat_id = 1 AND message_id = 10",
                  ("d" * 64,))
        assert g.execute("SELECT gone_at IS NOT NULL, created_at IS NOT NULL FROM core.tg_messages "
                         "WHERE chat_id = 1 AND message_id = 10").fetchone() == (True, True)


# --- the orchestrator's statements ------------------------------------


def test_the_orchestrator_applies_a_command_in_one_transaction_and_never_takes_it(pg_dsn, admin):
    admin.execute("INSERT INTO core.commands (kind, run_id, payload, actor, dedupe_key) "
                  "VALUES ('cancel', NULL, '{\"mode\": \"drain\"}', 'telegram:1', 'tg:1:100')")
    with connect_as(pg_dsn, "dsa_orchestrator", autocommit=False) as c:
        took = c.execute("SELECT id, kind, run_id, payload, actor, dedupe_key, "
                         "floor(extract(epoch FROM created_at) * 1000)::bigint FROM core.commands "
                         "WHERE status = 'new' AND kind = ANY(%s) ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED",
                         (["start_run", "cancel", "continue"],)).fetchone()
        assert took is not None and took[1] == "cancel"
        c.execute("SELECT driver_epoch FROM core.runs WHERE id = %s FOR NO KEY UPDATE", (RUN,))
        c.execute("UPDATE core.commands SET status = 'done', result = %s, done_at = now() WHERE id = %s",
                  ('{"ok": true, "code": "applied", "message": ""}', took[0]))
        c.commit()
    assert admin.execute("SELECT status, done_at IS NOT NULL, taken_at IS NULL FROM core.commands WHERE id = %s",
                         (took[0],)).fetchone() == ("done", True, True)
