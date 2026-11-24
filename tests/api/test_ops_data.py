"""`ops_metrics` (docs/contracts/M8.md section 4.3; M8-2's acceptance): the data behind `GET /api/ops`.

Hermetic: a day count outside 1..90, a float or a bool is a ValueError before any query. `pg` tests: the empty database; window
percentiles equal a type-7 linear interpolation over the window's rows (never a median of daily medians); the cost, check and
latency caps and orders; each banner fires on its fixture and not on its clean twin; the links; no sentinel in the answer; a
failed query raises."""
from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import psycopg
import pytest
from psycopg.types.json import Jsonb

from ds_agents.api import models
from ds_agents.api.models import HealthItem, OpsEtaGate, OpsMetrics, OpsView
from ds_agents.api.routes import ops_data
from ds_agents.db.pool import connect
from tests.api.test_routes_core import Pg, gate_id, run_id
from tests.db.test_views import PLAN, SENT, fill, led, llm

R1 = run_id(1)


@pytest.fixture
def pg(pg_dsn) -> Iterator[Pg]:
    hands = Pg(pg_dsn)
    try:
        yield hands
    finally:
        hands.conn.close()


async def metrics(dsn: str, *, days: int = 7, health=()) -> OpsMetrics:
    conn = await connect(dsn)
    try:
        return await ops_data.ops_metrics(conn, days=days, health=health)
    finally:
        await conn.close()


def mkrun(pg: Pg, n: int = 1, *, age_s: int = 0, status: str = "running", revision: int | None = 1, project: str = "demo") -> str:
    pg.x("INSERT INTO core.projects (id, title, goal) VALUES (%s, 't', 'g') ON CONFLICT DO NOTHING", (project,))
    run = pg.run(n, project, status=status, age_s=age_s)
    if revision is not None:
        pg.x("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
             "VALUES (%s, %s, %s, %s, 'initial', 'approved')", (run, revision, "9" * 64, Jsonb(PLAN)))
        pg.x("UPDATE core.runs SET current_revision = %s WHERE id = %s", (revision, run))
    return run


def interp(values: list[float], q: float) -> float:
    """Type-7 linear interpolation (PostgreSQL's percentile_cont)."""
    xs = sorted(values)
    h = (len(xs) - 1) * q
    lo = int(h)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (h - lo) * (xs[hi] - xs[lo])


def llm_at(pg: Pg, run: str, days: float, **over) -> None:
    pg.event(run, "llm.call", llm(**over), step="s1")
    pg.x("UPDATE core.events SET ts = now() - make_interval(secs => %s) WHERE id = (SELECT max(id) FROM core.events)",
         (days * 86400,))


class NoQuery:
    """A connection that fails on any use: a bad `days` must raise before a query."""

    def __getattr__(self, name):
        raise AssertionError(f"a query ran: {name}")


# --- the argument ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("days", [0, 91, -1, 7.0, True, "7", None])
async def test_a_days_outside_1_to_90_or_not_an_int_is_a_value_error_before_any_query(days):
    with pytest.raises(ValueError):
        await ops_data.ops_metrics(NoQuery(), days=days, health=())


# --- empty ----------------------------------------------------------------------------------------------------------------


@pytest.mark.pg
async def test_an_empty_database_gives_zeros_empty_tuples_and_no_banner(pg_dsn):
    m = await metrics(pg_dsn)
    assert (m.days, m.window_usd, m.month_usd) == (7, 0.0, 0.0)
    for name in ("cost", "latency", "cache", "errors", "degradations", "checks", "gates", "eta", "sandbox", "knowledge",
                 "coverage", "signals", "banners", "links"):
        assert getattr(m, name) == (), name
    assert m.eta_gate == OpsEtaGate(n=0, coverage_80=None, in_band=None)
    assert m.since.tzinfo is not None and m.since < datetime.now(UTC)


# --- window percentiles ---------------------------------------------------------------------------------------------------


@pytest.mark.pg
async def test_llm_latency_percentiles_come_from_the_windows_ok_rows_not_from_daily_medians(pg, pg_dsn):
    run = mkrun(pg)
    pg.attempt(run, "s1")
    ok = [10, 20, 30, 1000, 2000]
    for ms, days in zip(ok, (3.2, 3.1, 3.0, 1.1, 1.0), strict=True):
        llm_at(pg, run, days, latency_ms=ms)
    llm_at(pg, run, 2, ok=False, latency_ms=77777)              # counted as a call, never in the percentiles
    llm_at(pg, run, 10, latency_ms=99999)                       # older than the window
    (row,) = (await metrics(pg_dsn)).latency
    assert (row.role, row.model, row.agent, row.calls, row.ok_calls) == ("worker", "m1x", "analyst", 6, 5)
    assert row.p50_ms == pytest.approx(interp(ok, 0.5)) == 30
    assert row.p95_ms == pytest.approx(interp(ok, 0.95))
    wide = (await metrics(pg_dsn, days=30)).latency[0]
    assert wide.calls == 7


@pytest.mark.pg
async def test_gate_waits_are_the_owner_decided_gates_in_the_window(pg, pg_dsn):
    run = mkrun(pg)
    waits = [10, 20, 30, 100, 200]
    plan = [(w, "owner:1", 3600) for w in waits] + [(5000, "auto:policy", 3600), (9999, "owner:1", 10 * 86400)]
    for n, (wait, by, age) in enumerate(plan, 1):
        pg.gate(n, run, age_s=age)
        pg.x("UPDATE core.gates SET status = 'approved', decided_by = %s, decision = '{}', "
             "decided_at = created_at + make_interval(secs => %s) WHERE id = %s", (by, wait, gate_id(n)))
    pg.gate(20, run)
    (row,) = (await metrics(pg_dsn)).gates
    assert (row.gate_kind, row.opened, row.by_owner, row.automatic, row.open_now) == ("plan", 7, 5, 1, 1)
    assert row.p50_wait_s == pytest.approx(interp(waits, 0.5))
    assert row.p90_wait_s == pytest.approx(interp(waits, 0.9))


@pytest.mark.pg
async def test_sandbox_and_knowledge_percentiles_are_over_the_windows_rows(pg, pg_dsn):
    run = mkrun(pg)
    pg.attempt(run, "s1")
    durations = [100, 200, 300, 4000]
    queued = [5, 7, 9, 11]
    for seq, (ms, q) in enumerate(zip(durations + [88888], queued + [1], strict=True), 1):
        call = pg.call(run, "s1", seq, kind="sandbox", name="sandbox.exec", request="1" * 64, response="2" * 64)
        pg.x("INSERT INTO core.sandbox_executions (call_key, run_id, revision, step_id, attempt, kernel_id, profile, "
             "image_digest, status, duration_ms, queued_ms, cpu_contended, oom_killed, input_bytes, inputs, measured_at) "
             "VALUES (%s, %s, 1, 's1', 1, 'k', 'small', %s, %s, %s, %s, false, false, 0, '[]', "
             "now() - make_interval(days => %s))",
             (call, run, "sha256:" + "d" * 64, "timeout" if ms == 4000 else "ok", ms, q, 10 if ms == 88888 else 1))
    knowledge = [100, 200, 900]
    for seq, (ms, age) in enumerate(zip(knowledge + [50000], (1, 1, 1, 10), strict=True), 10):
        call = pg.call(run, "s1", seq, kind="knowledge", name="noetrix.search", request="1" * 64, response="2" * 64)
        pg.x("UPDATE core.journal SET started_at = now() - make_interval(days => %s), "
             "finished_at = now() - make_interval(days => %s) + make_interval(secs => %s) WHERE call_key = %s",
             (age, age, ms / 1000, call))
    m = await metrics(pg_dsn)
    (s,) = m.sandbox
    assert (s.profile, s.executions, s.oom_kills, s.timeouts) == ("small", 4, 0, 1)
    assert s.p50_ms == pytest.approx(interp(durations, 0.5)) and s.p95_ms == pytest.approx(interp(durations, 0.95))
    assert s.p50_queued_ms == pytest.approx(interp(queued, 0.5))
    (k,) = m.knowledge
    assert (k.tool, k.calls, k.errors) == ("noetrix.search", 3, 0)
    assert k.p50_ms == pytest.approx(interp(knowledge, 0.5)) and k.p95_ms == pytest.approx(interp(knowledge, 0.95))


# --- cost ----------------------------------------------------------------------------------------------------------------------


@pytest.mark.pg
async def test_cost_shows_each_kind_ignores_the_reserve_and_the_window_edge(pg, pg_dsn):
    run = mkrun(pg)
    pg.attempt(run, "s1")
    led(pg, run, "a", "llm_usd", "1.5")
    led(pg, run, "b", "judge_usd", "0.25", estimated=True)
    led(pg, run, "c", "argus_usd", "0.125")
    led(pg, run, "d", "llm_usd", "50", phase="reserve")
    led(pg, run, "e", "llm_usd", "70", day=40)
    m = await metrics(pg_dsn)
    kinds = {c.name: (c.usd, c.estimated) for c in m.cost if c.group == "kind"}
    assert kinds == {"llm_usd": (1.5, False), "judge_usd": (0.25, True), "argus_usd": (0.125, False)}
    assert m.window_usd == m.month_usd == pytest.approx(1.875)
    assert [c.name for c in m.cost if c.group == "kind"] == ["llm_usd", "judge_usd", "argus_usd"]      # largest first
    assert {c.group for c in m.cost} == {"provider", "model", "role", "agent", "kind", "population"}
    assert (await metrics(pg_dsn, days=90)).window_usd == pytest.approx(71.875)


@pytest.mark.pg
async def test_cost_keeps_the_20_largest_of_a_group(pg, pg_dsn):
    run = mkrun(pg)
    for n in range(21):
        led(pg, run, f"m{n}", "llm_usd", str(n + 1), model=f"model_{n:02d}")
    models_ = [c for c in (await metrics(pg_dsn)).cost if c.group == "model"]
    assert len(models_) == 20 and models_[0].name == "model_20" and models_[-1].name == "model_01"


@pytest.mark.pg
async def test_thirty_one_check_ids_give_thirty_and_an_other_entry(pg, pg_dsn):
    run = mkrun(pg)
    for n in range(31):
        pg.event(run, "check.pass", {"check_id": f"c.i{n:02d}"})
    pg.event(run, "check.pass", {"check_id": "c.i00"})
    pg.event(run, "check.fail", {"check_id": "Bad Id"})
    checks = (await metrics(pg_dsn)).checks
    assert len(checks) == 31 and checks[0].check_id == "c.i00" and checks[0].passed == 2
    assert [c.check_id for c in checks[1:5]] == ["c.i01", "c.i02", "c.i03", "c.i04"]
    assert (checks[-1].check_id, checks[-1].passed, checks[-1].failed) == ("other", 1, 1)       # c.i30 and the guarded id


# --- banners --------------------------------------------------------------------------------------------------------------------


@pytest.mark.pg
@pytest.mark.parametrize(("days_ago", "fires"), [(1, True), (10, False)])
async def test_judge_same_family_fires_inside_the_window_only(pg, pg_dsn, days_ago, fires):
    run = mkrun(pg)
    pg.event(run, "service.degraded", {"service": "critic", "reason": "same_family"})
    pg.x("UPDATE core.events SET ts = now() - make_interval(days => %s) WHERE kind = 'service.degraded'", (days_ago,))
    m = await metrics(pg_dsn)
    assert ("judge_same_family" in m.banners) is fires
    assert ("service:critic:same_family" in [d.name for d in m.degradations]) is fires


def predictions(pg: Pg, run: str, n: int, hits: int) -> None:
    pg.x("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource, "
         "started_at, finished_at) SELECT %s, 1, 'g' || i, 1, %s, 'succeeded', 'x', 'batch', now(), now() "
         "FROM generate_series(1, %s) i", (run, "c" * 64, n))
    pg.x("INSERT INTO core.eta_predictions (run_id, revision, step_id, attempt, key, family, population, basis, n, mu, scale, "
         "df, c, p50_s, p80_s, prior_source, outcome, actual_s, pit, settled_at) SELECT %s, 1, 'g' || i, 1, 'k', 'stats.ttest', "
         "'production', 'prior', 0, 4, 0.5, 4, 1, 100, 150, 'default', 'observed', CASE WHEN i <= %s THEN 100 ELSE 200 END, "
         "0.5, now() - i * interval '1 second' FROM generate_series(1, %s) i", (run, hits, n))


@pytest.mark.pg
@pytest.mark.parametrize(("n", "hits", "in_band", "banner"), [(200, 100, False, True), (200, 160, True, False),
                                                               (199, 100, None, False)])
async def test_eta_out_of_band_needs_a_full_recent_window_outside_75_to_85(pg, pg_dsn, n, hits, in_band, banner):
    predictions(pg, mkrun(pg), n, hits)
    m = await metrics(pg_dsn)
    assert m.eta_gate == OpsEtaGate(n=n, coverage_80=hits / n, in_band=in_band)
    assert ("eta_out_of_band" in m.banners) is banner
    (family,) = m.eta
    assert (family.family, family.n, family.coverage_80, family.prior_share) == ("stats.ttest", n, hits / n, 1.0)


@pytest.mark.pg
@pytest.mark.parametrize(("run_age", "eta_age", "revision", "status", "fires"), [
    (360, None, 1, "running", True), (60, None, 1, "running", False), (60, 360, 1, "running", True),
    (60, 30, 1, "running", False), (360, None, None, "running", False), (360, None, 1, "completed", False),
    (360, None, 1, "awaiting_gate", True)])
async def test_eta_service_down_is_a_run_the_service_should_have_computed_and_did_not(pg, pg_dsn, run_age, eta_age, revision,
                                                                                    status, fires):
    run = mkrun(pg, age_s=run_age, revision=revision, status=status)
    if eta_age is not None:
        pg.x("INSERT INTO core.eta_runs (run_id, population, revision, computed_at, seen_seq, method, p50_s, p80_s, basis, n, "
             "owner_wait, seed) VALUES (%s, 'production', 1, now() - make_interval(secs => %s), 0, 'monte_carlo', 1, 2, "
             "'prior', 0, false, 1)", (run, eta_age))
    assert ("eta_service_down" in (await metrics(pg_dsn)).banners) is fires


@pytest.mark.pg
@pytest.mark.parametrize(("status", "age_s", "fires"), [("pending", 7200, True), ("failed", 7200, True), ("pending", 1800, False),
                                                          ("done", 7200, False), ("in_flight", 7200, False)])
async def test_mlflow_backlog_is_a_due_mirror_row_older_than_an_hour(pg, pg_dsn, status, age_s, fires):
    pg.x("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, payload, status, next_attempt_at, created_at) "
         "VALUES ('d1', 'mlflow.mirror', 'L1', 'orchestrator', '{}', %s, now() - interval '1 minute', "
         "now() - make_interval(secs => %s))", (status, age_s))
    assert ("mlflow_backlog" in (await metrics(pg_dsn)).banners) is fires


@pytest.mark.pg
@pytest.mark.parametrize(("counters", "want"), [
    ({"otel_failures_since_ok": 3}, ["tracing_export_failing"]), ({"otel_skipped_policy": 2}, ["tracing_skipped_policy"]),
    ({"otel_failures_since_ok": 1, "otel_skipped_policy": 1}, ["tracing_export_failing", "tracing_skipped_policy"]),
    ({"otel_failures_since_ok": 0, "otel_skipped_policy": 0}, []), ({}, [])])
async def test_the_tracing_banners_read_the_orchestrators_newest_heartbeat(pg, pg_dsn, counters, want):
    pg.x("INSERT INTO core.heartbeats (service, instance, beat_at, detail) VALUES ('orchestrator', 'old', now() - interval "
         "'1 hour', %s)", (Jsonb({"counters": {"otel_failures_since_ok": 9, "otel_skipped_policy": 9}}),))
    pg.x("INSERT INTO core.heartbeats (service, instance, detail) VALUES ('orchestrator', 'new', %s)",
         (Jsonb({"counters": counters}),))
    assert list((await metrics(pg_dsn)).banners) == want


@pytest.mark.pg
async def test_a_tracing_banner_needs_an_orchestrator_heartbeat(pg, pg_dsn):
    pg.x("INSERT INTO core.heartbeats (service, instance, detail) VALUES ('api', 'x', %s)",
         (Jsonb({"counters": {"otel_failures_since_ok": 5}}),))
    assert (await metrics(pg_dsn)).banners == ()


@pytest.mark.pg
async def test_a_link_is_present_while_its_probe_is_up(pg_dsn):
    def item(name: str, state: str) -> HealthItem:
        return HealthItem(name=name, state=state, age_s=1.0)
    up = await metrics(pg_dsn, health=[item("probe:phoenix", "up"), item("probe:mlflow", "up"), item("api", "up")])
    assert [(link.name, link.url) for link in up.links] == [("phoenix", "http://127.0.0.1:6006"),
                                                           ("mlflow", "http://127.0.0.1:5000")]
    down = await metrics(pg_dsn, health=[item("probe:phoenix", "down"), item("probe:mlflow", "absent")])
    assert down.links == () and (await metrics(pg_dsn)).links == ()


# --- the whole answer ----------------------------------------------------------------------------------------------------


@pytest.mark.pg
async def test_a_sentinel_written_everywhere_never_reaches_the_answer_and_it_validates_as_an_ops_view(pg, pg_dsn):
    fill(pg)
    m = await metrics(pg_dsn)
    text = m.model_dump_json()
    assert SENT.lower() not in text.lower() and len(m.cost) > 0 and len(m.signals) > 0
    view = OpsView(at=datetime.now(UTC), health=(), commands_new=0, commands_oldest_s=None, outbox_pending=0, outbox_failed=0,
                   outbox_oldest_s=None, runs_active=0, steps_running=0, metrics=m)
    assert models.OpsView.model_validate_json(view.model_dump_json()) == view


@pytest.mark.pg
async def test_a_failed_query_raises_and_returns_nothing(pg_dsn, monkeypatch):
    monkeypatch.setattr(ops_data, "SQL_SIGNALS", "SELEC nothing")
    conn = await connect(pg_dsn)
    try:
        with pytest.raises(psycopg.Error):
            await ops_data.ops_metrics(conn, days=7, health=())
    finally:
        await conn.close()


@pytest.mark.pg
async def test_the_api_role_can_read_everything_it_needs(pg, pg_dsn):
    fill(pg)
    conn = await connect(pg_dsn)
    try:
        await conn.execute("SET ROLE dsa_api")
        await conn.commit()
        as_api = (await ops_data.ops_metrics(conn, days=7, health=())).model_dump(exclude={"since"})
        assert as_api == (await metrics(pg_dsn)).model_dump(exclude={"since"}) and as_api["window_usd"] > 0
    finally:
        await conn.close()
