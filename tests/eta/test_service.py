"""The ETA service (docs/contracts/M8.md sections 2.3, 2.4, 2.8; M8-1 acceptance): work time, predict and settle, the order rule,
once-only settling under concurrency, the recompute, the emission rule, run settling, the monthly calibration, the LLM floor and
`run_service`'s lock and cancellation. `pg` tests (a throwaway PostgreSQL from the template, tests/conftest.py); no network."""
import asyncio
import math
from datetime import UTC, datetime, timedelta

import pytest
from psycopg.types.json import Jsonb

from ds_agents.db.pool import connect, make_pool
from ds_agents.eta import montecarlo, service
from ds_agents.eta.models import RunEta, StepEta
from ds_agents.eta.tdist import t_cdf
from ds_agents.plan.ir import Budget, Origin
from tests.engine.test_schedule import mk_plan, mk_step

pytestmark = pytest.mark.pg

T0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
ORIGIN = Origin(cookbook="stats.ttest", version="1.0.0", step="load")
KEY = "stats.ttest.load|-|free-proxy/T2|?"


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def rid(n: int) -> str:
    return f"run_{n:026d}"


def plan_of(run: str, *steps, project: str = "demo"):
    return mk_plan(*steps).model_copy(update={"run_id": run, "project": project})


def one_step_plan(run: str, *, p50: float = 100, project: str = "demo", sid: str = "d.a", **kw):
    return plan_of(run, mk_step(sid, p50=p50, origin=ORIGIN, **kw), project=project)


class DB:
    """Admin-side fixture inserts over an autocommit connection, and the tick connections a test opens."""

    def __init__(self, dsn: str, admin) -> None:
        self.dsn, self.c, self.opened = dsn, admin, []

    async def x(self, sql: str, params=()) -> None:
        await self.c.execute(sql, params)

    async def one(self, sql: str, params=()):
        return await (await self.c.execute(sql, params)).fetchone()

    async def all(self, sql: str, params=()):
        return await (await self.c.execute(sql, params)).fetchall()

    async def conn(self):
        conn = await connect(self.dsn, application_name="dsa-eta-test")
        self.opened.append(conn)
        return conn

    async def tick(self, **kw) -> service.TickReport:
        conn = await self.conn()
        try:
            return await service.tick(conn, **kw)
        finally:
            await conn.close()

    async def run(self, n: int, plan=None, *, status="running", project="demo", tier="T2", revision=1) -> str:
        run = rid(n)
        await self.x("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile, "
                     "current_revision, finished_at) VALUES (%s, %s, %s, %s, '{}', 'cli', 'cloud_ok', 'free-proxy', %s, "
                     "CASE WHEN %s IN ('completed', 'failed', 'cancelled') THEN now() END)",
                     (run, project, tier, status, revision, status))
        plan = plan or one_step_plan(run, project=project)
        await self.x("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                     "VALUES (%s, %s, %s, %s, 'initial', 'approved')",
                     (run, revision, "a" * 64, Jsonb(plan.model_dump(mode="json"))))
        return run

    async def attempt(self, run: str, step: str, attempt: int, status: str, start=None, finish=None, *, started_event=True,
                      ago: float | None = None, revision: int = 1) -> None:
        start_sql = "now() - make_interval(secs => %s)" if ago is not None else "%s"
        await self.x(
            "INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource, "
            f"started_at, finished_at) VALUES (%s, %s, %s, %s, %s, %s, 'x', 'batch', {start_sql}, %s)",
            (run, revision, step, attempt, "c" * 64, status, ago if ago is not None else start, finish))
        if started_event and (start is not None or ago is not None):
            await self.event(run, "step.started", step=step, attempt=attempt, ts=start)

    async def event(self, run: str, kind: str, *, step=None, attempt=None, ts=None, data=None, call_seq=None) -> int:
        seq = (await self.one("SELECT core.append_event(%s, %s, 'system', %s, p_step => %s, p_attempt => %s, p_call_seq => %s)",
                              (run, kind, Jsonb(data or {}), step, attempt, call_seq)))[0]
        if ts is not None:
            await self.x("UPDATE core.events SET ts = %s WHERE run_id = %s AND seq = %s", (ts, run, seq))
        return seq

    async def journal(self, run: str, step: str, attempt: int, call_seq: int, *, epoch: int = 1) -> str:
        key = f"{run[-6:]}{step.replace('.', '')}".encode().hex().ljust(60, "a")[:60] + f"{call_seq:02d}{attempt:02d}"
        await self.x("INSERT INTO core.journal (call_key, run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, "
                     "request_sha256, response_sha256, status, epoch, finished_at) VALUES (%s, %s, 1, %s, %s, %s, 'sandbox', "
                     "'sandbox.exec', 'L1', %s, %s, 'ok', %s, now())",
                     (key, run, step, attempt, call_seq, "1" * 64, "2" * 64, epoch))
        return key

    async def execute(self, run: str, step: str, attempt: int, *, duration_ms: int, queued_ms: int, call_seq: int = 1) -> None:
        key = await self.journal(run, step, attempt, call_seq)
        await self.x("INSERT INTO core.sandbox_executions (call_key, run_id, revision, step_id, attempt, kernel_id, profile, "
                     "image_digest, status, duration_ms, queued_ms, cpu_contended, oom_killed, input_bytes, inputs) VALUES "
                     "(%s, %s, 1, %s, %s, 'k', 'small', %s, 'ok', %s, %s, false, false, 0, '[]')",
                     (key, run, step, attempt, "sha256:" + "d" * 64, duration_ms, queued_ms))

    async def gate(self, n: int, run: str, *, step=None, owner_attempt=None, created=None, decided=None) -> None:
        status = "open" if decided is None else "approved"
        await self.x(
            "INSERT INTO core.gates (id, run_id, revision, step_id, kind, status, payload, payload_sha256, default_action, "
            "decision, decided_by, created_at, decided_at, owner_attempt) "
            "VALUES (%s, %s, 1, %s, 'plan', %s, '{}', %s, 'approve', "
            "%s, %s, coalesce(%s, now()), %s, %s)",
            (f"gate_{n:026d}", run, step, status, "b" * 64, None if decided is None else Jsonb({}),
             None if decided is None else "owner:1", created, decided, owner_attempt))

    async def question(self, n: int, run: str, *, step=None, owner_attempt=None, created=None, answered=None) -> None:
        await self.x(
            "INSERT INTO core.questions (id, batch_id, run_id, step_id, question, status, created_at, answered_at, "
            "owner_attempt) "
            "VALUES (%s, %s, %s, %s, 'q?', %s, coalesce(%s, now()), %s, %s)",
            (f"q_{n:026d}", f"batch_{n}", run, step, "open" if answered is None else "answered", created, answered,
             owner_attempt))

    async def prediction_rows(self):
        return await self.all("SELECT run_id, step_id, attempt, n, mu, outcome, population FROM core.eta_predictions "
                              "ORDER BY run_id, step_id, attempt")


@pytest.fixture
async def db(pg_dsn):
    admin = await connect(pg_dsn, autocommit=True)
    await admin.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo')")
    helper = DB(pg_dsn, admin)
    try:
        yield helper
    finally:
        for conn in helper.opened:
            await conn.close()
        await admin.close()


@pytest.fixture(autouse=True)
def counters(monkeypatch):
    fresh = {"eta_tick_failures": 0, "eta_run_failures": 0, "eta_beyond_support": 0}
    monkeypatch.setattr(service, "COUNTERS", fresh)
    return fresh


def eta_of(p50: float, p80: float | None = None, *, step: str | None = None, basis="prior", owner_wait=False) -> RunEta:
    p80 = p50 + 10 if p80 is None else p80
    return RunEta(method="monte_carlo", p50_s=p50, p80_s=p80, mc_p50_s=p50, mc_p80_s=p80, cp_p50_s=p50, cp_p80_s=p80,
                  step=None if step is None else StepEta(step_id=step, p50_s=p50, p80_s=p80), queue_s=0.0, basis=basis, n=0,
                  owner_wait=owner_wait, seed=1, draws=1000)


# --- work_time (section 2.3) ---------------------------------------------------------------------------------------------------


async def work(db, run, step, attempt=1):
    conn = await db.conn()
    try:
        return await service.work_time(conn, run, 1, step, attempt)
    finally:
        await conn.rollback()


async def test_a_slot_wait_inside_an_owner_wait_is_counted_once(db):
    run = await db.run(1)
    await db.attempt(run, "d.a", 1, "succeeded", at(0), at(1000))
    await db.event(run, "step.queued", step="d.a", attempt=1, ts=at(100))
    await db.event(run, "step.slot_acquired", step="d.a", attempt=1, ts=at(300))
    await db.gate(1, run, step="d.a", owner_attempt=1, created=at(150), decided=at(400))
    wt = await work(db, run, "d.a")
    assert (wt.span_s, wt.waits_s, wt.kernel_queue_s, wt.work_s, wt.excluded) == (1000.0, 300.0, 0.0, 700.0, None)


async def test_a_wait_open_at_the_end_is_clipped_to_the_attempts_end(db):
    run = await db.run(1)
    await db.attempt(run, "d.a", 1, "succeeded", at(0), at(1000))
    await db.event(run, "step.queued", step="d.a", attempt=1, ts=at(900))
    await db.event(run, "sandbox.queued", step="d.a", attempt=1, ts=at(950))
    wt = await work(db, run, "d.a")
    assert (wt.waits_s, wt.work_s) == (100.0, 900.0)


async def test_an_open_question_and_a_wait_that_began_before_the_attempt_are_clipped(db):
    run = await db.run(1)
    await db.attempt(run, "d.a", 1, "succeeded", at(100), at(1100))
    await db.question(1, run, step="d.a", owner_attempt=1, created=at(0), answered=at(200))
    wt = await work(db, run, "d.a")
    assert (wt.waits_s, wt.work_s) == (100.0, 900.0)


async def test_queued_milliseconds_are_subtracted(db):
    run = await db.run(1)
    await db.attempt(run, "d.a", 1, "succeeded", at(0), at(1000))
    await db.execute(run, "d.a", 1, duration_ms=5000, queued_ms=2500)
    wt = await work(db, run, "d.a")
    assert (wt.kernel_queue_s, wt.work_s, wt.excluded) == (2.5, 997.5, None)


async def test_each_exclusion_in_the_contracts_order(db):
    run = await db.run(1)
    cases = {"d.a": "not_succeeded", "d.b": "redriven", "d.c": "redriven", "d.d": "quota_wait", "d.e": "zero_work", "d.f": None}
    await db.attempt(run, "d.a", 1, "failed", at(0), at(100))
    await db.event(run, "call.reissued_uncommitted", step="d.a", attempt=1)
    await db.attempt(run, "d.b", 1, "succeeded", at(0), at(100))
    await db.event(run, "call.reissued_uncommitted", step="d.b", attempt=1)
    await db.event(run, "step.quota_wait", step="d.b", attempt=1)
    await db.attempt(run, "d.c", 1, "degraded", at(0), at(100))
    await db.journal(run, "d.c", 1, 1, epoch=1)
    await db.journal(run, "d.c", 1, 2, epoch=2)
    await db.attempt(run, "d.d", 1, "succeeded", at(0), at(100))
    await db.event(run, "step.quota_wait", step="d.d", attempt=1)
    await db.attempt(run, "d.e", 1, "succeeded", at(50), at(50))
    await db.attempt(run, "d.f", 1, "succeeded", at(0), at(100))
    await db.journal(run, "d.f", 1, 1, epoch=3)
    await db.journal(run, "d.f", 1, 2, epoch=3)
    for step, expected in cases.items():
        assert (await work(db, run, step)).excluded == expected, step


async def test_a_running_attempt_is_never_excluded_and_its_work_is_the_elapsed_time(db):
    run = await db.run(1)
    await db.attempt(run, "d.a", 1, "running", ago=60)
    wt = await work(db, run, "d.a")
    assert wt.excluded is None and 59 < wt.work_s < 120


async def test_a_missing_attempt_and_an_unstarted_one_raise(db):
    run = await db.run(1)
    conn = await db.conn()
    with pytest.raises(LookupError):
        await service.work_time(conn, run, 1, "d.a", 1)
    await db.x("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource) "
               "VALUES (%s, 1, 'd.a', 1, %s, 'ready', 'x', 'batch')", (run, "c" * 64))
    with pytest.raises(ValueError):
        await service.work_time(conn, run, 1, "d.a", 1)


async def test_tick_refuses_an_autocommit_or_busy_connection(db):
    auto = await connect(db.dsn, autocommit=True)
    busy = await db.conn()
    await busy.execute("SELECT 1")
    try:
        with pytest.raises(ValueError):
            await service.tick(auto)
        with pytest.raises(ValueError):
            await service.tick(busy)
    finally:
        await auto.close()


# --- predict and settle (section 2.4) -----------------------------------------------------------------------------------------


async def test_a_started_attempt_gets_one_prediction_and_a_gate_step_none_and_the_key_row_is_created_once(db):
    plan = plan_of(rid(1), mk_step("d.a", p50=100, origin=ORIGIN), mk_step("g.ok", kind="gate", deps=("d.a",)))
    run = await db.run(1, plan)
    await db.attempt(run, "d.a", 1, "running", ago=5)
    await db.attempt(run, "g.ok", 1, "waiting_gate", ago=2)
    report = await db.tick()
    assert report.predicted == 1
    rows = await db.prediction_rows()
    assert [(r[1], r[3], r[5], r[6]) for r in rows] == [("d.a", 0, None, "production")]
    stats = await db.one("SELECT n, prior, kappa, alpha FROM core.step_stats WHERE key = %s", (KEY,))
    assert stats[0] == 0 and stats[1] == {"p50_s": 100.0, "p80_s": 100.0, "source": "cookbook"} and stats[2:] == (2.0, 2.0)
    run2 = await db.run(2, one_step_plan(rid(2), p50=900))
    await db.attempt(run2, "d.a", 1, "running", ago=5)
    await db.tick()
    assert (await db.one("SELECT prior FROM core.step_stats WHERE key = %s", (KEY,)))[0]["p50_s"] == 100.0
    assert (await db.one("SELECT count(*) FROM core.eta_predictions"))[0] == 2
    assert (await db.one("SELECT count(*) FROM core.eta_predictions WHERE step_id = 'g.ok'"))[0] == 0


async def test_the_population_follows_the_project(db):
    await db.x("INSERT INTO core.projects (id, title) VALUES ('bench-x', 'B')")
    run_bench = await db.run(1, one_step_plan(rid(1), project="bench-x"), project="bench-x")
    run_prod = await db.run(2, one_step_plan(rid(2), project="demo"))
    for run in (run_bench, run_prod):
        await db.attempt(run, "d.a", 1, "succeeded", at(0), at(100))
    await db.tick()
    rows = {r[0]: r[6] for r in await db.prediction_rows()}
    assert rows == {run_bench: "bench", run_prod: "production"}
    assert (await db.one("SELECT n FROM core.step_stats WHERE key = %s", (KEY,)))[0] == 2      # a bench run counts too


async def test_an_observed_attempt_updates_the_posterior_once(db):
    run = await db.run(1)
    await db.attempt(run, "d.a", 1, "succeeded", at(0), at(120))
    await db.execute(run, "d.a", 1, duration_ms=60000, queued_ms=0)
    report = await db.tick()
    assert (report.predicted, report.settled) == (1, 1)
    row = await db.one("SELECT outcome, actual_s, pit, mu, scale, df, p80_s FROM core.eta_predictions")
    assert row[0] == "observed" and row[1] == 120.0
    assert row[2] == pytest.approx(t_cdf((math.log(120) - row[3]) / row[4], row[5]), abs=1e-12)
    stats = await db.one("SELECT n, mu, kappa, alpha, beta, recent_s, recent_kernel_share, p80_total, p80_hits "
                         "FROM core.step_stats WHERE key = %s", (KEY,))
    beta0 = 0.25**2
    x, m0 = math.log(120), math.log(100)
    assert stats[0] == 1 and stats[2] == 3.0 and stats[3] == 2.5
    assert stats[1] == pytest.approx((2 * m0 + x) / 3, rel=1e-11)
    assert stats[4] == pytest.approx(beta0 + 2 * (x - m0) ** 2 / 6, rel=1e-11)
    assert stats[5] == [120.0] and stats[6] == [0.5] and stats[7] == 1 and stats[8] == (1 if 120 <= row[6] else 0)
    again = await db.tick()
    assert (again.predicted, again.settled) == (0, 0)
    assert (await db.one("SELECT n FROM core.step_stats WHERE key = %s", (KEY,)))[0] == 1


async def test_an_excluded_attempt_leaves_step_stats_untouched(db):
    run = await db.run(1)
    await db.attempt(run, "d.a", 1, "failed", at(0), at(120))
    report = await db.tick()
    assert (report.predicted, report.settled) == (1, 1)
    row = await db.one("SELECT outcome, excluded_reason, actual_s, pit FROM core.eta_predictions")
    assert row == ("excluded", "not_succeeded", None, None)
    stats = await db.one("SELECT n, p80_total, recent_s FROM core.step_stats WHERE key = %s", (KEY,))
    assert stats == (0, 0, [])


async def test_two_ticks_settling_one_attempt_update_step_stats_once(db):
    run = await db.run(1)
    await db.attempt(run, "d.a", 1, "succeeded", at(0), at(120))
    reports = await asyncio.gather(db.tick(), db.tick())
    assert sum(r.settled for r in reports) == 1
    assert (await db.one("SELECT n, p80_total FROM core.step_stats WHERE key = %s", (KEY,))) == (1, 1)


async def test_an_attempt_is_predicted_only_from_observations_that_ended_before_it_started(db):
    run_a, run_b, run_c = [await db.run(i) for i in (1, 2, 3)]
    await db.attempt(run_a, "d.a", 1, "succeeded", at(0), at(200))
    await db.attempt(run_b, "d.a", 1, "running", at(100))
    await db.attempt(run_c, "d.a", 1, "succeeded", at(300), at(400))
    await db.tick()
    n = {r[0]: r[3] for r in await db.prediction_rows()}
    assert (n[run_a], n[run_b], n[run_c]) == (0, 0, 1)


async def snapshot(db):
    rows = await db.all("SELECT run_id, n, round(mu::numeric, 9), outcome, round(coalesce(pit, 0)::numeric, 9) "
                        "FROM core.eta_predictions ORDER BY run_id")
    stats = await db.all("SELECT key, n, round(mu::numeric, 9), round(beta::numeric, 9), recent_s FROM core.step_stats")
    return rows, stats


async def test_history_in_batches_equals_history_in_one(db):
    for i in range(1, 6):
        run = await db.run(i, status="completed")
        await db.attempt(run, "d.a", 1, "succeeded", at(i * 1000), at(i * 1000 + 50 + 20 * i))
    await db.tick(now_limit=2)
    small = await snapshot(db)
    assert [r[1] for r in small[0]] == [0, 1, 2, 3, 4]
    await db.x("DELETE FROM core.eta_predictions")
    await db.x("DELETE FROM core.step_stats")
    await db.tick(now_limit=500)
    assert await snapshot(db) == small


# --- recompute and emission (sections 2.6, 2.8) ------------------------------------------------------------------------------


async def test_a_run_with_no_started_step_has_a_row_and_no_first_estimate_then_the_first_estimate_is_set_once(db):
    run = await db.run(1)
    report = await db.tick()
    assert report.computed == 1
    row = await db.one("SELECT first_at, first_mc_p50_s, basis, n, owner_wait, revision FROM core.eta_runs "
                       "WHERE run_id = %s", (run,))
    assert row == (None, None, "prior", 0, False, 1)
    await db.attempt(run, "d.a", 1, "running", ago=5)
    await db.event(run, "run.started")
    await db.tick()
    first = await db.one("SELECT first_at, first_revision, first_mc_p50_s, first_mc_p80_s, first_cp_p50_s, first_basis "
                         "FROM core.eta_runs WHERE run_id = %s", (run,))
    started = (await db.one("SELECT started_at FROM core.step_attempts WHERE run_id = %s", (run,)))[0]
    assert first[0] == started and first[1] == 1 and None not in first and first[5] == "prior"
    await db.x("UPDATE core.eta_runs SET computed_at = now() - interval '5 minutes' WHERE run_id = %s", (run,))
    assert (await db.tick()).computed == 1
    assert await db.one("SELECT first_at, first_revision, first_mc_p50_s, first_mc_p80_s, first_cp_p50_s, first_basis "
                        "FROM core.eta_runs WHERE run_id = %s", (run,)) == first


async def test_an_open_gate_or_question_makes_owner_wait_true(db):
    run = await db.run(1)
    await db.gate(1, run)
    await db.tick()
    assert (await db.one("SELECT owner_wait FROM core.eta_runs WHERE run_id = %s", (run,)))[0] is True
    run2 = await db.run(2)
    await db.question(2, run2)
    await db.tick()
    assert (await db.one("SELECT owner_wait FROM core.eta_runs WHERE run_id = %s", (run2,)))[0] is True


async def force(db, run):
    await db.x("UPDATE core.eta_runs SET computed_at = now() - interval '5 minutes' WHERE run_id = %s", (run,))


async def test_eta_updated_is_emitted_on_the_first_computation_and_a_ten_percent_and_thirty_second_move(db, monkeypatch):
    values = iter([600, 630, 700, 100, 115])
    monkeypatch.setattr(montecarlo, "simulate", lambda sim, *, method: eta_of(next(values)))
    run = await db.run(1)
    emitted = []
    for _ in range(5):
        report = await db.tick()
        emitted.append((report.computed, report.emitted))
        await force(db, run)
    assert emitted == [(1, 1), (1, 0), (1, 1), (1, 1), (1, 0)]
    rows = await db.all("SELECT data FROM core.events WHERE run_id = %s AND kind = 'eta.updated' ORDER BY seq", (run,))
    assert [r[0]["p50_s"] for r in rows] == [600, 700, 100]
    event = rows[0][0]
    assert event["revision"] == 1 and event["basis"] == "prior" and event["draws"] == 1000
    assert (await db.one("SELECT actor, summary FROM core.events WHERE kind = 'eta.updated' ORDER BY seq LIMIT 1")) == (
        "service:eta", "ETA ~10 min (prior)")


async def test_the_services_own_event_never_triggers_a_recompute(db, monkeypatch):
    monkeypatch.setattr(montecarlo, "simulate", lambda sim, *, method: eta_of(600))
    run = await db.run(1)
    assert (await db.tick()).emitted == 1
    again = await db.tick()
    assert (again.computed, again.emitted) == (0, 0)
    row = await db.one("SELECT emitted_seq, seen_seq FROM core.eta_runs WHERE run_id = %s", (run,))
    assert row[0] == row[1] == (await db.one("SELECT last_seq FROM core.runs WHERE id = %s", (run,)))[0]
    await db.event(run, "step.progress")
    assert (await db.tick()).computed == 1


async def test_a_change_of_step_basis_or_owner_wait_emits_even_when_the_time_is_equal(db, monkeypatch):
    values = iter([eta_of(600, step="d.a"), eta_of(600, step="d.b"), eta_of(600, step="d.b", basis="history"),
                   eta_of(600, step="d.b", basis="history", owner_wait=True),
                   eta_of(600, step="d.b", basis="history", owner_wait=True)])
    monkeypatch.setattr(montecarlo, "simulate", lambda sim, *, method: next(values))
    run = await db.run(1)
    emitted = []
    for _ in range(5):
        emitted.append((await db.tick()).emitted)
        await force(db, run)
    assert emitted == [1, 1, 1, 1, 0]


async def test_a_run_whose_recompute_raises_leaves_the_others_written(db, monkeypatch, counters):
    bad, good = rid(1), rid(2)

    def simulate(sim, *, method):
        if sim.run_id == bad:
            raise RuntimeError("boom")
        return eta_of(100)

    monkeypatch.setattr(montecarlo, "simulate", simulate)
    await db.run(1)
    await db.run(2)
    report = await db.tick()
    assert report.computed == 1 and counters["eta_run_failures"] == 1
    assert [r[0] for r in await db.all("SELECT run_id FROM core.eta_runs")] == [good]


async def test_a_bad_method_setting_raises(db):
    await db.run(1)
    await db.x("UPDATE core.settings SET value = '\"nope\"'::jsonb WHERE key = 'eta.method'")
    with pytest.raises(ValueError):
        await db.tick()


async def test_the_method_setting_picks_the_shown_pair(db):
    run = await db.run(1)
    await db.x("UPDATE core.settings SET value = '\"critical_path\"'::jsonb WHERE key = 'eta.method'")
    await db.tick()
    row = await db.one("SELECT method, p50_s, p80_s FROM core.eta_runs WHERE run_id = %s", (run,))
    assert row[0] == "critical_path" and row[1] > 0 and row[2] >= row[1]


# --- settling runs, calibration ------------------------------------------------------------------------------------------------


async def seed_eta_run(db, run: str, *, first_at, outcome=None) -> None:
    await db.x(
        "INSERT INTO core.eta_runs (run_id, population, first_at, first_revision, first_mc_p50_s, first_mc_p80_s, "
        "first_cp_p50_s, first_cp_p80_s, first_basis, revision, seen_seq, method, p50_s, p80_s, basis, n, owner_wait, seed) "
        "VALUES "
        "(%s, 'production', %s, 1, 10, 20, 10, 20, 'prior', 1, 0, 'monte_carlo', 10, 20, 'prior', 0, false, 1)", (run, first_at))


async def test_a_completed_run_is_settled_less_its_owner_waits_and_a_failed_run_is_excluded(db):
    done, failed = await db.run(1, status="completed"), await db.run(2, status="failed")
    finished = (await db.one("SELECT finished_at FROM core.runs WHERE id = %s", (done,)))[0]
    first = finished - timedelta(seconds=1000)
    await seed_eta_run(db, done, first_at=first)
    await seed_eta_run(db, failed, first_at=first)
    await db.gate(1, done, created=first + timedelta(seconds=100), decided=first + timedelta(seconds=400))
    await db.question(1, done, created=first + timedelta(seconds=350), answered=first + timedelta(seconds=500))
    await db.gate(2, done, created=first - timedelta(seconds=300), decided=first + timedelta(seconds=50))
    await db.tick()
    rows = dict(await db.all("SELECT run_id, run_outcome FROM core.eta_runs"))
    assert rows == {done: "observed", failed: "excluded"}
    assert (await db.one("SELECT actual_s FROM core.eta_runs WHERE run_id = %s", (done,)))[0] == pytest.approx(550.0, abs=1e-6)
    assert (await db.one("SELECT actual_s FROM core.eta_runs WHERE run_id = %s", (failed,)))[0] is None


async def add_observed(db, run: str, first: int, count: int, hits: int, *, family="stats.ttest", population="production") -> None:
    for i in range(count):
        step = f"d.s{first + i}"
        await db.attempt(run, step, 1, "succeeded", at(0), at(10), started_event=False)
        await db.x(
            "INSERT INTO core.eta_predictions (run_id, revision, step_id, attempt, key, family, population, basis, n, mu, "
            "scale, df, c, p50_s, p80_s, prior_source, outcome, actual_s, pit, settled_at) "
            "VALUES (%s, 1, %s, 1, 'k', %s, %s, 'prior', 0, 4, "
            "0.5, 4, 1, 100, 150, 'default', 'observed', %s, 0.5, now())",
            (run, step, family, population, 100.0 if i < hits else 200.0))


async def test_the_monthly_calibration_adjusts_c_once_and_ignores_bench_rows(db):
    run = await db.run(1, status="completed")
    await add_observed(db, run, 0, 20, 11)                                       # 11 hits of 20: Wilson upper 0.742 < 0.80
    await add_observed(db, run, 100, 20, 20, population="bench")                 # counted, 31 of 40 would hold 0.80
    await add_observed(db, run, 200, 25, 25, family="other.fam", population="bench")
    await db.tick()
    row = await db.one("SELECT c, window_n, coverage_80, adjusted_for FROM core.eta_calibration WHERE family = 'stats.ttest'")
    month = (await db.one("SELECT date_trunc('month', now() AT TIME ZONE 'UTC')::date"))[0]
    assert row == pytest.approx((1.1, 20, 0.55, month)) or row == (1.1, 20, 0.55, month)
    assert (await db.one("SELECT count(*) FROM core.eta_calibration WHERE family = 'other.fam'"))[0] == 0
    await add_observed(db, run, 300, 20, 20)
    await db.tick()
    assert (await db.one("SELECT c, window_n FROM core.eta_calibration WHERE family = 'stats.ttest'")) == (1.1, 20)



async def test_two_services_never_double_a_monthly_calibration_step(db):
    run = await db.run(1, status="completed")
    await add_observed(db, run, 0, 20, 11)                                       # 11 of 20: c steps up from 1.0 to 1.1
    await db.x("INSERT INTO core.eta_calibration (family, c, window_n, coverage_80, adjusted_for, updated_at) "
               "VALUES ('stats.ttest', 1.0, 20, 0.5, date_trunc('month', now() AT TIME ZONE 'UTC')::date - 5, now())")
    holder = await db.conn()
    await holder.execute("SELECT pg_advisory_xact_lock(hashtext('dsa:eta:calibrate'))")      # the other service is mid-step
    task = asyncio.create_task(service._calibrate(await db.conn()))
    await asyncio.sleep(0.5)
    assert not task.done()
    await holder.execute("UPDATE core.eta_calibration SET c = 1.1, "
                         "adjusted_for = date_trunc('month', now() AT TIME ZONE 'UTC')::date WHERE family = 'stats.ttest'")
    await holder.commit()
    await asyncio.wait_for(task, 10)
    assert (await db.one("SELECT c FROM core.eta_calibration WHERE family = 'stats.ttest'"))[0] == 1.1


# --- a step past its estimate is a named degradation (R6-1) ----------------------------------------------------------


def beyond_below(limit: float):
    """A `truncate` that is beyond support (None) for a step that has run for less than `limit` seconds."""
    return lambda pred, elapsed: None if elapsed < limit else object()


async def degradations_of(db, run: str):
    return await db.all("SELECT actor, level, step_id, attempt, data FROM core.events "
                        "WHERE run_id = %s AND kind = 'service.degraded' ORDER BY seq", (run,))


async def test_a_step_beyond_support_appends_one_named_degradation_on_its_run(db, monkeypatch):
    monkeypatch.setattr(montecarlo, "truncate", beyond_below(100))
    monkeypatch.setattr(montecarlo, "simulate", lambda sim, *, method: eta_of(600))
    run, twin = await db.run(1), await db.run(2)
    await db.attempt(run, "d.a", 1, "running", ago=5)
    await db.attempt(twin, "d.a", 1, "running", ago=500)                         # truncate is not None for the twin
    await db.tick()
    assert await degradations_of(db, twin) == []
    assert await degradations_of(db, run) == [("service:eta", "warn", "d.a", 1, {
        "service": "eta", "reason": "eta_beyond_support", "detail": None, "path": None})]  # M4b Rev 28: path dumped
    report = await db.tick()
    assert report.computed == 0
    assert len(await degradations_of(db, run)) == 1
    assert (await db.one("SELECT seen_seq = (SELECT last_seq FROM core.runs WHERE id = %s) FROM core.eta_runs WHERE run_id = %s",
                         (run, run)))[0]
    await db.x("UPDATE core.step_attempts SET status = 'failed', finished_at = now() WHERE run_id = %s", (run,))
    await db.attempt(run, "d.a", 2, "running", ago=5)
    await db.tick()
    assert [(r[2], r[3]) for r in await degradations_of(db, run)] == [("d.a", 1), ("d.a", 2)]


async def test_a_degradation_lost_with_a_failed_recompute_is_appended_at_the_next_tick(db, monkeypatch, counters):
    monkeypatch.setattr(montecarlo, "truncate", beyond_below(100))
    calls = []

    def simulate(sim, *, method):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return eta_of(600)

    monkeypatch.setattr(montecarlo, "simulate", simulate)
    run = await db.run(1)
    await db.attempt(run, "d.a", 1, "running", ago=5)
    await db.tick()
    assert counters["eta_run_failures"] == 1 and await degradations_of(db, run) == []
    await db.tick()
    assert len(await degradations_of(db, run)) == 1


# --- the LLM floor --------------------------------------------------------------------------------


async def llm_calls(db, run: str, count: int) -> None:
    for _ in range(count):
        await db.event(run, "llm.call", data={"profile": "free-proxy", "ok": True, "latency_ms": 1000, "prompt_tokens": 100,
                                              "completion_tokens": 100})
    await db.event(run, "llm.call", data={"profile": "free-proxy", "ok": True, "blob": "stub"})       # an offloaded stub: skipped
    await db.event(run, "llm.call", data={"profile": "other", "ok": True, "latency_ms": 1, "prompt_tokens": 1,
                                          "completion_tokens": 1})


def llm_plan(run: str):
    step = mk_step("d.a", kind="agent_task", origin=ORIGIN).model_copy(update={"agent": "analyst",
                                                                            "budget": Budget(usd=1, tokens=60000, wall_s=0)})
    return plan_of(run, step)


@pytest.mark.parametrize(("calls", "floor"), [(20, 300.0), (19, None)])
async def test_the_llm_floor_needs_twenty_qualifying_calls(db, calls, floor):
    run = await db.run(1, llm_plan(rid(1)))
    await llm_calls(db, run, calls)
    await db.attempt(run, "d.a", 1, "running", ago=5)
    await db.tick()
    row = await db.one("SELECT llm_floor_s, p50_s, basis FROM core.eta_predictions")
    assert row[0] == floor
    assert (row[1] == pytest.approx(300.0, rel=1e-9)) if floor else (row[1] == pytest.approx(120.0, rel=1e-9))
    assert row[2] == "prior"


def test_tokens_per_s_is_the_median_and_needs_twenty_pairs():
    assert service._tokens_per_s([(200.0, 1000.0)] * 19) is None
    pairs = [(200.0, 1000.0)] * 10 + [(400.0, 1000.0)] * 10 + [(0.0, 5.0), (5.0, 0.0)]
    assert service._tokens_per_s(pairs) == 300.0


# --- run_service ----------------------------------------------------------------------------------


async def until(predicate, timeout: float = 10.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "timed out"
        await asyncio.sleep(0.02)


async def lock_is_free(dsn: str) -> bool:
    conn = await connect(dsn, autocommit=True)
    try:
        got = (await (await conn.execute("SELECT pg_try_advisory_lock(hashtext('dsa:eta'))")).fetchone())[0]
        if got:
            await conn.execute("SELECT pg_advisory_unlock(hashtext('dsa:eta'))")
        return got
    finally:
        await conn.close()


@pytest.fixture
async def pools(pg_dsn):
    made = []

    async def make(name):
        pool = make_pool(pg_dsn, name=name, min_size=1, max_size=2)
        await pool.open()
        made.append(pool)
        return pool

    yield make
    for pool in made:
        await pool.close()


async def test_run_service_holds_the_lock_never_returns_and_ends_cancelled(pg_dsn, pools, monkeypatch):
    calls = []

    async def fake_tick(conn, **kw):
        calls.append(1)

    monkeypatch.setattr(service, "tick", fake_tick)
    monkeypatch.setattr(service, "POLL_S", 0.01)
    task = asyncio.create_task(service.run_service(await pools("dsa-eta-test")))
    await until(lambda: len(calls) >= 2)
    assert not task.done() and not await lock_is_free(pg_dsn)
    await asyncio.sleep(0.05)
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()
    await until(lambda: True)
    assert await lock_is_free(pg_dsn)


async def test_a_second_instance_waits_for_the_lock_and_ticks_after_the_first_is_cancelled(pg_dsn, pools, monkeypatch):
    seen: list[str] = []

    async def fake_tick(conn, **kw):
        seen.append(conn.info.parameter_status("application_name"))

    monkeypatch.setattr(service, "tick", fake_tick)
    monkeypatch.setattr(service, "POLL_S", 0.01)
    monkeypatch.setattr(service, "LOCK_RETRY_S", 0.05)
    first = asyncio.create_task(service.run_service(await pools("dsa-eta-one")))
    await until(lambda: "dsa-eta-one" in seen)
    second = asyncio.create_task(service.run_service(await pools("dsa-eta-two")))
    await asyncio.sleep(0.4)
    assert "dsa-eta-two" not in seen and not second.done()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    await until(lambda: "dsa-eta-two" in seen)
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second


async def test_a_failing_tick_is_counted_and_retried(pools, monkeypatch, counters):
    calls = []

    async def flaky(conn, **kw):
        calls.append(1)
        if len(calls) <= 2:
            raise RuntimeError("secret detail that must not be logged")

    monkeypatch.setattr(service, "tick", flaky)
    monkeypatch.setattr(service, "POLL_S", 0.01)
    task = asyncio.create_task(service.run_service(await pools("dsa-eta-test")))
    await until(lambda: len(calls) >= 4)
    assert counters["eta_tick_failures"] == 2 and not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_one_runs_event_append_is_not_blocked_while_another_run_simulates(db, monkeypatch):
    import threading
    import time
    first, second = await db.run(1), await db.run(2)
    second_started = threading.Event()

    def simulate(sim, *, method):
        if sim.run_id == second:
            second_started.set()
            time.sleep(1.5)
        return eta_of(100)

    monkeypatch.setattr(montecarlo, "simulate", simulate)
    ticking = asyncio.create_task(db.tick())
    await until(second_started.is_set)
    other = await connect(db.dsn, autocommit=True)
    try:
        await other.execute("SET lock_timeout = '300ms'")
        await other.execute("SELECT core.append_event(%s, 'step.progress', 'system', '{}')", (first,))
    finally:
        await other.close()
    assert (await ticking).computed == 2


async def test_a_killed_lock_session_is_noticed_and_the_lock_is_taken_again(pg_dsn, pools, monkeypatch):
    calls = []

    async def fake_tick(conn, **kw):
        calls.append(1)

    monkeypatch.setattr(service, "tick", fake_tick)
    monkeypatch.setattr(service, "POLL_S", 0.01)
    monkeypatch.setattr(service, "LOCK_RETRY_S", 0.05)
    task = asyncio.create_task(service.run_service(await pools("dsa-eta-test")))
    admin = await connect(pg_dsn, autocommit=True)
    sql = "SELECT pid FROM pg_stat_activity WHERE application_name = 'dsa-eta'"
    try:
        await until(lambda: len(calls) >= 2)
        (old,) = (await (await admin.execute(sql)).fetchone())
        await admin.execute("SELECT pg_terminate_backend(%s)", (old,))
        deadline = asyncio.get_running_loop().time() + 10.0
        while True:
            row = await (await admin.execute(sql)).fetchone()
            if row is not None and row[0] != old:
                break
            assert asyncio.get_running_loop().time() < deadline, "the service never took the lock again"
            await asyncio.sleep(0.05)
        assert not task.done() and not await lock_is_free(pg_dsn)
    finally:
        await admin.close()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
