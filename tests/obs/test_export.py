"""export_once, serve_exporter and the counters of obs/export.py (docs/contracts/M8.md sections 5.4, 9.6; M8-3, R6-5).

`pg` tests (a throwaway PostgreSQL from the template, tests/conftest.py) with a fake sink; no network."""
import asyncio

import httpx
import pytest

from ds_agents.db.pool import connect, make_pool
from ds_agents.events.append import append_event
from ds_agents.obs import export, ids, tasks

pytestmark = pytest.mark.pg

PHOENIX = "http://phoenix:6006/v1/traces"
REMOTE = "https://collector.example.invalid/v1/traces"
STEP = "analyst.test"


def rid(n: int) -> str:
    return f"run_{n:026d}"


class Sink:
    """Records every batch; `script` holds True, False or an exception per call (True once it runs out)."""

    def __init__(self, endpoint: str = PHOENIX, script=()):
        self.endpoint, self.script, self.calls = endpoint, list(script), []

    def export(self, spans) -> bool:
        self.calls.append(list(spans))
        step = self.script.pop(0) if self.script else True
        if isinstance(step, Exception):
            raise step
        return step


@pytest.fixture(autouse=True)
def counters():
    saved = dict(export.COUNTERS)
    export.COUNTERS.update(dict.fromkeys(export.COUNTERS, 0))
    yield export.COUNTERS
    export.COUNTERS.update(saved)


class Db:
    def __init__(self, dsn, conn, pool):
        self.dsn, self.conn, self.pool = dsn, conn, pool

    async def project(self, project="demo", policy="cloud_ok"):
        await self.conn.execute("INSERT INTO core.projects (id, title, data_policy) VALUES (%s, 'Demo', %s)", (project, policy))

    async def run(self, n, project="demo", policy="cloud_ok"):
        await self.conn.execute(
            "INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
            "VALUES (%s, %s, 'T2', 'running', '{}', 'cli', %s, 'free-proxy')", (rid(n), project, policy))
        await self.conn.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                                "VALUES (%s, 1, %s, '{}', 'initial', 'approved')", (rid(n), "a" * 64))
        return rid(n)

    async def add(self, run, kind, conn=None, **kw):
        return await append_event(conn or self.conn, run, kind, actor="system", **kw)

    async def cursor(self, run):
        row = await (await self.conn.execute("SELECT last_seq FROM core.export_cursors WHERE run_id = %s", (run,))).fetchone()
        return row[0] if row else None

    async def once(self, sink, **kw):
        return await export.export_once(self.pool, sink, **kw)


@pytest.fixture
async def db(pg_dsn):
    conn = await connect(pg_dsn, autocommit=True)
    pool = make_pool(pg_dsn, name="otel-test", min_size=1, max_size=3)
    await pool.open()
    d = Db(pg_dsn, conn, pool)
    await d.project()
    yield d
    await pool.close()
    await conn.close()


async def test_a_rejected_batch_keeps_the_cursor_and_an_accepted_one_moves_it(db):
    run = await db.run(1)
    await db.add(run, "run.completed")
    sink = Sink(script=[False])
    report = await db.once(sink)
    assert report.failed == 1 and await db.cursor(run) is None and len(sink.calls) == 1
    report = await db.once(sink)
    assert report.failed == 0 and report.exported == 1 and await db.cursor(run) == 1


async def test_the_failure_counters(db, counters):
    run = await db.run(1)
    await db.add(run, "run.completed")
    sink = Sink(script=[False, RuntimeError("secret detail"), True])
    assert counters["otel_failures_since_ok"] == 0
    await db.once(sink)
    assert (counters["otel_failures_since_ok"], counters["otel_export_failures"]) == (1, 1)
    report = await db.once(sink)
    assert report.failed == 1 and (counters["otel_failures_since_ok"], counters["otel_export_failures"]) == (2, 2)
    await db.once(sink)
    assert (counters["otel_failures_since_ok"], counters["otel_export_failures"]) == (0, 2)


async def test_a_restart_re_exports_at_most_the_last_batch_with_the_same_ids(db):
    run = await db.run(1)
    await db.add(run, "step.started", step_id=STEP, attempt=1)
    await db.add(run, "step.completed", step_id=STEP, attempt=1, data={"revision": 1, "resource": "batch"})
    await db.add(run, "run.completed")
    sink = Sink(script=[False, True])
    await db.once(sink)
    await db.once(sink)
    assert len(sink.calls) == 2 and sink.calls[0] == sink.calls[1] and [s.name for s in sink.calls[0]] == ["step", "run"]
    await db.once(sink)
    assert len(sink.calls) == 2


async def test_a_local_only_run_is_skipped_for_a_non_local_endpoint_and_exported_to_phoenix(db, counters):
    await db.project("secret", "local_only")
    run = await db.run(1, "secret", "cloud_ok")             # the project's policy is the stricter
    await db.add(run, "run.completed")
    remote = Sink(REMOTE)
    report = await db.once(remote)
    assert not remote.calls and report.skipped_policy == 1 and counters["otel_skipped_policy"] == 1
    assert await db.cursor(run) == 1
    run2 = await db.run(2, "secret", "cloud_ok")
    await db.add(run2, "run.completed")
    local = Sink(PHOENIX)
    report = await db.once(local)
    assert report.exported == 1 and local.calls[0][0].attributes["dsa.data_policy"] == "local_only"


async def test_the_otlp_sink_end_to_end_the_local_rule_meets_the_url_posted_to_and_a_302_keeps_the_cursor(db, counters):
    # R7-2 and 21.10 item 2: OtlpSink.endpoint is the URL httpx posts to, and only a 2xx moves the cursor
    from ds_agents.obs.sink import OtlpSink

    posted = []

    def transport(status):
        def answer(request):
            posted.append(str(request.url))
            return httpx.Response(status, headers={"Location": PHOENIX} if status == 302 else {})
        return httpx.MockTransport(answer)

    await db.project("secret", "local_only")
    secret = await db.run(1, "secret")
    await db.add(secret, "run.completed")
    redirecting = OtlpSink(REMOTE, transport=transport(302))
    report = await db.once(redirecting)
    assert posted == [] and report.skipped_policy == 1 and await db.cursor(secret) == 1      # nothing left the PC
    plain = await db.run(2)
    await db.add(plain, "run.completed")
    report = await db.once(redirecting)
    assert posted == [REMOTE] and report.failed == 1 and await db.cursor(plain) is None       # a 302 is not accepted
    assert counters["otel_failures_since_ok"] == 1
    report = await db.once(OtlpSink(REMOTE, transport=transport(200)))
    assert posted == [REMOTE, REMOTE] and report.exported == 1 and await db.cursor(plain) == 1
    assert counters["otel_failures_since_ok"] == 0


async def test_commit_order(db):
    a, b = await db.run(1), await db.run(2)
    other = await connect(db.dsn)
    try:
        await db.add(a, "run.completed", conn=other)                   # in an open transaction
        await db.add(b, "run.completed")
        sink = Sink()
        await db.once(sink)
        assert [c[0].trace_id for c in sink.calls] == [ids.trace_id(b)]
        await other.commit()
        await db.once(sink)
        assert [c[0].trace_id for c in sink.calls] == [ids.trace_id(b), ids.trace_id(a)]
    finally:
        await other.close()


async def test_the_events_stored_ids_equal_the_exported_spans(db):
    run = await db.run(1)
    await db.add(run, "run.started")
    await db.add(run, "step.started", step_id=STEP, attempt=1)
    await db.add(run, "llm.call", step_id=STEP, attempt=1, data={"latency_ms": 5, "ok": True, "role": "analyst"})
    await db.add(run, "tool.call", step_id=STEP, attempt=1, call_seq=1, data={"tool": "python.run", "level": "L1"})
    await db.add(run, "tool.result", step_id=STEP, attempt=1, call_seq=1, data={"tool": "python.run", "status": "ok"})
    await db.add(run, "step.completed", step_id=STEP, attempt=1, data={"revision": 1, "resource": "batch"})
    await db.add(run, "run.completed")
    sink = Sink()
    await db.once(sink)
    spans = sink.calls[0]
    assert [s.name for s in spans] == ["llm.call", "tool.call", "step", "run"]
    exported = {s.span_id for s in spans}
    rows = await (await db.conn.execute("SELECT trace_id, span_id FROM core.events WHERE run_id = %s", (run,))).fetchall()
    assert len(rows) == 7
    for trace, span in rows:
        assert trace == spans[0].trace_id and span in exported
    assert {s.span_id for s in spans if s.name == "run"} == {
        ids.span_id(run, kind="run.completed", seq=7, step_id=None, attempt=None, call_seq=None)}


async def test_batch_bounds_the_events_read_per_run(db):
    run = await db.run(1)
    for _ in range(5):
        await db.add(run, "run.started")
    sink = Sink()
    cursors = []
    for _ in range(3):
        await db.once(sink, batch=2)
        cursors.append(await db.cursor(run))
    assert cursors == [2, 4, 5]


def test_next_delay_doubles_to_300_and_resets():
    delay, seen = export.OTEL_POLL_S, []
    for _ in range(8):
        delay = export.next_delay(delay, True)
        seen.append(delay)
    assert seen == [10, 20, 40, 80, 160, 300, 300, 300]
    assert export.next_delay(300, False) == export.OTEL_POLL_S == 5


async def until(predicate, timeout: float = 10.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "timed out"
        await asyncio.sleep(0.02)


async def lock_is_free(dsn: str) -> bool:
    conn = await connect(dsn, autocommit=True)
    try:
        got = (await (await conn.execute("SELECT pg_try_advisory_lock(hashtext('dsa:otel'))")).fetchone())[0]
        if got:
            await conn.execute("SELECT pg_advisory_unlock(hashtext('dsa:otel'))")
        return got
    finally:
        await conn.close()


async def test_serve_exporter_holds_the_lock_never_returns_and_ends_cancelled(db, monkeypatch):
    monkeypatch.setattr(export, "OTEL_POLL_S", 0.01)
    run = await db.run(1)
    await db.add(run, "run.completed")
    sink = Sink()
    task = asyncio.create_task(export.serve_exporter(db.pool, sink))
    await until(lambda: len(sink.calls) >= 1)
    assert not task.done() and not await lock_is_free(db.dsn)
    await asyncio.sleep(0.05)
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await until(lambda: True)
    assert await lock_is_free(db.dsn)


async def test_a_pass_that_raises_counts_in_both_counters_and_a_clean_pass_resets_only_the_second(db, monkeypatch, counters):
    monkeypatch.setattr(export, "OTEL_POLL_S", 0.01)
    real, calls = export.export_once, []

    async def flaky(pool, sink, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("bad row")
        return await real(pool, sink, **kw)

    monkeypatch.setattr(export, "export_once", flaky)
    task = asyncio.create_task(export.serve_exporter(db.pool, Sink()))
    await until(lambda: len(calls) >= 2)
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (counters["otel_failures_since_ok"], counters["otel_pass_failures"]) == (0, 1)


async def test_a_raising_pass_leaves_otel_failures_since_ok_up(db, monkeypatch, counters):
    monkeypatch.setattr(export, "OTEL_POLL_S", 0.01)

    async def boom(pool, sink, **kw):
        raise RuntimeError("bad row")

    monkeypatch.setattr(export, "export_once", boom)
    task = asyncio.create_task(export.serve_exporter(db.pool, Sink()))
    await until(lambda: counters["otel_pass_failures"] >= 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert counters["otel_failures_since_ok"] >= 1 and counters["otel_failures_since_ok"] == counters["otel_pass_failures"]


async def test_the_spans_do_not_depend_on_how_the_events_were_cut_into_batches(db):
    run = await db.run(1)
    await db.add(run, "step.started", step_id=STEP, attempt=1)
    await db.add(run, "tool.call", step_id=STEP, attempt=1, call_seq=1, data={"tool": "python.run", "level": "L1"})
    await db.add(run, "step.completed", step_id=STEP, attempt=1, data={"revision": 1, "resource": "batch"})
    await db.add(run, "tool.result", step_id=STEP, attempt=1, call_seq=1, data={"tool": "python.run", "status": "ok"})
    await db.add(run, "run.cancelled", data={"resumable": True})
    await db.add(run, "run.completed")
    runs = {}
    for size in (1, 500):
        await db.conn.execute("DELETE FROM core.export_cursors WHERE run_id = %s", (run,))
        sink = Sink()
        for _ in range(8):
            await db.once(sink, batch=size)
        runs[size] = [s for call in sink.calls for s in call]
    assert runs[1] == runs[500]
    assert len({s.span_id for s in runs[1]}) == len(runs[1]) == 3


def test_m8_counters_carries_the_names_ops_reads():
    from ds_agents.api.routes import ops_data
    counters = tasks.m8_counters()
    assert {"otel_failures_since_ok", "otel_export_failures"} <= counters.keys()
    assert counters is not export.COUNTERS
    for name in ("otel_failures_since_ok", "otel_skipped_policy"):
        assert name in export.COUNTERS and name in ops_data.SQL_TRACING
