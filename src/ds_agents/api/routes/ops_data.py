"""The data behind `GET /api/ops` (docs/contracts/M8.md section 4.3; M8-2).

Not a route module: it is not in `routes.MODULES`.

Contract:
- `async def ops_metrics(conn, *, days, health) -> OpsMetrics` (signature frozen). `days` must be an int (not a bool) in
  `DAYS_MIN..DAYS_MAX`, else `ValueError` before any query.
- One transaction, `REPEATABLE READ READ ONLY`, holds every read (the pattern of `api/studio.py`). Any error propagates; a partial
  `OpsMetrics` is never returned. The window starts at `since` = database `now()` less `days`; daily views are filtered by
  `day >= since_day` (the UTC date of `since`), row sources by their own time column (`ts`, `created_at`, `settled_at`,
  `measured_at`, `started_at`). Percentiles are over the window's rows (`v_llm_calls`, `v_gate_waits`, `core.sandbox_executions`,
  `core.journal`), never daily percentiles.
- Every list has a deterministic order and the caps of section 4.2. Counts are `int`, numerics `float`.

- Banners are section 9.3's rules (Revision 6, R6-4 and R6-5): `eta_service_down` is a run the ETA service should have computed
  (`current_revision` set, as `eta/service.py`'s candidate set) with no `core.eta_runs` row older than `ETA_DOWN_S`, or a row
  older than that. `health` is read for `links` only.
- Reads only the views and the base tables named in section 4.1: no payload, summary, session or settings column, so no free text
  reaches the answer."""
from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ds_agents.api.models import (
    HealthItem,
    OpsCache,
    OpsCheck,
    OpsCost,
    OpsCount,
    OpsCoverage,
    OpsEta,
    OpsEtaGate,
    OpsGate,
    OpsKnowledge,
    OpsLatency,
    OpsLink,
    OpsMetrics,
    OpsSandbox,
)
from ds_agents.eta.calibration import GATE_N

if TYPE_CHECKING:
    from psycopg import AsyncConnection

DAYS_MIN, DAYS_MAX, DAYS_DEFAULT = 1, 90, 7
COST_MAX = LATENCY_MAX = 20
CHECKS_MAX = 30
ETA_DOWN_S = 300
BACKLOG_S = 3600
BAND = (0.75, 0.85)
COST_GROUPS = ("provider", "model", "role", "agent", "kind", "population")
LINKS = (("phoenix", "http://127.0.0.1:6006"), ("mlflow", "http://127.0.0.1:5000"))

SQL_SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
SQL_TIMES = ("SELECT now() - make_interval(days => %s), ((now() - make_interval(days => %s)) AT TIME ZONE 'UTC')::date, "
             "date_trunc('month', now() AT TIME ZONE 'UTC')::date")
SQL_USD = "SELECT coalesce(sum(usd), 0) FROM core.v_cost_daily WHERE day >= %s"
# {col} is one of COST_GROUPS, never a request value
SQL_COST = ("SELECT {col}, sum(usd), bool_or(estimated) FROM core.v_cost_daily WHERE day >= %s GROUP BY 1 "
            "HAVING sum(usd) > 0 ORDER BY 2 DESC, 1 LIMIT %s")
SQL_LATENCY = (
    "SELECT coalesce(role, '-'), coalesce(model, '-'), agent, count(*), count(*) FILTER (WHERE ok), "
    "percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE ok), "
    "percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE ok) "
    "FROM core.v_llm_calls WHERE ts >= %s AND NOT offloaded GROUP BY 1, 2, 3 ORDER BY 4 DESC, 1, 2, 3 LIMIT %s")
SQL_CACHE = (
    "SELECT coalesce(provider, '-'), coalesce(model, '-'), coalesce(sum(prompt_tokens), 0), coalesce(sum(cache_read_tokens), 0), "
    "coalesce(sum(cache_write_tokens), 0), CASE WHEN sum(cache_read_tokens) + sum(cache_write_tokens) > 0 "
    "THEN sum(cache_read_tokens)::float8 / nullif(sum(prompt_tokens) + sum(cache_read_tokens) + sum(cache_write_tokens), 0) END "
    "FROM core.v_llm_calls WHERE ts >= %s AND NOT offloaded GROUP BY 1, 2 ORDER BY 1, 2")
SQL_ERRORS = "SELECT class, sum(n) FROM core.v_errors WHERE day >= %s GROUP BY 1 ORDER BY 2 DESC, 1"
SQL_DEGRADATIONS = "SELECT name, sum(n) FROM core.v_degradations WHERE day >= %s GROUP BY 1 ORDER BY 2 DESC, 1"
SQL_CHECKS = "SELECT check_id, sum(passed), sum(warned), sum(failed) FROM core.v_checks WHERE day >= %s GROUP BY 1"
SQL_GATES = (
    "SELECT gate_kind, count(*), count(*) FILTER (WHERE decided_class = 'owner'), "
    "count(*) FILTER (WHERE decided_class = 'auto'), "
    "count(*) FILTER (WHERE decided_class = 'timeout'), count(*) FILTER (WHERE status = 'rejected'), "
    "count(*) FILTER (WHERE status = 'open'), "
    "percentile_cont(0.5) WITHIN GROUP (ORDER BY wait_s) FILTER (WHERE decided_class = 'owner'), "
    "percentile_cont(0.9) WITHIN GROUP (ORDER BY wait_s) FILTER (WHERE decided_class = 'owner') "
    "FROM core.v_gate_waits WHERE created_at >= %s GROUP BY 1 ORDER BY 1")
SQL_ETA = (                                           # v_eta_coverage's formulas, windowed on settled_at (R6-7)
    "SELECT family, count(*), avg((actual_s <= p50_s)::int), avg((actual_s <= p80_s)::int), "
    "avg(abs(ln(greatest(actual_s, 1)) - ln(greatest(p50_s, 1)))), avg(ln(greatest(p80_s, 1) / greatest(p50_s, 1))), "
    "avg((basis = 'prior')::int) FROM core.eta_predictions "
    "WHERE outcome = 'observed' AND population = 'production' AND settled_at >= %s GROUP BY 1 ORDER BY 1")
SQL_ETA_GATE = "SELECT n, coverage_80 FROM core.v_eta_recent"
SQL_SANDBOX = (
    "SELECT profile, count(*), count(*) FILTER (WHERE oom_killed), count(*) FILTER (WHERE status = 'timeout'), "
    "percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms), percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms), "
    "percentile_cont(0.5) WITHIN GROUP (ORDER BY queued_ms) "
    "FROM core.sandbox_executions WHERE measured_at >= %s GROUP BY 1 ORDER BY 1")
SQL_KNOWLEDGE = (                                     # v_knowledge_calls' WHERE
    "SELECT j.name, count(*), count(*) FILTER (WHERE j.status = 'error'), "
    "percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM j.finished_at - j.started_at) * 1000), "
    "percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM j.finished_at - j.started_at) * 1000) "
    "FROM core.journal j WHERE j.name ~ '^(noetrix|web|argus)\\.[a-z0-9_.]+$' AND j.finished_at IS NOT NULL "
    "AND j.started_at >= %s GROUP BY 1 ORDER BY 1")
SQL_COVERAGE = ("SELECT route, sum(covered), sum(partial), sum(gap) FROM core.v_knowledge_coverage WHERE day >= %s "
                "GROUP BY 1 ORDER BY 1")
SQL_SIGNALS = "SELECT signal, sum(n) FROM core.v_ds_signals WHERE day >= %s GROUP BY 1 ORDER BY 2 DESC, 1"
SQL_SAME_FAMILY = ("SELECT EXISTS (SELECT 1 FROM core.v_degradations WHERE name = 'service:critic:same_family' AND day >= %s)")
SQL_TRACING = (                                       # the newest orchestrator heartbeat; an absent counter counts as 0
    "SELECT coalesce((detail -> 'counters' ->> 'otel_failures_since_ok')::numeric, 0) > 0, "
    "coalesce((detail -> 'counters' ->> 'otel_skipped_policy')::numeric, 0) > 0 "
    "FROM core.heartbeats WHERE service = 'orchestrator' ORDER BY beat_at DESC LIMIT 1")
SQL_MLFLOW = ("SELECT EXISTS (SELECT 1 FROM core.outbox WHERE kind = 'mlflow.mirror' AND status IN ('pending', 'failed') "
              "AND next_attempt_at <= now() AND created_at < now() - make_interval(secs => %s))")
SQL_ETA_DOWN = (
    "SELECT EXISTS (SELECT 1 FROM core.runs r LEFT JOIN core.eta_runs e ON e.run_id = r.id "
    "WHERE r.status IN ('awaiting_gate', 'running', 'draining') AND r.current_revision IS NOT NULL "
    "AND ((e.run_id IS NULL AND r.created_at < now() - make_interval(secs => %s)) "
    "OR e.computed_at < now() - make_interval(secs => %s)))")


def _f(value: Any) -> float | None:
    return None if value is None else float(value)


async def _rows(conn: AsyncConnection, sql: str, params: Sequence[Any] = ()) -> list[tuple]:
    return await (await conn.execute(sql, params)).fetchall()


async def _one(conn: AsyncConnection, sql: str, params: Sequence[Any] = ()) -> tuple:
    return await (await conn.execute(sql, params)).fetchone()


def _checks(rows: list[tuple]) -> tuple[OpsCheck, ...]:
    """The `CHECKS_MAX` ids with the most events, then everything else (and the guarded `other`) summed as `other`."""
    named = sorted((r for r in rows if r[0] != "other"), key=lambda r: (-(r[1] + r[2] + r[3]), r[0]))
    keep, rest = named[:CHECKS_MAX], named[CHECKS_MAX:] + [r for r in rows if r[0] == "other"]
    out = [OpsCheck(check_id=r[0], passed=int(r[1]), warned=int(r[2]), failed=int(r[3])) for r in keep]
    other = OpsCheck(check_id="other", passed=sum(int(r[1]) for r in rest), warned=sum(int(r[2]) for r in rest),
                     failed=sum(int(r[3]) for r in rest))
    return tuple(out + ([other] if other.passed + other.warned + other.failed else []))


async def ops_metrics(conn: AsyncConnection, *, days: int, health: Sequence[HealthItem]) -> OpsMetrics:
    if isinstance(days, bool) or not isinstance(days, int) or not DAYS_MIN <= days <= DAYS_MAX:
        raise ValueError(f"days must be an int in {DAYS_MIN}..{DAYS_MAX}")
    async with conn.transaction():
        await conn.execute(SQL_SNAPSHOT)
        since, since_day, month_day = await _one(conn, SQL_TIMES, (days, days))
        window_usd = float((await _one(conn, SQL_USD, (since_day,)))[0])
        month_usd = float((await _one(conn, SQL_USD, (month_day,)))[0])
        cost: list[OpsCost] = []
        for group in COST_GROUPS:
            for name, usd, estimated in await _rows(conn, SQL_COST.format(col=group), (since_day, COST_MAX)):
                cost.append(OpsCost(group=group, name=name, usd=float(usd), estimated=bool(estimated)))
        latency = tuple(OpsLatency(role=r[0], model=r[1], agent=r[2], calls=int(r[3]), ok_calls=int(r[4]), p50_ms=_f(r[5]),
                                   p95_ms=_f(r[6])) for r in await _rows(conn, SQL_LATENCY, (since, LATENCY_MAX)))
        cache = tuple(OpsCache(provider=r[0], model=r[1], prompt_tokens=int(r[2]), cache_read_tokens=int(r[3]),
                               cache_write_tokens=int(r[4]), ratio=_f(r[5])) for r in await _rows(conn, SQL_CACHE, (since,)))
        errors = tuple(OpsCount(name=r[0], n=int(r[1])) for r in await _rows(conn, SQL_ERRORS, (since_day,)))
        degradations = tuple(OpsCount(name=r[0], n=int(r[1])) for r in await _rows(conn, SQL_DEGRADATIONS, (since_day,)))
        checks = _checks(await _rows(conn, SQL_CHECKS, (since_day,)))
        gates = tuple(OpsGate(gate_kind=r[0], opened=int(r[1]), by_owner=int(r[2]), automatic=int(r[3]), timed_out=int(r[4]),
                              rejected=int(r[5]), open_now=int(r[6]), p50_wait_s=_f(r[7]), p90_wait_s=_f(r[8]))
                      for r in await _rows(conn, SQL_GATES, (since,)))
        eta = tuple(OpsEta(family=r[0], n=int(r[1]), coverage_50=_f(r[2]), coverage_80=_f(r[3]), log_error=_f(r[4]),
                           sharpness=_f(r[5]), prior_share=_f(r[6])) for r in await _rows(conn, SQL_ETA, (since,)))
        n, coverage_80 = await _one(conn, SQL_ETA_GATE)
        full = int(n) == GATE_N
        in_band = None if not full else BAND[0] <= float(coverage_80) <= BAND[1]
        eta_gate = OpsEtaGate(n=int(n), coverage_80=_f(coverage_80), in_band=in_band)
        sandbox = tuple(OpsSandbox(profile=r[0], executions=int(r[1]), oom_kills=int(r[2]), timeouts=int(r[3]), p50_ms=_f(r[4]),
                                   p95_ms=_f(r[5]), p50_queued_ms=_f(r[6])) for r in await _rows(conn, SQL_SANDBOX, (since,)))
        knowledge = tuple(OpsKnowledge(tool=r[0], calls=int(r[1]), errors=int(r[2]), p50_ms=_f(r[3]), p95_ms=_f(r[4]))
                          for r in await _rows(conn, SQL_KNOWLEDGE, (since,)))
        coverage = tuple(OpsCoverage(route=r[0], covered=int(r[1]), partial=int(r[2]), gap=int(r[3]))
                         for r in await _rows(conn, SQL_COVERAGE, (since_day,)))
        signals = tuple(OpsCount(name=r[0], n=int(r[1])) for r in await _rows(conn, SQL_SIGNALS, (since_day,)))
        beat = await _one(conn, SQL_TRACING)
        failing, skipped = (False, False) if beat is None else beat
        banners = tuple(name for name, holds in (
            ("judge_same_family", (await _one(conn, SQL_SAME_FAMILY, (since_day,)))[0]),
            ("tracing_export_failing", failing),
            ("tracing_skipped_policy", skipped),
            ("eta_out_of_band", in_band is False),
            ("mlflow_backlog", (await _one(conn, SQL_MLFLOW, (BACKLOG_S,)))[0]),
            ("eta_service_down", (await _one(conn, SQL_ETA_DOWN, (ETA_DOWN_S, ETA_DOWN_S)))[0])) if holds)
    up = {item.name for item in health if item.state == "up"}
    links = tuple(OpsLink(name=name, url=url) for name, url in LINKS if f"probe:{name}" in up)
    return OpsMetrics(
        days=days, since=since, window_usd=window_usd, month_usd=month_usd, cost=tuple(cost), latency=latency, cache=cache,
        errors=errors, degradations=degradations, checks=checks, gates=gates, eta=eta, eta_gate=eta_gate, sandbox=sandbox,
        knowledge=knowledge, coverage=coverage, signals=signals, banners=banners, links=links)
