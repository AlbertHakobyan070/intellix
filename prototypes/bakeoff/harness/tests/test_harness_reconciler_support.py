"""Harness support for the reconciler prototype (ADR-0001 confirming re-run), hermetic: decide_reconciler, the CREATEDB-only
role gate, db.reset without a DBOS system database, close_drives (prefix and run filter), the runner wiring and the compose
entrypoint."""
import json
import re
import sys
import types
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import get_args, get_type_hints

import pytest
from harness import adapter, db, recorder, results, run

FIX = Path(__file__).parent / "fixtures"
EXAMPLE = json.loads((FIX / "result_example.json").read_text(encoding="utf-8"))
LOC = Path(__file__).resolve().parents[4] / "scripts" / "loc.py"
COMPOSE = Path(__file__).resolve().parents[2] / "compose.bakeoff.yaml"
REQUIRED = [1, 2, 3, 4, 5, 6, 7, 8, 9, 11]                                    # c10 (DBOS system database) is n/a


def _result(proto="reconciler", fail=(), na=(), scale=1.0):
    d = json.loads(json.dumps(EXAMPLE))
    d.update(proto=proto, time_scale=scale)
    for c in d["criteria"]:
        if c["id"] in fail:
            c["status"] = "fail"
        elif c["id"] in na:
            c["status"] = "n/a"
    return results.BakeoffResult.model_validate(d)


# ---- results: the new proto and decide_reconciler ----

def test_a_reconciler_result_validates_and_the_exported_schema_lists_the_proto():
    assert _result().proto == "reconciler"
    assert json.loads(results.export_schema())["properties"]["proto"]["enum"] == ["dbos", "langgraph", "reconciler"]


def test_adapter_name_admits_the_reconciler():
    assert get_args(get_type_hints(adapter.Adapter)["name"]) == ("dbos", "langgraph", "reconciler")


def test_decide_reconciler_accepts_when_1_to_9_and_11_pass_and_10_is_na():
    assert results.decide_reconciler(_result(na=[10])) == "accepted"


@pytest.mark.parametrize("c10", ["pass", "n/a", "fail"])
def test_decide_reconciler_ignores_criterion_10(c10):
    r = _result()
    r.criteria[9].status = c10
    assert results.decide_reconciler(r) == "accepted"


@pytest.mark.parametrize("cid", REQUIRED)
def test_decide_reconciler_rejects_any_failing_required_criterion(cid):
    assert results.decide_reconciler(_result(fail=[cid], na=[10])) == "rejected"


@pytest.mark.parametrize("cid", REQUIRED)
def test_decide_reconciler_na_is_not_a_pass(cid):
    assert results.decide_reconciler(_result(na=[10, cid])) == "rejected"


def test_decide_reconciler_rejects_results_that_do_not_count():
    for proto in ("dbos", "langgraph"):
        with pytest.raises(ValueError, match=proto):
            results.decide_reconciler(_result(proto=proto))
    with pytest.raises(ValueError, match="time_scale"):
        results.decide_reconciler(_result(scale=0.01))
    for key in ("postgres_image_digest", "runner_image_digest"):
        r = _result()
        r.versions[key] = "unrecorded"   # what run.py writes when BAKEOFF_*_IMAGE_DIGEST was not exported
        with pytest.raises(ValueError, match=key):
            results.decide_reconciler(r)


# ---- db: the CREATEDB-only role gate and reset ----

ROLE_COLS = ("rolname", "rolsuper", "rolcreaterole", "rolcreatedb", "rolreplication", "rolbypassrls")
CLEAN = {"rolname": "dsa_bakeoff_runner", "rolsuper": False, "rolcreaterole": False, "rolcreatedb": True,
         "rolreplication": False, "rolbypassrls": False}
URL = "postgresql://dsa_bakeoff_runner:s3cret-pw@postgres:5432/postgres"


def test_role_problems_of_a_clean_createdb_only_role_is_empty():
    assert db.role_problems(CLEAN, []) == []


@pytest.mark.parametrize("attr,problem", [("rolsuper", "superuser"), ("rolcreaterole", "createrole"),
                                          ("rolreplication", "replication"), ("rolbypassrls", "bypassrls")])
def test_role_problems_names_each_forbidden_attribute(attr, problem):
    assert db.role_problems({**CLEAN, attr: True}, []) == [problem]


def test_role_problems_names_a_missing_createdb_and_any_membership():
    assert db.role_problems({**CLEAN, "rolcreatedb": False}, []) == ["no createdb"]
    assert db.role_problems(CLEAN, ["pg_monitor", "pg_read_all_data"]) == ["member of pg_monitor, pg_read_all_data"]
    everything = {**CLEAN, "rolsuper": True, "rolcreaterole": True, "rolcreatedb": False,
                  "rolreplication": True, "rolbypassrls": True}
    assert db.role_problems(everything, ["g"]) == [
        "superuser", "createrole", "replication", "bypassrls", "no createdb", "member of g"]


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


def _fake_psycopg(monkeypatch, role=CLEAN, member_of=()):
    """Install a psycopg stand-in; returns the log of connects (url, kwargs) and of executed SQL (url, statement)."""
    log = types.SimpleNamespace(connects=[], sql=[])

    class Conn:
        def __init__(self, url):
            self.url = url

        def __enter__(self):
            return self

        def __exit__(self, *a): ...

        def execute(self, q, *a):
            log.sql.append((self.url, q))
            if "pg_auth_members" in q:
                return _Cur([(n,) for n in member_of])
            if "FROM pg_roles" in q:
                return _Cur([tuple(role[c] for c in ROLE_COLS)])
            return _Cur([])

    def connect(url, **kw):
        log.connects.append((url, kw))
        return Conn(url)

    monkeypatch.setitem(sys.modules, "psycopg", types.SimpleNamespace(connect=connect))
    return log


def test_a_superuser_url_is_refused_and_the_message_never_carries_the_url(monkeypatch):
    log = _fake_psycopg(monkeypatch, role={**CLEAN, "rolname": "dsa_admin", "rolsuper": True, "rolcreaterole": True})
    with pytest.raises(PermissionError) as ei:
        db.require_createdb_only(URL)
    msg = str(ei.value)
    assert msg == ("DSA_BAKEOFF_DB_URL connects as role 'dsa_admin' (superuser, createrole); the reconciler runner needs a "
                   "CREATEDB-only role (review M0 #26): see prototypes/bakeoff/compose.bakeoff.yaml")
    assert "s3cret-pw" not in msg and URL not in msg and "postgres:5432" not in msg
    assert log.connects == [(URL, {"autocommit": True})]                      # one autocommit connection
    assert len(log.sql) == 2 and all("current_user" in q for _, q in log.sql)


def test_membership_and_a_missing_createdb_are_refused_too(monkeypatch):
    _fake_psycopg(monkeypatch, member_of=["pg_monitor"])
    with pytest.raises(PermissionError, match=r"'dsa_bakeoff_runner' \(member of pg_monitor\)"):
        db.require_createdb_only(URL)
    _fake_psycopg(monkeypatch, role={**CLEAN, "rolcreatedb": False})
    with pytest.raises(PermissionError, match=r"\(no createdb\)"):
        db.require_createdb_only(URL)


def test_a_createdb_only_role_passes(monkeypatch):
    log = _fake_psycopg(monkeypatch)
    assert db.require_createdb_only(URL) is None
    assert [url for url, _ in log.connects] == [URL]


def _drop_create(name):
    return [f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)', f'CREATE DATABASE "{name}"']


def test_reset_without_a_dbos_system_database_touches_only_its_own_database(monkeypatch):
    log = _fake_psycopg(monkeypatch)
    monkeypatch.setattr(db, "database_url", lambda admin, name: f"{admin}|{name}")
    assert db.RECONCILER_DB == "dsa_bakeoff_reconciler"
    urls = db.reset("postgresql://admin", bakeoff_db=db.RECONCILER_DB, dbos_sys_db=None)
    assert urls == ("postgresql://admin|dsa_bakeoff_reconciler", "")
    assert log.sql == [("postgresql://admin", q) for q in _drop_create(db.RECONCILER_DB)] + [
        ("postgresql://admin|dsa_bakeoff_reconciler", db.DDL)]
    assert not any(db.DBOS_SYS_DB in q for _, q in log.sql)


def test_reset_defaults_still_build_dsa_bakeoff_and_the_dbos_system_database(monkeypatch):
    log = _fake_psycopg(monkeypatch)
    monkeypatch.setattr(db, "database_url", lambda admin, name: f"{admin}|{name}")
    assert db.reset("postgresql://admin") == ("postgresql://admin|dsa_bakeoff", "postgresql://admin|dsa_bakeoff_dbos_sys")
    assert [q for _, q in log.sql] == _drop_create("dsa_bakeoff") + _drop_create("dsa_bakeoff_dbos_sys") + [db.DDL]


# ---- recorder: close_drives and a drive that was already ended ----

def _clocked():
    ticks = iter(datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=i) for i in range(1000))
    return recorder.MemoryRecorder(clock=lambda: next(ticks))


@pytest.fixture
def dead_workers():
    """Drive spans entered here are never left by the 'dead' worker itself; they are left at teardown, deterministically."""
    with ExitStack() as stack:
        yield stack


def _open(stack, rec, run_id, *worker_ids):
    for w in worker_ids:
        stack.enter_context(rec.drive(run_id, w))


def test_drive_does_not_extend_a_span_that_was_already_ended():
    rec = _clocked()
    with rec.drive("r", "w1@h:1:2"):
        rec.close_drives("w1", run_id="r")                  # the claimant ends the superseded epoch's drive
        ended = rec.snapshot("r").drives[0].ended_at
        assert ended is not None
    assert rec.snapshot("r").drives[0].ended_at == ended


def test_close_drives_matches_the_worker_and_its_at_identities_only(dead_workers):
    rec = _clocked()
    _open(dead_workers, rec, "r", "c6-w1", "c6-w1@h:1:2", "c6-w10@h:1:2", "c6-w1x")
    rec.close_drives("c6-w1")
    assert {d.worker_id: d.ended_at is None for d in rec.snapshot("r").drives} == {
        "c6-w1": False, "c6-w1@h:1:2": False, "c6-w10@h:1:2": True, "c6-w1x": True}


def test_close_drives_leaves_ended_drives_alone_and_can_be_limited_to_one_run(dead_workers):
    rec = _clocked()
    with rec.drive("a", "w1@h:1:2"):
        pass
    first_end = rec.snapshot("a").drives[0].ended_at
    _open(dead_workers, rec, "a", "w1@h:1:3")
    _open(dead_workers, rec, "b", "w1@h:1:3")
    rec.close_drives("w1", run_id="a")
    a, b = rec.snapshot("a").drives, rec.snapshot("b").drives
    assert a[0].ended_at == first_end                       # an ended span is not re-ended
    assert a[1].ended_at is not None and b[0].ended_at is None
    rec.close_drives("w1")                                  # no run_id: every run
    assert rec.snapshot("b").drives[0].ended_at is not None


CLOSE = ("UPDATE bakeoff.drives SET ended_at = clock_timestamp() "
         "WHERE (worker_id = %s OR starts_with(worker_id, %s || '@')) AND ended_at IS NULL")


def _pg(monkeypatch):
    log = []

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a): ...

        def execute(self, sql, params=()):
            log.append((" ".join(sql.split()), tuple(params)))
            return types.SimpleNamespace(fetchone=lambda: (7,))

    rec = recorder.PgRecorder("postgresql://x")
    monkeypatch.setattr(rec, "_connect", Conn)
    return rec, log


def test_pg_close_drives_matches_the_worker_or_its_at_identities(monkeypatch):
    rec, log = _pg(monkeypatch)
    rec.close_drives("c6-w1")
    assert log == [(CLOSE, ("c6-w1", "c6-w1"))]


def test_pg_close_drives_can_be_limited_to_one_run(monkeypatch):
    rec, log = _pg(monkeypatch)
    rec.close_drives("c6-w1", run_id="r1")
    assert log == [(CLOSE + " AND run_id = %s", ("c6-w1", "c6-w1", "r1"))]


def test_pg_drive_closes_its_span_only_while_it_is_open(monkeypatch):
    rec, log = _pg(monkeypatch)
    with rec.drive("r", "w"):
        pass
    assert log[0][0].startswith("INSERT INTO bakeoff.drives") and log[0][1] == ("r", "w")
    assert log[1] == ("UPDATE bakeoff.drives SET ended_at = clock_timestamp() WHERE id = %s AND ended_at IS NULL", (7,))


# ---- run.py: the reconciler wiring ----

def _wire(tmp_path, monkeypatch, role_error=None):
    """Stub every collaborator of run.main (no Postgres, no workers); returns what the stubs saw."""
    seen = types.SimpleNamespace(order=[], reset=[], role=[], cancel=[], dist=[], loc=[], result={})
    adapter_stub = types.SimpleNamespace(setup=lambda env: None, extra_criteria=lambda: {})
    fake_importlib = types.SimpleNamespace(
        import_module=lambda name: types.SimpleNamespace(ADAPTER=adapter_stub),
        metadata=types.SimpleNamespace(version=lambda d: seen.dist.append(d) or "0"))

    def reset(url, **kw):
        seen.order.append("reset")
        seen.reset.append((url, kw))
        return "bakeoff-url", "sys-url"

    def require_createdb_only(url):
        seen.order.append("role")
        seen.role.append(url)
        if role_error:
            raise role_error

    ok = lambda ctx: results.CriterionResult(id=1, name="x", status="pass", evidence="e")  # noqa: E731
    monkeypatch.setattr(run, "ROOT", tmp_path)
    monkeypatch.setattr(run, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(run.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("DSA_BAKEOFF_DB_URL", "postgresql://x")
    monkeypatch.setattr(run, "importlib", fake_importlib)
    monkeypatch.setattr(run.db, "reset", reset)
    monkeypatch.setattr(run.db, "require_createdb_only", require_createdb_only)
    monkeypatch.setattr(run.db, "cancel_pending", lambda u: seen.cancel.append(u) or 0)
    monkeypatch.setattr(run, "load_plan", lambda: None)
    monkeypatch.setattr(run, "PgRecorder", lambda *a: None)
    monkeypatch.setattr(run, "Ctx", lambda *a: types.SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(run, "make_spawn", lambda *a: None)
    monkeypatch.setattr(run, "_load_loc", lambda p: seen.loc.append(p))
    monkeypatch.setattr(run, "SHARED", {1: ok})
    monkeypatch.setattr(run, "BakeoffResult",
                        lambda **k: seen.result.update(k) or types.SimpleNamespace(model_dump_json=lambda: "{}"))
    return seen


def _main(tmp_path, proto, criteria="1,10"):
    return run.main(["--proto", proto, "--criteria", criteria, "--out", str(tmp_path / "o.json")])


@pytest.mark.parametrize("proto,dist,role_calls", [
    ("dbos", "dbos", 0), ("langgraph", "langgraph", 0), ("reconciler", "psycopg", 1)])
def test_runner_gates_the_role_picks_the_database_and_records_the_version(tmp_path, monkeypatch, proto, dist, role_calls):
    seen = _wire(tmp_path, monkeypatch)
    assert _main(tmp_path, proto) == 0
    assert seen.role == ["postgresql://x"] * role_calls
    reconciler = {"bakeoff_db": "dsa_bakeoff_reconciler", "dbos_sys_db": None}
    assert seen.reset == [("postgresql://x", reconciler if proto == "reconciler" else {})]
    assert seen.dist == [dist]
    assert list(seen.result["versions"]) == ["python", dist, "postgres_image_digest", "runner_image_digest"]
    assert seen.result["proto"] == proto and seen.loc == [f"prototypes/bakeoff/proto_{proto}"]
    if proto != "dbos":
        assert seen.cancel == []                            # cancel_pending stays DBOS-only


def test_runner_refuses_a_non_createdb_only_role_before_it_resets_anything(tmp_path, monkeypatch):
    seen = _wire(tmp_path, monkeypatch, role_error=PermissionError("needs a CREATEDB-only role"))
    with pytest.raises(PermissionError, match="CREATEDB-only"):
        _main(tmp_path, "reconciler")
    assert seen.order == ["role"] and seen.reset == [] and seen.result == {}
    seen = _wire(tmp_path, monkeypatch)
    _main(tmp_path, "reconciler")
    assert seen.order == ["role", "reset"]


NA_REASON = ("DBOS system-database coexistence; the reconciler has no system database (ADR-0001)")


@pytest.mark.parametrize("proto,selected,na", [
    ("reconciler", "7,9,10,11", {10: ("dbos_system_db_only", NA_REASON)}),
    ("langgraph", "6,7,8,9,10,11", {i: ("dbos_only", "DBOS-only criterion") for i in range(7, 12)}),
    ("dbos", "1,7,10", {}),
])
def test_runner_marks_the_criteria_a_prototype_does_not_run_as_na(tmp_path, monkeypatch, proto, selected, na):
    seen = _wire(tmp_path, monkeypatch)
    _main(tmp_path, proto, selected)
    rows = {c.id: c for c in seen.result["criteria"] if c.status == "n/a" and c.name != "not_selected"}
    assert {i: (c.name, c.evidence) for i, c in rows.items()} == na
    assert [c.id for c in seen.result["criteria"]] == list(range(1, 12))


def test_runner_loc_skips_the_reconciler_criteria_file(tmp_path, monkeypatch):
    proto = tmp_path / "prototypes" / "bakeoff" / "proto_reconciler"
    proto.mkdir(parents=True)
    (proto / "worker.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    (proto / "criteria.py").write_text("a = 1\n" * 50, encoding="utf-8")
    monkeypatch.setattr(run, "ROOT", tmp_path)
    monkeypatch.setattr(run, "LOC_SCRIPT", LOC)
    assert run._load_loc("prototypes/bakeoff/proto_reconciler").loc == 2


# ---- compose.bakeoff.yaml: hash-pinned uv, the lock installed with --require-hashes, extras only where they exist ----

@pytest.fixture(scope="module")
def script():
    yaml = pytest.importorskip("yaml")
    svc = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]["bakeoff-runner"]
    return "\n".join(svc["entrypoint"])


def test_compose_installs_uv_by_hash_and_the_lock_with_require_hashes(script):
    uv_req = re.search(r"^uv==0\.11\.21\b(?:[^\n]*\\\n)*[^\n]*", script, re.M)       # the requirement line and its continuations
    assert uv_req and len(set(re.findall(r"--hash=sha256:[0-9a-f]{64}\b", uv_req.group()))) == 3
    assert "pip install --quiet --require-hashes --no-deps -r " in script
    assert "uv pip install --quiet --require-hashes --python /tmp/venv/bin/python -r -" in script


def test_compose_adds_a_proto_extra_only_for_dbos_and_langgraph(script):
    assert 'case "$$proto" in dbos|langgraph) extras="$$extras --extra bakeoff-$$proto" ;; esac' in script
    assert "--extra bakeoff-reconciler" not in script


def test_compose_entrypoint_escapes_every_dollar_for_compose_interpolation(script):
    assert "$" not in script.replace("$$", "")
