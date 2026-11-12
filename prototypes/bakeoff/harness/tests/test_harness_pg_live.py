"""Live: reset dsa_bakeoff on the compose Postgres and round-trip every PgRecorder method. Run with `-m live`.

Needs DSA_DB_ADMIN_URL (an admin URL, e.g. postgresql://dsa_admin:...@127.0.0.1:55432/dsa) and `.[bakeoff]`.
"""
import os
from datetime import timedelta
from decimal import Decimal

import pytest

pytestmark = pytest.mark.live
psycopg = pytest.importorskip("psycopg", exc_type=ImportError)  # psycopg raises a bare ImportError when libpq is missing

from harness import db  # noqa: E402
from harness.detect import double_charges, duplicate_effects, overlapping_drivers, reissued_calls, stale_writes, start_lag  # noqa: E402
from harness.recorder import PgRecorder  # noqa: E402


@pytest.fixture(scope="module")
def urls():
    admin = os.environ.get("DSA_DB_ADMIN_URL")
    if not admin:
        pytest.fail("DSA_DB_ADMIN_URL is not set; live tests need the compose postgres")
    return db.reset(admin)


def test_reset_creates_schema_and_an_empty_dbos_sys_database(urls):
    bakeoff, sys_url = urls
    with psycopg.connect(bakeoff) as c:
        tables = {r[0] for r in c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='bakeoff'")}
    assert tables == {"calls", "ledger", "writes", "revisions", "step_events", "drives", "effects"}
    with psycopg.connect(sys_url) as c:
        assert c.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema NOT IN "
                         "('pg_catalog','information_schema')").fetchone()[0] == 0


def test_reset_is_repeatable_and_wipes_rows(urls):
    bakeoff, _ = urls
    PgRecorder(bakeoff).record_call("wipe", "wipe:s1:1", "s1", 1, "w1")
    db.reset(os.environ["DSA_DB_ADMIN_URL"])
    assert PgRecorder(bakeoff).snapshot("wipe").calls == []


def test_every_recorder_method_round_trips(urls, tmp_path):
    bakeoff, _ = urls
    rec = PgRecorder(bakeoff, art_dir=tmp_path)
    r = "live1"
    rec.record_call(r, f"{r}:s1:1", "s1", 1, "w1")
    rec.charge(r, f"{r}:s1:1", Decimal("0.012345"), "w1")
    sha = rec.write_artifact(r, 1, "s1", 1, "s1.json", b"{}", "w1")
    rec.commit_revision(r, 1, ["s1", "s2"])
    for ev in ("started", "finished", "gate_waiting", "gate_resolved"):
        rec.step_event(r, "s1", 1, ev, "w1")
    with rec.drive(r, "w1"):
        assert rec.snapshot(r).drives[0].ended_at is None
    rec.effect(r, f"publish:{r}", "w1")
    s = rec.snapshot(r)
    assert [c.call_key for c in s.calls] == [f"{r}:s1:1"] and s.ledger[0].usd == Decimal("0.012345")
    assert s.writes[0].sha256 == sha and (tmp_path / r / "s1.json").read_bytes() == b"{}"
    assert s.revisions[0].steps == ("s1", "s2") and [e.event for e in s.events][0] == "started"
    assert s.drives[0].ended_at is not None and s.effects[0].effect_key == f"publish:{r}"
    assert s.calls[0].at.tzinfo is not None
    # no hidden uniqueness: a second charge/effect/call is stored, and the detectors see it
    rec.charge(r, f"{r}:s1:1", Decimal("0.01"), "w2")
    rec.effect(r, f"publish:{r}", "w2")
    rec.record_call(r, f"{r}:s1:1", "s1", 1, "w2")
    s = rec.snapshot(r)
    assert double_charges(s.ledger) == [f"{r}:s1:1"] and duplicate_effects(s.effects) == [f"publish:{r}"]
    assert reissued_calls(s.calls) == [f"{r}:s1:1"]
    assert start_lag(s.events, "s1", "s1") is not None and stale_writes(s.writes, s.revisions) == []
    assert overlapping_drivers(s.drives) == []


def test_conn_passthrough_joins_the_callers_transaction(urls):
    bakeoff, _ = urls
    rec = PgRecorder(bakeoff)
    with psycopg.connect(bakeoff) as conn:                     # not autocommit: rolled back on error
        rec.charge("txn", "txn:s1:1", Decimal("1"), "w1", conn=conn)
        rec.write_artifact("txn", 1, "s1", 1, "s1.json", b"x", "w1", conn=conn)
        rec.effect("txn", "publish:txn", "w1", conn=conn)
        assert rec.snapshot("txn").ledger == []                # not visible to others before commit
        conn.rollback()
    s = rec.snapshot("txn")
    assert (s.ledger, s.writes, s.effects) == ([], [], [])


def test_close_drives_ends_open_drives_of_a_dead_worker(urls):
    bakeoff, _ = urls
    rec = PgRecorder(bakeoff)
    with psycopg.connect(bakeoff, autocommit=True) as c:
        c.execute("INSERT INTO bakeoff.drives (run_id, worker_id) VALUES ('dead', 'wX')")
    assert rec.snapshot("dead").drives[0].ended_at is None
    rec.close_drives("wX")
    d = rec.snapshot("dead").drives[0]
    assert d.ended_at is not None and d.ended_at - d.started_at < timedelta(minutes=1)
