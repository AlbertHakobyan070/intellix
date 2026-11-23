"""Migration 0081's views (docs/contracts/M8.md section 4.1; M8-2's acceptance): the 17 plain views Ops reads.

`pg` tests. An empty database gives no rows (but `v_eta_recent`'s one aggregate row); a fixture holding every kind the views
read fills each of them; no view shows a sentinel written into every free-text, payload, session or settings column (M8-D19);
each guard shows `other`; `dsa_api` and `dsa_orchestrator` read every view and `dsa_gateway` none; the population follows the
project. `fill` is shared with tests/api/test_ops_data.py."""
from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest
from psycopg.types.json import Jsonb

from tests.api.test_routes_core import Pg, key, plan_gate, run_id

VIEWS = ("v_step_agents", "v_llm_calls", "v_latency", "v_cost_daily", "v_cache_ratio", "v_errors", "v_degradations", "v_checks",
         "v_gate_waits", "v_gates", "v_eta_coverage", "v_eta_recent", "v_eta_runs", "v_sandbox", "v_knowledge_calls",
         "v_knowledge_coverage", "v_ds_signals")
SENT = "ZQSENTINEL"
PLAN = {"steps": [{"id": "s1", "agent": "analyst", "kind": "python", "origin": {"cookbook": "stats.ttest"}},
                  {"id": "s2", "kind": "python"}]}


@pytest.fixture
def pg(pg_dsn) -> Iterator[Pg]:
    hands = Pg(pg_dsn)
    try:
        yield hands
    finally:
        hands.conn.close()


def llm(**over) -> dict:
    data = {"role": "worker", "tier": "T2", "profile": "free-proxy", "provider": "p1", "requested_model": "m1",
            "served_model": "m1x", "ok": True, "latency_ms": 100, "prompt_tokens": 10, "completion_tokens": 5,
            "reasoning_tokens": 0, "cache_read_tokens": 4, "cache_write_tokens": 2, "usd": "0.01"}
    return data | over


def led(pg: Pg, run: str, call: str, kind: str, qty: str, *, phase: str = "commit", step: str | None = "s1",
        provider: str = "p1", model: str = "m1", role: str = "worker", estimated: bool = False, day: int = 0) -> None:
    pg.x("INSERT INTO core.ledger (ts, run_id, step_id, call_key, kind, phase, qty, estimated, provider, model, role) "
         "VALUES (now() - %s * interval '1 day', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
         (day, run, step, key(call), kind, phase, qty, estimated, provider, model, role))


def fill(pg: Pg) -> None:
    """One production run (1), one `bench-redacted` run (2) and one `benchmarks` run (3), with every kind the views read; a
    sentinel in every free-text place."""
    pg.project("demo")
    pg.project("bench-redacted")
    pg.project("benchmarks")
    for n, project in ((1, "demo"), (2, "bench-redacted"), (3, "benchmarks")):
        pg.run(n, project, status="running")
        pg.x("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status, approved_by, locked_at) "
             "VALUES (%s, 1, %s, %s, 'initial', 'approved', 'owner:1', now())", (run_id(n), "9" * 64, Jsonb(PLAN)))
        pg.x("UPDATE core.runs SET current_revision = 1, request = %s WHERE id = %s",
             (Jsonb({"text": SENT, "actor": "owner:1"}), run_id(n)))
    r1, r2 = run_id(1), run_id(2)
    # attempts: ok, failed, degraded (a clean name and free text)
    pg.attempt(r1, "s1", status="succeeded")
    pg.attempt(r1, "s2", status="failed", error={"failure": "timeout", "message": SENT})
    pg.attempt(r1, "s3", status="degraded", degradation="low_n")
    pg.attempt(r1, "s4", status="degraded", degradation="Free text")
    pg.attempt(r1, "s5", status="failed", error={"failure": "Bad Failure"})
    pg.attempt(r1, "s6", status="running")
    pg.attempt(r1, "s7", status="running")
    pg.attempt(r2, "s1", status="succeeded")

    def ev(kind: str, data: dict, step: str | None = "s1", run: str = r1) -> None:
        pg.event(run, kind, data, step=step, summary=SENT)

    ev("llm.call", llm())
    ev("llm.call", llm(ok=False, retry_reason="a b " + SENT, error=SENT, latency_ms=50))
    ev("llm.call", llm(ok=False, retry_reason="rate_limit", latency_ms=60))
    ev("llm.call", {"$blob": "9" * 64, "size": 99, "note": SENT})
    ev("llm.call", llm(), run=r2)
    ev("tool.result", {"tool": "stats.run", "status": "error", "message": SENT})
    ev("tool.result", {"tool": "Bad Tool", "status": "error"})
    ev("tool.refused", {"code": "budget_exceeded", "tool": "x"})
    ev("service.degraded", {"service": "critic", "reason": "same_family"}, step=None)
    ev("service.degraded", {"service": "sandbox", "reason": "has spaces " + SENT}, step=None)
    ev("check.fail", {"check_id": "leak.target", "detail": SENT})
    ev("check.pass", {"check_id": "leak.target"})
    ev("check.warn", {"check_id": "leak.time"})
    ev("check.pass", {"check_id": "stat.srm"})
    ev("check.fail", {"check_id": "stat.srm"})
    ev("check.pass", {"check_id": "stat.multiplicity_applied"})
    ev("check.pass", {"check_id": "Bad Id"})
    ev("critic.verdict", {"stage": "grounding", "cut_numbers": [SENT, "2"]})
    ev("knowledge.evidence_added", {"route": "noetrix", "coverage": "covered", "title": SENT})
    # gates: open, owner, auto, timeout
    pg.gate(1, r1, plan_gate(r1).model_copy(update={"title": SENT}))
    for n, by, status in ((2, "owner:1", "approved"), (3, "auto:policy", "approved"), (4, "timeout", "expired")):
        pg.gate(n, r1)
        pg.x("UPDATE core.gates SET status = %s, decided_by = %s, decision = '{}', decided_at = created_at + interval '30 s' "
             "WHERE id = %s", (status, by, f"gate_{n:026d}"))
    # ledger
    for n, kind in enumerate(("llm_usd", "judge_usd", "argus_usd")):
        led(pg, r1, f"c{n}", kind, "0.5", estimated=kind == "judge_usd")
    led(pg, r1, "reserve", "llm_usd", "9", phase="reserve")
    led(pg, r2, "bench", "llm_usd", "2", step="s1")
    # journal, sandbox, knowledge calls
    k = pg.call(r1, "s1", 1, kind="sandbox", name="sandbox.exec", request="1" * 64, response="2" * 64)
    pg.x("INSERT INTO core.sandbox_executions (call_key, run_id, revision, step_id, attempt, kernel_id, profile, image_digest, "
         "status, duration_ms, queued_ms, cpu_s, cpu_contended, mem_peak, oom_killed, input_bytes, inputs) "
         "VALUES (%s, %s, 1, 's1', 1, 'k', 'small', %s, 'timeout', 1000, 10, 1.5, false, 5, false, 0, '[]')",
         (k, r1, "sha256:" + "d" * 64))
    for seq, name in ((2, "noetrix.search"), (3, "web.fetch"), (4, "argus.query")):
        pg.call(r1, "s1", seq, kind="knowledge", name=name, request="1" * 64, response="2" * 64)
    # eta
    pg.x("INSERT INTO core.eta_predictions (run_id, revision, step_id, attempt, key, family, population, basis, n, mu, scale, "
         "df, c, p50_s, p80_s, prior_source, outcome, actual_s, pit, settled_at) VALUES (%s, 1, 's1', 1, 'k', 'stats.ttest', "
         "'production', 'prior', 0, 4, 0.5, 4, 1, 100, 150, 'default', 'observed', 120, 1, now())", (r1,))
    pg.x("INSERT INTO core.eta_runs (run_id, population, first_at, first_revision, first_mc_p50_s, first_mc_p80_s, "
         "first_cp_p50_s, first_cp_p80_s, first_basis, run_outcome, actual_s, revision, seen_seq, method, p50_s, p80_s, basis, "
         "n, owner_wait, seed) VALUES (%s, 'production', now(), 1, 100, 150, 100, 160, 'prior', 'observed', 120, 1, 0, "
         "'monte_carlo', 100, 150, 'prior', 0, false, 1)", (r1,))
    # a session, a setting and a command payload that carry the sentinel
    pg.x("INSERT INTO core.sessions (token_sha256, user_id, expires_at) VALUES (%s, 1, now() + interval '1 hour')",
         ("a1b2" + SENT.lower(),))
    pg.x("INSERT INTO core.settings (key, value, updated_by) VALUES ('x.sentinel', %s, 'owner:1')", (Jsonb(SENT),))


def one(pg: Pg, sql: str, params=()):
    return pg.x(sql, params)[0][0]


# --- (a) empty ------------------------------------------------------------------------------------------------------------


def test_an_empty_database_gives_no_rows_but_the_eta_gates_aggregate(pg):
    for view in VIEWS:
        want = 1 if view == "v_eta_recent" else 0
        assert one(pg, f"SELECT count(*) FROM core.{view}") == want, view
    assert pg.x("SELECT n, coverage_80, coverage_50 FROM core.v_eta_recent") == [(0, None, None)]


# --- (b) every view has rows -----------------------------------------------------------------------------------------------


def test_a_fixture_with_every_kind_fills_every_view(pg):
    fill(pg)
    for view in VIEWS:
        assert one(pg, f"SELECT count(*) FROM core.{view}") >= 1, view
    assert pg.x("SELECT signal FROM core.v_ds_signals ORDER BY 1") == [
        ("leakage_flagged",), ("leakage_resolved",), ("multiplicity_applied",), ("numbers_cut",), ("srm_checked",),
        ("srm_failed",)]
    assert one(pg, "SELECT n FROM core.v_ds_signals WHERE signal = 'numbers_cut'") == 2
    assert {r[0] for r in pg.x("SELECT kind FROM core.v_cost_daily")} == {"llm_usd", "judge_usd", "argus_usd"}
    assert one(pg, "SELECT sum(usd) FROM core.v_cost_daily WHERE population = 'production'") == pytest.approx(1.5)
    assert pg.x("SELECT agent, cookbook FROM core.v_step_agents WHERE run_id = %s AND step_id = 's2'", (run_id(1),)) == [
        ("-", "adhoc")]


# --- (c) no secret and no free text ------------------------------------------------------------------------------------------


def test_no_view_shows_a_sentinel_written_into_every_free_text_place(pg):
    fill(pg)
    for view in VIEWS:
        assert one(pg, f"SELECT count(*) FROM core.{view} t WHERE t::text ILIKE '%%zqsentinel%%'") == 0, view


# --- (d) guards ----------------------------------------------------------------------------------------------------------------


def test_a_value_failing_its_guard_is_shown_as_other(pg):
    fill(pg)
    names = {r[0] for r in pg.x("SELECT name FROM core.v_degradations")}
    assert {"step:low_n", "step:other", "service:critic:same_family", "service:sandbox:other"} <= names
    classes = {r[0] for r in pg.x("SELECT class FROM core.v_errors")}
    assert {"tool:other", "tool:stats.run", "llm:error", "llm:rate_limit", "refused:budget_exceeded", "attempt:timeout",
            "attempt:other"} <= classes
    assert "other" in {r[0] for r in pg.x("SELECT check_id FROM core.v_checks")}
    assert one(pg, "SELECT count(*) FROM core.v_llm_calls WHERE retry_reason IS NOT NULL") == 1


# --- (e) grants ----------------------------------------------------------------------------------------------------------------


def test_the_api_and_the_orchestrator_read_every_view_and_the_gateway_none(pg):
    for view in VIEWS:
        def has(role: str, view: str = view) -> bool:
            return one(pg, "SELECT has_table_privilege(%s::name, %s, 'SELECT')", (role, f"core.{view}"))
        assert has("dsa_api") and has("dsa_orchestrator") and not has("dsa_gateway"), view
    with psycopg.connect(pg.dsn, autocommit=True) as c:
        c.execute("SET ROLE dsa_gateway")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("SELECT count(*) FROM core.v_llm_calls")


# --- (f) population -----------------------------------------------------------------------------------------------------------


def test_a_bench_project_is_the_bench_population_and_a_project_named_like_it_is_not(pg):
    fill(pg)
    pg.event(run_id(3), "llm.call", llm(), step="s1")
    rows = dict(pg.x("SELECT run_id, population FROM core.v_llm_calls"))
    assert rows == {run_id(1): "production", run_id(2): "bench", run_id(3): "production"}
    assert one(pg, "SELECT population FROM core.v_cost_daily WHERE usd = 2") == "bench"
    assert one(pg, "SELECT count(*) FROM core.v_cost_daily WHERE population = 'production'") == 3
