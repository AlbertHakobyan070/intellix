"""M2-8's acceptance tests (docs/contracts/M2b.md §12, M2-8 row): `engine/orchestrator.py` and `dsa serve orchestrator`.

Hermetic: throwaway databases (`pg_dsn`, `pg_empty_dsn`); the engines config is TEST_CONFIG from a temporary file (`serve` loads
the default paths, so the `engines` fixture points them there); the facade is `IntakeProgram(acomplete=Fake(...))` or the
substrate's `TestProgram`; the probes are fakes; `die` records instead of calling `os._exit`. `serve` is stopped by cancelling its
task, except in the SIGTERM test. Two `serve`s in one process share a heartbeat instance (`<host>:<pid>`), so the standby test
checks the pump lock's holder and a command applied after the takeover, not heartbeats."""
from __future__ import annotations

import asyncio
import copy
import json
import secrets
import signal
import threading
import time
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb

from ds_agents import cli_serve
from ds_agents.agents.intake import IntakeProgram
from ds_agents.config import Paths
from ds_agents.db.pool import connect
from ds_agents.engine import commands, gates, ingest
from ds_agents.engine.commands import CommandPump
from ds_agents.engine.orchestrator import OrchestratorConfig, OrchestratorConfigError, OrchestratorExit, serve
from ds_agents.engine.substrate_reconciler import Worker
from ds_agents.payloads import ProbeResult
from ds_agents.tools import registry as tools
from tests.agents.test_intake import Fake, ok
from tests.conftest import TEST_CONFIG
from tests.engine.substrate_child import TestProgram
from tests.engine.support import MemoryBlobs

SECRET = "s3cret-pw-never-printed"
PUMP_HOLDER = ("SELECT a.pid FROM pg_stat_activity a JOIN pg_locks l ON l.pid = a.pid "
               "WHERE a.application_name = 'dsa-command-pump' AND l.locktype = 'advisory' AND l.granted")


# --- fixtures and helpers -------------------------------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def registrations_put_back(monkeypatch):
    """`serve()` registers the ingest handler, the plan reviser and two tools process-wide: each test gets its own copy."""
    monkeypatch.setattr(commands, "_HANDLERS", {k: v for k, v in commands._HANDLERS.items() if k != "ingest"})
    monkeypatch.setattr(ingest, "_state", None)
    monkeypatch.setattr(gates, "_REVISER", gates._REVISER)
    monkeypatch.setattr(tools, "_IMPLS", dict(tools._IMPLS))


@pytest.fixture
def engines(tmp_path, monkeypatch):
    """`serve` calls `registry.load_config()` on its default paths: TEST_CONFIG plus an `intake.classify` binding."""
    monkeypatch.setenv("P1_KEY", "sk-test-p1-secret")
    cfg = copy.deepcopy(TEST_CONFIG)
    cfg["profiles"]["test"]["roles"]["intake.classify"] = {
        "primary": {"provider": "p1", "model": "m1"}, "fallbacks": [], "on_exhausted": "degrade"}
    path = tmp_path / "engines.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("DS_AGENTS_ENGINES_FILE", str(path))
    monkeypatch.setenv("DS_AGENTS_ENGINES_LOCAL_FILE", str(tmp_path / "missing.local.json"))
    return path


class Died(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(f"die({code})")
        self.code = code


def quiet_probes() -> dict[str, ProbeResult]:
    return {}


class Orchestrators:
    """`serve` tasks over one test database; cancelled at teardown, and the signal handlers put back as they were."""

    def __init__(self, dsn: str, tmp_path) -> None:
        self.dsn, self.tmp = dsn, tmp_path
        self.tasks: list[asyncio.Task] = []
        self.died: list[int] = []

    def die(self, code: int):
        self.died.append(code)
        raise Died(code)

    def start(self, **kw) -> asyncio.Task:
        args = {"program": TestProgram(calls=1), "blobs": MemoryBlobs(), "die": self.die, "pump_poll_s": 0.2, "interval_s": 0.3,
                "stop_grace_s": 5.0, "probes": quiet_probes, **kw}
        config = OrchestratorConfig(self.dsn, self.tmp / "cas", tag_key=secrets.token_bytes(32))    # M7 §16 item 31
        task = asyncio.create_task(serve(config, **args), name="serve")
        self.tasks.append(task)
        return task

    async def sql(self, query: str, params: tuple = ()) -> list[tuple]:
        async with await connect(self.dsn, autocommit=True) as conn:
            cur = await conn.execute(query, params)
            return await cur.fetchall() if cur.description else []

    async def until(self, query: str, params: tuple, want, timeout: float = 60, what: str = "") -> list[tuple]:
        deadline = time.monotonic() + timeout
        async with await connect(self.dsn, autocommit=True) as conn:  # one connection per wait (Windows client ports)
            while True:
                cur = await conn.execute(query, params)
                rows = await cur.fetchall() if cur.description else []
                if want(rows):
                    return rows
                for task in self.tasks:                 # a dead serve fails the test at once, with its own error
                    if task.done() and not task.cancelled() and task.exception() is not None:
                        raise task.exception()
                if time.monotonic() > deadline:
                    raise AssertionError(f"timed out after {timeout}s waiting for {what or query}; last rows {rows}")
                await asyncio.sleep(0.05)

    async def pump_holder(self) -> int:
        return (await self.until(PUMP_HOLDER, (), lambda r: len(r) == 1, what="a pump to hold the lock"))[0][0]

    async def heartbeat(self) -> dict:
        rows = await self.until("SELECT detail FROM core.heartbeats WHERE service = 'orchestrator'", (), bool,
                                what="the first heartbeat")
        return rows[0][0]

    async def add(self, kind: str, payload: dict, *, key: str | None = None) -> int:
        return (await self.sql("INSERT INTO core.commands (kind, payload, actor, dedupe_key) VALUES (%s, %s, 'telegram:42', %s) "
                               "RETURNING id", (kind, Jsonb(payload), key)))[0][0]

    async def applied(self, cid: int) -> dict:
        rows = await self.until("SELECT status, result FROM core.commands WHERE id = %s", (cid,),
                                lambda r: r[0][0] in ("done", "rejected"), what=f"command {cid} to be applied")
        assert rows[0][0] == "done", rows
        return rows[0][1]

    async def close(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


@pytest.fixture
async def orch(pg_dsn, engines, tmp_path):
    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    o = Orchestrators(pg_dsn, tmp_path)
    try:
        yield o
    finally:
        await o.close()
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


# --- configuration (exit 2) -----------------------------------------------------------------------------------------------------

def test_no_database_setting_is_refused_naming_the_variables():
    with pytest.raises(OrchestratorConfigError, match="DSA_DB_URL") as err:
        OrchestratorConfig.from_env({"DSA_PATHS_VIEW": "container"})
    assert "PGHOST" in str(err.value)


@pytest.mark.parametrize(("view", "message"), [("host", "DSA_PATHS_VIEW must be container"),
                                                ("bogus", "DSA_PATHS_VIEW must be host or container")])
def test_a_view_without_the_cas_is_refused_naming_the_variable_never_a_value(view, message):
    with pytest.raises(OrchestratorConfigError, match=message) as err:
        OrchestratorConfig.from_env({"DSA_DB_URL": f"postgresql://dsa:{SECRET}@db/dsa", "DSA_PATHS_VIEW": view})
    assert SECRET not in str(err.value) and "bogus" not in str(err.value)


def test_a_valid_environment_gives_the_conninfo_and_the_container_cas():
    url, key = f"postgresql://dsa:{SECRET}@db/dsa", secrets.token_hex(32)                 # M7 §16 item 31: a test key
    config = OrchestratorConfig.from_env({"DSA_DB_URL": url, "DSA_PATHS_VIEW": "container", "DS_AGENTS_HOME": "/srv/dsa",
                                          "DSA_TAG_KEY": key})
    assert config.conninfo == url
    assert config.cas_root == Paths(home=Path("/srv/dsa"), view="container").cas
    assert config.tag_key == bytes.fromhex(key)
    by_pg = OrchestratorConfig.from_env({"PGHOST": "postgres", "DSA_PATHS_VIEW": "container", "DS_AGENTS_HOME": "/srv/dsa",
                                         "DSA_TAG_KEY": key})
    assert by_pg.conninfo == ""                                                 # libpq reads the PG* variables itself


def test_the_cli_exits_2_on_a_config_error_and_names_the_variable(monkeypatch, capsys):
    for name in ("DSA_DB_URL", "PGHOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    assert cli_serve._orchestrator() == 2
    assert "DSA_DB_URL" in capsys.readouterr().err


async def test_a_database_without_the_schema_exits_2(pg_empty_dsn, engines, tmp_path):
    with pytest.raises(OrchestratorExit) as err:
        await serve(OrchestratorConfig(pg_empty_dsn, tmp_path / "cas", tag_key=secrets.token_bytes(32)), program=TestProgram(),
                    blobs=MemoryBlobs(), probes=quiet_probes)
    assert err.value.code == 2


def test_the_cli_exits_with_the_code_of_orchestrator_exit(pg_empty_dsn, engines, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DSA_DB_URL", pg_empty_dsn)                              # no schema: SchemaNotReady before any worker
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    assert cli_serve._orchestrator() == 2
    assert capsys.readouterr().err.startswith("dsa serve orchestrator: ")


# --- the process ----------------------------------------------------------------------------------------------------------------

async def test_a_heartbeat_carries_the_probes_and_counters_and_a_slow_probe_never_delays_a_beat(orch):
    gate, calls = threading.Event(), []

    def slow() -> dict[str, ProbeResult]:
        calls.append(1)
        gate.wait(120)                                                          # held until the test opens it
        return {"argus": ProbeResult(ok=True, ms=3, at="2026-11-05T00:00:00+00:00")}

    try:
        orch.start(probes=slow, interval_s=0.3)
        seen: set = set()

        def beats(rows) -> bool:
            seen.update(at for at, _ in rows)
            return len(seen) >= 4
        await orch.until("SELECT beat_at, detail FROM core.heartbeats WHERE service = 'orchestrator'", (), beats,
                         what="four beats while the first probe is still running")
        assert calls == [1] and not gate.is_set()                               # four beats, the probe never returned
        detail = await orch.heartbeat()
        assert detail["probes"] == {}
        assert set(detail["counters"]) == {"runs_held", "attempts_running", "slots_held", "pump_active"}
        assert detail["counters"]["pump_active"] == 1
        gate.set()
        await orch.until("SELECT detail FROM core.heartbeats WHERE service = 'orchestrator'", (),
                         lambda r: r[0][0]["probes"].get("argus", {}).get("ok") is True, what="the probe results in a beat")
    finally:
        gate.set()                                                              # never leave the probe thread waiting


async def test_sigterm_stops_the_worker_with_the_grace_and_serve_returns(orch, monkeypatch):
    graces: list[float] = []
    original = Worker.stop

    async def stop(self, grace_s):
        graces.append(grace_s)
        await original(self, grace_s)

    monkeypatch.setattr(Worker, "stop", stop)
    before = signal.getsignal(signal.SIGTERM)
    task = orch.start(stop_grace_s=7.0)
    await orch.heartbeat()                                                      # the handlers are installed before any task
    assert threading.current_thread() is threading.main_thread()
    handler = signal.getsignal(signal.SIGTERM)
    assert callable(handler) and handler is not before                          # serve's: raising SIGTERM cannot kill pytest
    signal.raise_signal(signal.SIGTERM)
    assert await asyncio.wait_for(task, 60) is None                             # a clean return: the CLI exits 0
    assert graces == [7.0]
    assert signal.getsignal(signal.SIGTERM) is before                           # put back
    assert orch.died == []


async def test_a_second_pump_waits_on_standby_and_takes_over_when_the_first_stops(orch):
    first = orch.start()
    holder = await orch.pump_holder()
    second = orch.start()
    await orch.until("SELECT count(*) FROM pg_stat_activity WHERE application_name LIKE 'dsa-listen:%%'", (),
                     lambda r: r[0][0] == 2, what="both workers listening")
    assert (await orch.until(PUMP_HOLDER, (), lambda r: len(r) == 1))[0][0] == holder      # the first keeps the lock
    assert not second.done()                                                    # standby: the second runs on
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    await orch.until(PUMP_HOLDER, (), lambda r: len(r) == 1 and r[0][0] != holder, what="the second pump to take the lock")
    result = await orch.applied(await orch.add("start_run", {"text": "after the takeover"}))
    await orch.until("SELECT status FROM core.runs WHERE id = %s", (result["run_id"],), lambda r: r == [("completed",)],
                     what="the run to complete on the second orchestrator")
    assert orch.died == []


async def test_a_lost_pump_lock_exits_70(orch, monkeypatch):
    idle, original = asyncio.Event(), CommandPump._wait

    async def waiting(self):                                                    # the pump is idle once it waits
        idle.set()
        await original(self)

    monkeypatch.setattr(CommandPump, "_wait", waiting)
    task = orch.start(pump_poll_s=30)                                           # idle: the pump's probe finds the lost lock
    holder = await orch.pump_holder()
    await asyncio.wait_for(idle.wait(), 60)                                     # not mid-statement: then it is OperationalError
    await orch.sql("SELECT pg_terminate_backend(%s, 10000)", (holder,))
    with pytest.raises(OrchestratorExit) as err:
        await asyncio.wait_for(task, 60)
    assert err.value.code == 70 and "PumpLockLost" in str(err.value)
    assert orch.died == []


async def test_a_text_start_run_becomes_a_completed_run_with_one_result_card_and_its_event_stream(orch):
    fake = Fake(answer=[ok("A p-value is a tail probability.", grounding={"status": "ok", "count": 3})])
    orch.start(program=IntakeProgram(acomplete=fake))
    await orch.pump_holder()
    result = await orch.applied(await orch.add("start_run", {"text": "what is a p-value?",
                                                             "reply_to": {"chat_id": 42, "message_id": 9}}, key="tg:42:9"))
    run = result["run_id"]
    await orch.until("SELECT status FROM core.runs WHERE id = %s", (run,), lambda r: r == [("completed",)],
                     what="the T0 run to complete")
    kinds = [k for (k,) in await orch.sql("SELECT kind FROM core.events WHERE run_id = %s ORDER BY seq", (run,))]
    stream = ["run.created", "run.claimed", "run.planned", "run.started", "step.started", "step.completed", "run.classified",
              "run.completed"]
    assert [k for k in kinds if k in stream] == stream, kinds
    (ended,) = await orch.sql("SELECT seq FROM core.events WHERE run_id = %s AND kind = 'step.completed'", (run,))
    cards = await orch.sql("SELECT dedupe_key, payload FROM core.outbox WHERE run_id = %s", (run,))
    assert [key for key, _ in cards] == [f"{run}:result:{ended[0]}"]
    payload = cards[0][1]
    assert (payload["chat_id"], payload["reply_to_message_id"]) == (42, 9)
    assert payload["text"] == "A p-value is a tail probability.\n\n— 📚 From your vault (Noetrix, 3 excerpts)"
    assert fake.roles == ["intake.classify", "chat.answer"]
    assert orch.died == []
