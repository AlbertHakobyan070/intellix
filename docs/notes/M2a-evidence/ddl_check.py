"""Evidence for the M2a SQL freeze (docs/contracts/M2a.md §3; not shipped, not a test): migrations 0001-0012 apply on
the pinned pgvector/pg17, and 0010-0012 behave, with the gateway's statements run under SET ROLE dsa_gateway. Creates and
drops the database dsa_t_m2a_ddlcheck. M2-3 ports every check here into pg tests (tests/engine/test_m2a_sql.py).

Usage: python -I ddl_check.py <admin conninfo of a throwaway server, never the dev server> src/ds_agents/db/migrations
Output of the freeze run: ddl_check.out.txt
"""
import sys
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg import errors
from psycopg.conninfo import make_conninfo

ADMIN, SQLDIR = sys.argv[1], Path(sys.argv[2])
FILES = sorted(SQLDIR.glob("[0-9][0-9][0-9][0-9]_*.sql"))
DB = "dsa_t_m2a_ddlcheck"
RUN = "run_01JC000000000000000000000A"
RUN2 = "run_01JC000000000000000000000B"
ROLE = "SET ROLE dsa_gateway"
results: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))


def expect(name, exc_type, fn):
    try:
        fn()
    except exc_type:
        check(name, True)
        return
    except Exception as e:  # noqa: BLE001 -- the wrong error is a failed check, reported with its type
        check(name, False, f"raised {type(e).__name__}: {e}")
        return
    check(name, False, "no error")


def as_gateway(autocommit=True):
    conn = psycopg.connect(DSN, autocommit=autocommit)
    conn.execute(ROLE)
    return conn


with psycopg.connect(ADMIN, autocommit=True) as c:
    c.execute(f'DROP DATABASE IF EXISTS "{DB}" WITH (FORCE)')
    c.execute(f'CREATE DATABASE "{DB}"')
DSN = make_conninfo(ADMIN, dbname=DB)

with psycopg.connect(DSN, autocommit=True) as c:
    c.execute("CREATE SCHEMA IF NOT EXISTS core")
    c.execute("CREATE TABLE IF NOT EXISTS core.schema_migrations (version integer PRIMARY KEY, name text NOT NULL, "
              "sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'), applied_at timestamptz NOT NULL DEFAULT now())")
    for f in FILES:
        with c.transaction():
            c.execute(f.read_text("utf-8").replace("\r\n", "\n"))
            c.execute("INSERT INTO core.schema_migrations (version, name, sha256) VALUES (%s, %s, %s)",
                      (int(f.name[:4]), f.name[5:-4], "0" * 64))
    versions = [r[0] for r in c.execute("SELECT version FROM core.schema_migrations ORDER BY version")]
    check("0001-0012 apply in order on an empty database", versions == [1, 2, 3, 4, 5, 10, 11, 12], str(versions))

    # seeds (0012)
    row = c.execute("SELECT title, data_policy FROM core.projects WHERE id = 'chat'").fetchone()
    check("0012: project chat with data policy redacted", row == ("Chat", "redacted"), str(row))
    val = c.execute("SELECT value FROM core.settings WHERE key = 'projects.default'").fetchone()
    check('0012: setting projects.default = "chat"', val == ("chat",), str(val))
    c.execute("UPDATE core.projects SET data_policy = 'cloud_ok' WHERE id = 'chat'")
    c.execute((SQLDIR / "0012_chat_project.sql").read_text("utf-8"))
    again = c.execute("SELECT data_policy FROM core.projects WHERE id = 'chat'").fetchone()[0]
    check("0012 re-run keeps an owner's edit (ON CONFLICT DO NOTHING)", again == "cloud_ok", again)
    c.execute("UPDATE core.projects SET data_policy = 'redacted' WHERE id = 'chat'")

    # SECURITY DEFINER with a fixed search_path; not executable by PUBLIC
    procs = c.execute("SELECT proname, prosecdef, proconfig FROM pg_proc WHERE pronamespace = 'core'::regnamespace "
                      "AND proname LIKE 'outbox_%' ORDER BY proname").fetchall()
    check("0010: four outbox functions, SECURITY DEFINER, search_path pinned",
          [p[0] for p in procs] == ["outbox_dead_count", "outbox_recover", "outbox_settle", "outbox_take"]
          and all(p[1] and p[2] == ["search_path=pg_catalog, pg_temp"] for p in procs), str(procs))
    pub = c.execute("SELECT bool_or(has_function_privilege('public', p.oid, 'EXECUTE')) FROM pg_proc p "
                    "WHERE pronamespace = 'core'::regnamespace AND proname LIKE 'outbox_%'").fetchone()[0]
    check("0010: PUBLIC cannot execute them", pub is False, str(pub))
    orch = c.execute("SELECT bool_and(has_function_privilege('dsa_orchestrator', p.oid, 'EXECUTE')) FROM pg_proc p "
                     "WHERE pronamespace = 'core'::regnamespace AND proname LIKE 'outbox_%'").fetchone()[0]
    check("0010: dsa_orchestrator can execute them (default privileges)", orch is True, str(orch))

    # fixtures: two runs, a gate for an L3 row
    c.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
              "VALUES (%s, 'chat', 'T0', 'running', '{}', 'telegram', 'redacted', 'free-proxy'), "
              "(%s, 'chat', 'T0', 'running', '{}', 'telegram', 'redacted', 'free-proxy')", (RUN, RUN2))
    c.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
              "VALUES (%s, 1, %s, '{}', 'initial', 'approved')", (RUN, "a" * 64))
    gate = "gate_01JC000000000000000000000G"
    c.execute("INSERT INTO core.gates (id, run_id, revision, kind, payload, payload_sha256, default_action) "
              "VALUES (%s, %s, 1, 'approve_l3', '{}', %s, 'reject')", (gate, RUN, "b" * 64))

    def outbox(key, *, consumer="gateway", side="L1", gate_id=None, due="now()"):
        return c.execute(f"INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, run_id, gate_id, payload, "
                         f"next_attempt_at) VALUES (%s, 'tg.send', %s, %s, %s, %s, '{{}}', {due}) RETURNING id",
                         (key, side, consumer, RUN, gate_id)).fetchone()[0]

    g1, g2, g3 = outbox("k1"), outbox("k2"), outbox("k3")
    orch_row = outbox("k-orch", consumer="orchestrator")
    l2 = outbox("k-l2", side="L2")
    l3 = outbox("k-l3", side="L3", gate_id=gate)
    future = outbox("k-future", due="now() + interval '1 hour'")

with as_gateway() as g:
    expect("gateway cannot SELECT core.outbox", errors.InsufficientPrivilege, lambda: g.execute("SELECT 1 FROM core.outbox"))
    expect("gateway cannot UPDATE core.outbox", errors.InsufficientPrivilege,
           lambda: g.execute("UPDATE core.outbox SET status = 'done'"))
    expect("gateway cannot SELECT core.ledger", errors.InsufficientPrivilege, lambda: g.execute("SELECT 1 FROM core.ledger"))
    taken = g.execute("SELECT id, status, attempts, lease_until > now() FROM core.outbox_take('gateway', 10, 60)").fetchall()
    check("outbox_take serves only due gateway L1 rows, in id order", [t[0] for t in taken] == [g1, g2, g3],
          f"taken={[t[0] for t in taken]}; not taken: orchestrator={orch_row} L2={l2} L3={l3} future={future}")
    check("outbox_take sets in_flight, attempts 1 and a lease", all(t[1:] == ("in_flight", 1, True) for t in taken),
          str(taken))
    check("nothing more is due", g.execute("SELECT count(*) FROM core.outbox_take('gateway', 10, 60)").fetchone()[0] == 0)
    for args in (("orchestrator", 10, 60), ("gateway", 0, 60), ("gateway", 101, 60), ("gateway", 10, 5), (None, 10, 60)):
        expect(f"outbox_take{args} refused (22023)", errors.InvalidParameterValue,
               lambda a=args: g.execute("SELECT * FROM core.outbox_take(%s, %s, %s)", a))
    expect("outbox_recover('orchestrator') refused (22023)", errors.InvalidParameterValue,
           lambda: g.execute("SELECT core.outbox_recover('orchestrator')"))

    ok = g.execute("SELECT core.outbox_settle(%s, 'done', NULL, '{\"message_id\": 7}')", (g1,)).fetchone()[0]
    check("settle done on an in_flight row returns true", ok is True)
    again = g.execute("SELECT core.outbox_settle(%s, 'done', NULL, '{}')", (g1,)).fetchone()[0]
    check("settle on a row that is not in_flight returns false", again is False)
    g.execute("SELECT core.outbox_settle(%s, 'retry', 30, '{\"error\": \"timeout\"}')", (g2,))
    g.execute("SELECT core.outbox_settle(%s, 'defer', 7, '{\"retry_after\": 7}')", (g3,))
    for bad in (("bogus", 1), ("retry", -1), ("defer", 86401), ("retry", None), (None, 1)):
        expect(f"outbox_settle outcome/delay {bad} refused (22023)", errors.InvalidParameterValue,
               lambda b=bad: g.execute("SELECT core.outbox_settle(%s, %s, %s, '{}')", (g2, b[0], b[1])))
    touched = g.execute("SELECT core.outbox_settle(%s, 'done', NULL, '{}')", (orch_row,)).fetchone()[0]
    check("settle never touches an orchestrator row", touched is False, str(touched))

with psycopg.connect(DSN, autocommit=True) as c:
    rows = {r[0]: r[1:] for r in c.execute(
        "SELECT id, status, attempts, next_attempt_at > now() + interval '20 seconds', "
        "next_attempt_at > now() + interval '5 seconds', done_at IS NOT NULL, lease_until IS NULL, result "
        "FROM core.outbox WHERE id = ANY(%s)", ([g1, g2, g3, orch_row],))}
    check("done: status done, done_at set, lease cleared, result kept",
          rows[g1][0] == "done" and rows[g1][4] and rows[g1][5] and rows[g1][6] == {"message_id": 7}, str(rows[g1]))
    check("retry: status failed, due in ~30 s, attempts counted", rows[g2][:3] == ("failed", 1, True), str(rows[g2]))
    check("defer: status pending, due in ~7 s, attempt not counted",
          rows[g3][0] == "pending" and rows[g3][1] == 0 and rows[g3][3] and not rows[g3][2], str(rows[g3]))
    check("orchestrator row untouched", rows[orch_row][0] == "pending" and rows[orch_row][1] == 0, str(rows[orch_row]))
    c.execute("UPDATE core.outbox SET next_attempt_at = now() - interval '1 second' WHERE id = ANY(%s)", ([g2, g3],))

with as_gateway() as g:
    retaken = sorted(r[0] for r in g.execute("SELECT id FROM core.outbox_take('gateway', 10, 60)"))
    check("failed and pending rows are taken again once due", retaken == sorted([g2, g3]), str(retaken))
    g.execute("SELECT core.outbox_settle(%s, 'dead', NULL, '{\"error\": \"chat not found\"}')", (g2,))
    n = g.execute("SELECT core.outbox_recover('gateway')").fetchone()[0]
    check("outbox_recover moves in_flight rows back to pending (count)", n == 1, f"n={n}")

with psycopg.connect(DSN, autocommit=True) as c:
    dead = c.execute("SELECT status, next_attempt_at = 'infinity'::timestamptz, done_at IS NOT NULL FROM core.outbox "
                     "WHERE id = %s", (g2,)).fetchone()
    check("dead: status failed, next_attempt_at infinity, done_at set", dead == ("failed", True, True), str(dead))
    rec = c.execute("SELECT status, lease_until IS NULL FROM core.outbox WHERE id = %s", (g3,)).fetchone()
    check("recovered row is pending without a lease", rec == ("pending", True), str(rec))

with as_gateway() as g:
    ids = [r[0] for r in g.execute("SELECT id FROM core.outbox_take('gateway', 10, 60)")]
    check("a dead row is never taken again", g2 not in ids and ids == [g3], str(ids))
    g.execute("SELECT core.outbox_settle(%s, 'done', NULL, '{}')", (g3,))

# SKIP LOCKED: two takers in open transactions get disjoint sets; the LIMIT is applied once
with psycopg.connect(DSN, autocommit=True) as c:
    batch = [c.execute("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, payload) "
                       "VALUES (%s, 'tg.send', 'L1', 'gateway', '{}') RETURNING id", (f"skip{i}",)).fetchone()[0]
             for i in range(6)]
a, b = as_gateway(autocommit=False), as_gateway(autocommit=False)
ta = [r[0] for r in a.execute("SELECT id FROM core.outbox_take('gateway', 3, 60)")]
tb = [r[0] for r in b.execute("SELECT id FROM core.outbox_take('gateway', 10, 60)")]
check("concurrent takes are disjoint and cover the due rows (SKIP LOCKED, LIMIT applied once)",
      len(ta) == 3 and set(ta).isdisjoint(tb) and sorted(ta + tb) == batch, f"a={ta} b={tb}")
a.commit()
b.commit()
a.close()
b.close()

# NOTIFY on a retry settle (0003's trigger, payload consumer:id)
with psycopg.connect(DSN, autocommit=True) as listener:
    listener.execute("LISTEN outbox")
    with as_gateway() as g:
        g.execute("SELECT core.outbox_settle(%s, 'retry', 1, '{}')", (batch[0],))
    got = [n.payload for n in listener.notifies(timeout=2.0, stop_after=1)]
    check("a retry settle notifies outbox with consumer:id", got == [f"gateway:{batch[0]}"], str(got))

# outbox_dead_count: dead rows of the last 24 h only (retry, pending, done and older dead rows are not counted)
with as_gateway() as g:
    dc = g.execute("SELECT core.outbox_dead_count('gateway')").fetchone()[0]
    check("outbox_dead_count counts the dead row, not the retry, pending or done ones", dc == 1, f"count={dc}")
    expect("outbox_dead_count('orchestrator') refused (22023)", errors.InvalidParameterValue,
           lambda: g.execute("SELECT core.outbox_dead_count('orchestrator')"))
with psycopg.connect(DSN, autocommit=True) as c:
    c.execute("UPDATE core.outbox SET done_at = now() - interval '25 hours' WHERE id = %s", (g2,))
with as_gateway() as g:
    dc = g.execute("SELECT core.outbox_dead_count('gateway')").fetchone()[0]
    check("outbox_dead_count ignores dead rows older than 24 h", dc == 0, f"count={dc}")

# commands: INSERT ... ON CONFLICT DO NOTHING without SELECT; heartbeats; reads
with as_gateway() as g:
    sql = ("INSERT INTO core.commands (kind, run_id, payload, actor, dedupe_key) "
           "VALUES ('cancel', NULL, '{\"mode\": \"drain\"}', 'telegram:1', %s) ON CONFLICT (dedupe_key) DO NOTHING")
    n1 = g.execute(sql, ("tg:1:100",)).rowcount
    n2 = g.execute(sql, ("tg:1:100",)).rowcount
    check("gateway: targeted command insert dedupes by row count (SELECT on dedupe_key only)", (n1, n2) == (1, 0),
          f"{n1},{n2}")
    for col in ("payload", "id", "actor", "*"):
        expect(f"gateway cannot read core.commands.{col}", errors.InsufficientPrivilege,
               lambda c=col: g.execute(f"SELECT {c} FROM core.commands"))
    hb = ("INSERT INTO core.heartbeats (service, instance, beat_at, detail) VALUES ('gateway', 'h:1', now(), %s) "
          "ON CONFLICT (service, instance) DO UPDATE SET beat_at = now(), detail = EXCLUDED.detail")
    g.execute(hb, ('{"pid": 1}',))
    g.execute(hb, ('{"pid": 2}',))
    d = g.execute("SELECT detail FROM core.heartbeats WHERE service = 'gateway'").fetchone()[0]
    check("gateway: heartbeat upsert", d == {"pid": 2}, str(d))
    r = g.execute("SELECT id, status, request, title, tier, last_seq, updated_at FROM core.runs ORDER BY id").fetchall()
    check("gateway: reads runs", [x[0] for x in r] == [RUN, RUN2])
    g.execute("SELECT seq, kind, step_id, attempt, data FROM core.events WHERE run_id = %s AND seq > 0 ORDER BY seq", (RUN,))
    g.execute("SELECT service, instance, beat_at, detail, now() - beat_at FROM core.heartbeats")
    check("gateway: reads events and heartbeats", True)

with psycopg.connect(DSN) as c:  # one transaction per command (§4.4 step 2)
    c.execute("SET ROLE dsa_orchestrator")
    took = c.execute("SELECT id, kind, run_id, payload, actor, dedupe_key, "
                     "floor(extract(epoch FROM created_at) * 1000)::bigint FROM core.commands "
                     "WHERE status = 'new' AND kind = ANY(%s) ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED",
                     (["start_run", "cancel", "continue"],)).fetchone()
    check("orchestrator: the pump's apply statement", took is not None and took[1] == "cancel", str(took))
    c.execute("SELECT driver_epoch FROM core.runs WHERE id = %s FOR NO KEY UPDATE", (RUN,))
    check("orchestrator: the lifecycle's row lock", True)
    c.execute("UPDATE core.commands SET status = 'done', result = %s, done_at = now() WHERE id = %s",
              ('{"ok": true, "code": "applied", "message": ""}', took[0]))
    c.commit()
with psycopg.connect(DSN, autocommit=True) as c:
    st = c.execute("SELECT status, done_at IS NOT NULL, taken_at IS NULL FROM core.commands WHERE id = %s",
                   (took[0],)).fetchone()
    check("orchestrator: the command settles done in the same transaction, never taken", st == ("done", True, True), str(st))

# run_spend: committed llm_usd only, per run; readable by the gateway and the api
with psycopg.connect(DSN, autocommit=True) as c:
    for key, phase, qty in (("1" * 64, "reserve", "0.30"), ("1" * 64, "commit", "0.25"),
                            ("2" * 64, "reserve", "0.10"), ("2" * 64, "release", "0.10"), ("3" * 64, "commit", "0.00001234")):
        c.execute("INSERT INTO core.ledger (run_id, call_key, kind, phase, qty) VALUES (%s, %s, 'llm_usd', %s, %s)",
                  (RUN, key, phase, qty))
    c.execute("INSERT INTO core.ledger (run_id, call_key, kind, phase, qty) VALUES (%s, %s, 'llm_calls', 'commit', 1)",
              (RUN, "4" * 64))
with as_gateway() as g:
    spend = g.execute("SELECT run_id, usd FROM core.run_spend ORDER BY run_id").fetchall()
    check("run_spend sums committed llm_usd only, per run", spend == [(RUN, Decimal("0.25001234"))], str(spend))
with psycopg.connect(DSN, autocommit=True) as c:
    c.execute("SET ROLE dsa_api")
    c.execute("SELECT * FROM core.run_spend")
    check("api: reads run_spend (default privileges)", True)

# tg_messages
with as_gateway() as g:
    ins = ("INSERT INTO core.tg_messages (chat_id, message_id, kind, run_id, last_render_sha256, last_edit_at) "
           "VALUES (%s, %s, %s, %s, %s, now())")
    g.execute(ins, (1, 10, "progress", RUN, "c" * 64))
    expect("one progress card per (chat, run)", errors.UniqueViolation, lambda: g.execute(ins, (1, 11, "progress", RUN, None)))
    g.execute(ins, (1, 12, "progress", RUN2, None))
    g.execute(ins, (2, 13, "progress", RUN, None))
    check("another run or chat may have its own card", True)
    expect("a progress card needs a run", errors.CheckViolation, lambda: g.execute(ins, (1, 14, "progress", None, None)))
    g.execute(ins, (1, 15, "notice", None, None))
    g.execute("UPDATE core.tg_messages SET gone_at = now(), last_render_sha256 = %s WHERE chat_id = 1 AND message_id = 10",
              ("d" * 64,))
    row = g.execute("SELECT gone_at IS NOT NULL, created_at IS NOT NULL FROM core.tg_messages "
                    "WHERE chat_id = 1 AND message_id = 10").fetchone()
    check("gateway: tg_messages gone_at and created_at", row == (True, True), str(row))

# a row taken in an open transaction is invisible to another taker until that transaction ends
# (the row exists before the holder's transaction starts: now() is a transaction's start time)
with psycopg.connect(DSN, autocommit=True) as c:
    c.execute("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, payload) "
              "VALUES ('slow', 'tg.send', 'L1', 'gateway', '{}')")
hold = as_gateway(autocommit=False)
held =[r[0] for r in hold.execute("SELECT id FROM core.outbox_take('gateway', 1, 60)")]
with as_gateway() as g:
    other = [r[0] for r in g.execute("SELECT id FROM core.outbox_take('gateway', 10, 60)")]
check("a row taken in an open transaction is skipped by another taker", held and held[0] not in other, f"{held} {other}")
hold.rollback()
hold.close()

with psycopg.connect(ADMIN, autocommit=True) as c:
    c.execute(f'DROP DATABASE IF EXISTS "{DB}" WITH (FORCE)')

bad = [r for r in results if not r[1]]
for name, ok, detail in results:
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
print(f"{len(results) - len(bad)}/{len(results)} passed")
sys.exit(1 if bad else 0)
