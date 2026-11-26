"""W0m-b's acceptance (docs/contracts/M8.md section 11 W0m-b, 21.1 item 3; Revision 9 item 22.1, the A7 ruling).

Hermetic: `serve` runs over a throwaway database (`pg_dsn`) with the fixtures of tests/engine/test_orchestrator.py. The default
program path is taken with `_default_program` and the publisher replaced by fakes, and the three M8 bodies (`run_service`,
`run_exporter`, `run_mirror`) by fakes that record their start and their cancellation, so no M8 body touches the database or
the network. The `DSA_MLFLOW_URL` check needs no database: `serve` refuses before it connects."""
from __future__ import annotations

import asyncio
import secrets
import signal
from types import SimpleNamespace

import pytest

from ds_agents.artifacts import publisher
from ds_agents.engine import orchestrator
from ds_agents.engine.orchestrator import OrchestratorConfig, OrchestratorExit, serve
from ds_agents.engine.substrate_reconciler import Worker
from ds_agents.eta import service
from ds_agents.health import probes as health_probes
from ds_agents.obs import export, tasks
from ds_agents.payloads import ProbeResult
from ds_agents.services import mlflow_mirror
from tests.engine.substrate_child import TestProgram
from tests.engine.test_orchestrator import Orchestrators, engines, registrations_put_back  # noqa: F401 - fixtures

BEFORE = {"noetrix", "argus", "sandboxd", "host_snapshot"}      # TEST_CONFIG's probes without M8's
OK = ProbeResult(ok=True, ms=1, at="2026-11-27T00:00:00+00:00")


class FakeBodies:
    """The M8 bodies as fakes: each records its name when it starts and when it is cancelled."""

    def __init__(self, monkeypatch, *, raises: str | None = None) -> None:
        self.started: list[str] = []
        self.cancelled: list[str] = []
        for module, name in ((service, "run_service"), (export, "run_exporter"), (mlflow_mirror, "run_mirror")):
            monkeypatch.setattr(module, name, self._body(name, raises == name))

    def _body(self, name: str, raises: bool):
        async def body(pool) -> None:
            self.started.append(name)
            if raises:
                raise RuntimeError(f"{name} broke")
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled.append(name)
                raise
        body.__name__ = body.__qualname__ = name
        return body


class FakePublisher:
    def __init__(self, *args, **kwargs) -> None:
        pass

    async def run_once(self) -> int:
        return 0

    async def serve(self, stop) -> None:
        await asyncio.Event().wait()


@pytest.fixture
async def server(pg_dsn, engines, tmp_path):  # noqa: F811 - the imported fixture
    """tests/engine/test_orchestrator.py's `orch`: `serve` tasks cancelled at teardown, the signal handlers put back."""
    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    o = Orchestrators(pg_dsn, tmp_path)
    try:
        yield o
    finally:
        await o.close()
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


@pytest.fixture
def default_program(monkeypatch, tmp_path):
    """`serve(program=None)`: the default path, with a test program and a publisher that waits (the host view has no
    `projects`, so `serve`'s `paths()` gets a temporary one)."""
    real = orchestrator.paths()
    monkeypatch.setattr(orchestrator, "paths", lambda: SimpleNamespace(cookbooks=real.cookbooks, projects=tmp_path / "projects"))
    program = TestProgram(calls=1)
    program.deps = SimpleNamespace(catalogue=SimpleNamespace(tables={}))

    async def built(pool, blobs=None):
        return program
    monkeypatch.setattr(orchestrator, "_default_program", built)
    monkeypatch.setattr(publisher, "Publisher", FakePublisher)
    return monkeypatch


@pytest.fixture
def blank(monkeypatch):
    monkeypatch.delenv("DSA_OTEL_TRACES_URL", raising=False)
    monkeypatch.delenv("DSA_MLFLOW_URL", raising=False)
    monkeypatch.delenv("DS_WEBAPP_PUBLIC_URL", raising=False)
    return monkeypatch


async def until(predicate, what: str, timeout: float = 30) -> None:
    for _ in range(int(timeout / 0.02)):
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def running(name: str) -> int:
    return sum(1 for t in asyncio.all_tasks() if t.get_name() == name and not t.done())


# --- the M8 tasks in serve -----------------------------------------------------------------------------------------------------


async def test_with_both_urls_blank_serve_starts_exactly_one_m8_task_and_a_stop_cancels_it(server, default_program, blank):
    bodies = FakeBodies(blank)
    graces: list[float] = []
    original = Worker.stop

    async def stop(self, grace_s):
        graces.append(grace_s)
        await original(self, grace_s)

    blank.setattr(Worker, "stop", stop)
    task = server.start(program=None, stop_grace_s=7.0)
    await server.heartbeat()
    await until(lambda: bodies.started, "the M8 task to start")
    assert bodies.started == ["run_service"]                                 # 21.1 item 3
    assert running("run_service") == 1 and running("run_exporter") == running("run_mirror") == 0
    signal.raise_signal(signal.SIGTERM)                                       # `stopping` set: a clean stop
    assert await asyncio.wait_for(task, 60) is None
    assert graces == [7.0] and bodies.cancelled == ["run_service"] and server.died == []


async def test_with_both_urls_set_serve_also_starts_the_exporter_and_the_mirror(server, default_program, blank):
    blank.setenv("DSA_OTEL_TRACES_URL", "http://phoenix:6006/v1/traces")
    blank.setenv("DSA_MLFLOW_URL", "http://mlflow:5000")
    bodies = FakeBodies(blank)
    server.start(program=None)
    await until(lambda: len(bodies.started) == 3, "the three M8 tasks to start")
    assert sorted(bodies.started) == ["run_exporter", "run_mirror", "run_service"]


async def test_an_injected_program_starts_no_m8_task(server, blank):
    bodies = FakeBodies(blank)
    server.start()
    detail = await server.heartbeat()
    assert bodies.started == []
    assert set(detail["counters"]) == {"runs_held", "attempts_running", "slots_held", "pump_active"}


async def test_an_m8_task_that_raises_ends_the_process(server, default_program, blank):
    FakeBodies(blank, raises="run_service")
    task = server.start(program=None)
    with pytest.raises(RuntimeError, match="run_service broke"):
        await asyncio.wait_for(task, 60)


async def test_the_heartbeat_carries_the_m8_counters(server, default_program, blank):
    FakeBodies(blank)
    server.start(program=None)
    detail = await server.until("SELECT detail FROM core.heartbeats WHERE service = 'orchestrator'", (),
                              lambda r: bool(r) and "eta_tick_failures" in r[0][0]["counters"], what="a beat with M8 counters")
    counters = detail[0][0]["counters"]
    assert set(tasks.m8_counters()) <= set(counters)
    assert {"runs_held", "attempts_running", "slots_held", "pump_active"} <= set(counters)


# --- probe_all ------------------------------------------------------------------------------------------------------------------


def probe_all_with(monkeypatch, tmp_path) -> dict[str, ProbeResult]:
    import json

    from ds_agents.engines import registry
    from tests.conftest import TEST_CONFIG

    monkeypatch.setattr(orchestrator, "probe_argus", lambda url: OK)
    monkeypatch.setattr(orchestrator, "probe_noetrix", lambda provider: OK)
    monkeypatch.setattr(orchestrator, "probe_provider", lambda provider: OK)
    monkeypatch.setattr(orchestrator, "probe_sandboxd_and_host", lambda url, token: (OK, OK))
    path = tmp_path / "engines.json"
    path.write_text(json.dumps(TEST_CONFIG), encoding="utf-8")
    monkeypatch.setenv("DS_AGENTS_ENGINES_FILE", str(path))
    monkeypatch.setenv("DS_AGENTS_ENGINES_LOCAL_FILE", str(tmp_path / "missing.local.json"))
    loaded = registry.load_config_sync()
    monkeypatch.setattr(registry, "current_config", lambda: loaded)
    return orchestrator.probe_all()


def test_probe_all_with_no_m8_probe_is_unchanged(blank, tmp_path):
    blank.setattr(tasks, "m8_probes", lambda: {})
    assert set(probe_all_with(blank, tmp_path)) == BEFORE


def test_probe_all_merges_the_m8_probes(blank, tmp_path):
    blank.setenv("DSA_MLFLOW_URL", "http://mlflow:5000")
    seen: list[str] = []
    blank.setattr(health_probes, "probe_mlflow", lambda url: seen.append(url) or OK)
    results = probe_all_with(blank, tmp_path)
    assert results["mlflow"] is OK and seen == ["http://mlflow:5000"]
    assert BEFORE <= set(results)


# --- DSA_MLFLOW_URL at start (A7) -------------------------------------------------------------------------------------------


BAD_URLS = ["http://mlflow:5000/?x=1", "ftp://mlflow:5000", "http://u:p@mlflow:5000",
            "http://ｍｌｆｌｏｗ:5000"]                    # the fullwidth host


@pytest.mark.parametrize("url", BAD_URLS)
def test_a_bad_mlflow_url_stops_serve_at_start_with_exit_2(url):
    with pytest.raises(OrchestratorExit) as caught:
        orchestrator._mlflow_url({"DSA_MLFLOW_URL": url})
    message = str(caught.value)
    assert caught.value.code == 2 and "DSA_MLFLOW_URL" in message
    for part in ("u:p", "x=1", "mlflow:5000", "ftp", "ｍｌｆｌｏｗ"):
        assert part not in message
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


@pytest.mark.parametrize(("raw", "want"), [("", ""), ("   ", ""), ("http://mlflow:5000", "http://mlflow:5000"),
                                           (" http://mlflow:5000 ", "http://mlflow:5000")])
def test_an_empty_or_plain_mlflow_url_passes(raw, want):
    assert orchestrator._mlflow_url({"DSA_MLFLOW_URL": raw}) == want
    assert orchestrator._mlflow_url({}) == ""


async def test_serve_refuses_a_bad_mlflow_url_before_it_connects(blank, tmp_path):
    blank.setenv("DSA_MLFLOW_URL", "http://u:p@mlflow:5000")
    config = OrchestratorConfig("host=127.0.0.1 port=1 dbname=none connect_timeout=1", tmp_path / "cas",
                                tag_key=secrets.token_bytes(32))
    with pytest.raises(OrchestratorExit) as caught:
        await asyncio.wait_for(serve(config, program=TestProgram()), 30)        # it never reaches the database
    assert caught.value.code == 2 and "u:p" not in str(caught.value)
