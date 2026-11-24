"""The ETA service (docs/contracts/M8.md sections 2.3, 2.4, 2.5 and 2.8).

Contract:
- `run_service` takes the session advisory lock `dsa:eta` on a connection of its own (another holder: it waits, retries every
  `LOCK_RETRY_S` and logs once), then runs `tick` every `POLL_S` seconds. It never returns by itself and ends only by
  cancellation (`serve` treats any other finished task as dead, engine/orchestrator.py:489-504). A failed tick is logged by
  exception type, counted (`eta_tick_failures`) and retried.
- `tick` is one pass: (1) predict every started attempt and settle every ended one, in database-time order, in batches of
  `BATCH`; (2) recompute each active run's estimate, each run in its own savepoint (a failure is counted in
  `eta_run_failures`; the other runs proceed); (3) emit `eta.updated` on a material change; (4) settle finished runs;
  (5) calibrate once per UTC month. Every statement runs inside an explicit transaction of `tick`'s own.
- `work_time` is ADR-0008 section 1.2's learned time: the attempt's span less the union of its slot, admission and owner
  waits and less its kernel queue time; a terminal attempt may be excluded (`not_succeeded`, `redriven`, `quota_wait`,
  `zero_work`).
- Settling is once-only: the update of the prediction row guarded by `outcome IS NULL` decides; no row, no `step_stats` change.
- External writes: none. The events written are `eta.updated` and `service.degraded {eta, eta_beyond_support}` (once per running
  attempt past its estimate, deduped by the events table itself), in the caller's transaction (events/append.py).
- Two services never double the monthly calibration step: `_calibrate` takes `pg_advisory_xact_lock(hashtext(CALIBRATE_LOCK))`
  (a key distinct from the session lock `dsa:eta`) before its month check.
- Logs carry exception type names only, never messages or values."""
from __future__ import annotations

import asyncio
import logging
import math
import re
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from ds_agents.db.pool import connect
from ds_agents.engine.schedule import _dependencies
from ds_agents.engine.state import step_image
from ds_agents.engine.substrate_reconciler import SLOT_CAPACITY
from ds_agents.eta import calibration, model, montecarlo
from ds_agents.eta.models import EtaUpdated, HeldSlot, Nig, Prediction, RunEta, SimInput, SimStep, WorkTime
from ds_agents.events.append import append_event
from ds_agents.events.models import ServiceDegraded
from ds_agents.payloads import fmt_duration
from ds_agents.plan.canonical import round_computed
from ds_agents.plan.ir import DEFAULT_CAPACITY, PlanRevision, Step

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

log = logging.getLogger(__name__)

RECENT_KEEP = 50
KERNEL_SHARE_PRIOR = 0.5
POLL_S = 5
RECOMPUTE_S = 60
EMIT_REL = 0.10
EMIT_ABS_S = 30
TPS_WINDOW = 200
TPS_MIN = 20
BATCH = 500
LOCK_RETRY_S = 30
CALIBRATE_LOCK = "dsa:eta:calibrate"
DEGRADED_SERVICE = "eta"
BEYOND_REASON = "eta_beyond_support"

COUNTERS = {"eta_tick_failures": 0, "eta_run_failures": 0, "eta_beyond_support": 0}

_BENCH = re.compile(r"^bench(-|$)")


@dataclass(frozen=True)
class TickReport:
    predicted: int
    settled: int
    computed: int
    emitted: int


def _population(project_id: str) -> str:
    return "bench" if _BENCH.match(project_id) else "production"


# --- work time (section 2.3) -------------------------------------------------------------------------------------------------


def _union_seconds(intervals: Sequence[tuple[datetime, datetime]], start: datetime, end: datetime) -> float:
    """The total length of the intervals clipped to [start, end], each instant counted once."""
    clipped = sorted((max(a, start), min(b, end)) for a, b in intervals if min(b, end) > max(a, start))
    total, cursor = 0.0, start
    for a, b in clipped:
        a = max(a, cursor)
        if b > a:
            total += (b - a).total_seconds()
            cursor = b
    return total


def _paired(events: Sequence[tuple[str, datetime]], open_kind: str, close_kind: str,
            end: datetime) -> list[tuple[datetime, datetime]]:
    """`open_kind` paired with the next `close_kind` in seq order; one left open runs to `end`."""
    out: list[tuple[datetime, datetime]] = []
    opened: datetime | None = None
    for kind, ts in events:
        if kind == open_kind and opened is None:
            opened = ts
        elif kind == close_kind and opened is not None:
            out.append((opened, ts))
            opened = None
    if opened is not None:
        out.append((opened, end))
    return out


async def work_time(conn: AsyncConnection, run_id: str, revision: int, step_id: str, attempt: int) -> WorkTime:
    cur = await conn.execute(
        "SELECT status, started_at, finished_at, now() FROM core.step_attempts "
        "WHERE run_id = %s AND revision = %s AND step_id = %s AND attempt = %s", (run_id, revision, step_id, attempt))
    row = await cur.fetchone()
    if row is None:
        raise LookupError(f"no attempt {run_id}/{revision}/{step_id}/{attempt}")
    status, started, finished, now = row
    if started is None:
        raise ValueError(f"attempt {run_id}/{revision}/{step_id}/{attempt} has not started")
    end = finished if finished is not None else now
    span = max(0.0, (end - started).total_seconds())
    cur = await conn.execute(
        "SELECT kind, ts FROM core.events WHERE run_id = %s AND step_id = %s AND attempt = %s AND kind IN "
        "('step.queued', 'step.slot_acquired', 'sandbox.queued', 'sandbox.kernel_started', 'call.reissued_uncommitted', "
        "'step.quota_wait') ORDER BY seq", (run_id, step_id, attempt))
    events = await cur.fetchall()
    intervals = _paired(events, "step.queued", "step.slot_acquired", end) + _paired(events, "sandbox.queued",
                                                                                     "sandbox.kernel_started", end)
    cur = await conn.execute(
        "SELECT created_at, coalesce(decided_at, %s) FROM core.gates WHERE run_id = %s AND step_id = %s AND owner_attempt = %s",
        (end, run_id, step_id, attempt))
    intervals += list(await cur.fetchall())
    cur = await conn.execute(
        "SELECT created_at, coalesce(answered_at, %s) FROM core.questions "
        "WHERE run_id = %s AND step_id = %s AND owner_attempt = %s",
        (end, run_id, step_id, attempt))
    intervals += list(await cur.fetchall())
    waits = _union_seconds(intervals, started, end)
    cur = await conn.execute(
        "SELECT coalesce(sum(queued_ms), 0) FROM core.sandbox_executions "
        "WHERE run_id = %s AND revision = %s AND step_id = %s AND attempt = %s", (run_id, revision, step_id, attempt))
    kernel_queue = float((await cur.fetchone())[0]) / 1000.0
    work = max(0.0, span - waits - kernel_queue)
    excluded = None
    if finished is not None:
        kinds = {kind for kind, _ in events}
        if status not in ("succeeded", "degraded"):
            excluded = "not_succeeded"
        else:
            cur = await conn.execute(
                "SELECT count(DISTINCT epoch) FROM core.journal "
                "WHERE run_id = %s AND revision = %s AND step_id = %s AND attempt = %s",
                (run_id, revision, step_id, attempt))
            epochs = (await cur.fetchone())[0]
            if "call.reissued_uncommitted" in kinds or epochs > 1:
                excluded = "redriven"
            elif "step.quota_wait" in kinds:
                excluded = "quota_wait"
            elif work == 0.0:
                excluded = "zero_work"
    return WorkTime(span_s=round_computed(span), waits_s=round_computed(waits), kernel_queue_s=round_computed(kernel_queue),
                    work_s=round_computed(work), excluded=excluded)


# --- helpers over the tables ---------------------------------------------------------------------------------------------------


def _tokens_per_s(pairs: Sequence[tuple[float, float]]) -> float | None:
    """The median of tokens / (latency_ms / 1000) over (tokens, latency_ms) pairs, both above 0; None with fewer than TPS_MIN."""
    rates = [tokens / (latency_ms / 1000.0) for tokens, latency_ms in pairs if tokens > 0 and latency_ms > 0]
    return statistics.median(rates) if len(rates) >= TPS_MIN else None


def _plan_of(row_ir: Any) -> PlanRevision:
    return PlanRevision.model_validate(row_ir)


class _Tick:
    """What one tick caches: plans, run facts, input sizes and tokens/s."""

    def __init__(self) -> None:
        self.plans: dict[tuple[str, int], PlanRevision] = {}
        self.runs: dict[str, tuple[str, str, str]] = {}
        self.input_bytes: dict[str, int] = {}
        self.tps: dict[str, float | None] = {}
        self.held: list[tuple[str, HeldSlot]] | None = None


async def _plan(conn: AsyncConnection, tick: _Tick, run_id: str, revision: int) -> PlanRevision:
    if (run_id, revision) not in tick.plans:
        cur = await conn.execute("SELECT ir FROM core.plan_revisions WHERE run_id = %s AND revision = %s", (run_id, revision))
        row = await cur.fetchone()
        if row is None:
            raise LookupError(f"no plan revision {run_id}/{revision}")
        tick.plans[(run_id, revision)] = _plan_of(row[0])
    return tick.plans[(run_id, revision)]


async def _run(conn: AsyncConnection, tick: _Tick, run_id: str) -> tuple[str, str, str]:
    """(project, tier, engines profile)."""
    if run_id not in tick.runs:
        cur = await conn.execute("SELECT project_id, tier, engines_profile FROM core.runs WHERE id = %s", (run_id,))
        row = await cur.fetchone()
        if row is None:
            raise LookupError(f"no run {run_id}")
        tick.runs[run_id] = tuple(row)
    return tick.runs[run_id]


async def _input_bytes(conn: AsyncConnection, tick: _Tick, run_id: str) -> int:
    if run_id not in tick.input_bytes:
        cur = await conn.execute(
            "SELECT coalesce(sum(size_bytes), 0) FROM core.artifacts WHERE run_id = %s AND split_part(alias, '/', 5) = '_run'",
            (run_id,))
        tick.input_bytes[run_id] = int((await cur.fetchone())[0])
    return tick.input_bytes[run_id]


async def _tokens_rate(conn: AsyncConnection, tick: _Tick, profile: str) -> float | None:
    if profile not in tick.tps:
        cur = await conn.execute(
            "WITH c AS (SELECT id, "
            "CASE WHEN jsonb_typeof(data->'latency_ms') = 'number' THEN (data->>'latency_ms')::float8 END AS lat, "
            "CASE WHEN jsonb_typeof(data->'prompt_tokens') = 'number' AND jsonb_typeof(data->'completion_tokens') = 'number' "
            "THEN (data->>'prompt_tokens')::float8 + (data->>'completion_tokens')::float8 END AS tok "
            "FROM core.events WHERE kind = 'llm.call' AND data->>'profile' = %s AND data->'ok' = 'true'::jsonb) "
            "SELECT tok, lat FROM c WHERE lat > 0 AND tok > 0 ORDER BY id DESC LIMIT %s", (profile, TPS_WINDOW))
        tick.tps[profile] = _tokens_per_s(await cur.fetchall())
    return tick.tps[profile]


async def _stats(conn: AsyncConnection, key: str, *, lock: bool = False) -> dict[str, Any] | None:
    cur = await conn.execute(
        "SELECT n, mu, kappa, alpha, beta, prior, recent_s, recent_kernel_share, p80_hits, p80_total FROM core.step_stats "
        f"WHERE key = %s{' FOR UPDATE' if lock else ''}", (key,))
    row = await cur.fetchone()
    if row is None:
        return None
    names = ("n", "mu", "kappa", "alpha", "beta", "prior", "recent_s", "recent_kernel_share", "p80_hits", "p80_total")
    return dict(zip(names, row, strict=True))


def _nig(stats: dict[str, Any]) -> Nig:
    return Nig(n=stats["n"], mu=stats["mu"], kappa=stats["kappa"], alpha=stats["alpha"], beta=stats["beta"])


async def _key_of(conn: AsyncConnection, tick: _Tick, run_id: str, plan: PlanRevision, step: Step) -> str:
    _, tier, profile = await _run(conn, tick, run_id)
    bucket = model.size_bucket(await _input_bytes(conn, tick, run_id), acquisition=model.acquisition(plan, step.id))
    return model.eta_key(step, profile=profile, tier=tier, bucket=bucket)


async def _prediction(conn: AsyncConnection, tick: _Tick, run_id: str, plan: PlanRevision, step: Step, key: str) -> Prediction:
    """The key's predictive from its current posterior (the prior when the key has no row), its family's c and the LLM floor."""
    stats = await _stats(conn, key)
    if stats is None:
        prior, source = model.prior_for(step, adapter=None)
        post = model.nig_prior(prior)
    else:
        post, source = _nig(stats), stats["prior"]["source"]
    cur = await conn.execute("SELECT c FROM core.eta_calibration WHERE family = %s", (model.key_family(key),))
    row = await cur.fetchone()
    c = 1.0 if row is None else row[0]
    floor = None
    if step.kind == "agent_task" and step.budget.tokens > 0:
        _, _, profile = await _run(conn, tick, run_id)
        rate = await _tokens_rate(conn, tick, profile)
        floor = None if rate is None else step.budget.tokens / rate
    return model.predictive(post, key=key, c=c, prior_source=source, llm_floor_s=floor)


def _plan_step(plan: PlanRevision, step_id: str) -> Step:
    for s in plan.steps:
        if s.id == step_id:
            return s
    raise LookupError(f"step {step_id} is not in the plan of revision {plan.revision}")


# --- step 1: predict and settle (section 2.4) -------------------------------------------------------------------------------


_ELIGIBLE = (
    "FROM core.step_attempts a JOIN core.plan_revisions pr ON pr.run_id = a.run_id AND pr.revision = a.revision "
    "LEFT JOIN core.eta_predictions e ON e.run_id = a.run_id AND e.step_id = a.step_id AND e.attempt = a.attempt "
    "WHERE a.started_at IS NOT NULL "
    "AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(pr.ir->'steps') s WHERE s->>'id' = a.step_id AND s->>'kind' = 'gate') "
    "AND (e.run_id IS NOT NULL OR EXISTS (SELECT 1 FROM core.events ev WHERE ev.run_id = a.run_id AND ev.step_id = a.step_id "
    "AND ev.attempt = a.attempt AND ev.kind = 'step.started')) ")
_STARTS = ("SELECT a.run_id, a.revision, a.step_id, a.attempt, a.started_at " + _ELIGIBLE +
           "AND e.run_id IS NULL ORDER BY a.started_at, a.run_id, a.step_id, a.attempt LIMIT %s")
_ENDS = ("SELECT a.run_id, a.revision, a.step_id, a.attempt, a.finished_at " + _ELIGIBLE +
         "AND (e.run_id IS NULL OR e.outcome IS NULL) "
         "AND a.status IN ('succeeded', 'degraded', 'failed', 'cancelled', 'skipped') "
         "AND a.finished_at IS NOT NULL ORDER BY a.finished_at, a.run_id, a.step_id, a.attempt LIMIT %s")


async def _predict(conn: AsyncConnection, tick: _Tick, run_id: str, revision: int, step_id: str, attempt: int) -> bool:
    plan = await _plan(conn, tick, run_id, revision)
    step = _plan_step(plan, step_id)
    project, _, _ = await _run(conn, tick, run_id)
    key = await _key_of(conn, tick, run_id, plan, step)
    prior, source = model.prior_for(step, adapter=None)
    first = model.nig_prior(prior)
    await conn.execute(
        "INSERT INTO core.step_stats (key, n, mu, kappa, alpha, beta, prior) VALUES (%s, 0, %s, %s, %s, %s, %s) "
        "ON CONFLICT (key) DO NOTHING",
        (key, round_computed(first.mu), round_computed(first.kappa), round_computed(first.alpha), round_computed(first.beta),
         Jsonb({"p50_s": prior.p50_s, "p80_s": prior.p80_s, "source": source})))
    pred = await _prediction(conn, tick, run_id, plan, step, key)
    cur = await conn.execute(
        "INSERT INTO core.eta_predictions (run_id, revision, step_id, attempt, key, family, population, basis, n, mu, scale, df, "
        "c, p50_s, p80_s, prior_source, llm_floor_s) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT DO NOTHING",
        (run_id, revision, step_id, attempt, pred.key, pred.family, _population(project), pred.basis, pred.n, pred.mu, pred.scale,
         pred.df, pred.c, pred.p50_s, pred.p80_s, pred.prior_source, pred.llm_floor_s))
    return cur.rowcount == 1


async def _settle(conn: AsyncConnection, run_id: str, revision: int, step_id: str, attempt: int) -> bool:
    wt = await work_time(conn, run_id, revision, step_id, attempt)
    where = "WHERE run_id = %s AND step_id = %s AND attempt = %s AND outcome IS NULL"
    ids = (run_id, step_id, attempt)
    if wt.excluded is not None:
        cur = await conn.execute(
            "UPDATE core.eta_predictions SET outcome = 'excluded', excluded_reason = %s, settled_at = now() "
            f"{where} RETURNING key",
            (wt.excluded, *ids))
        return await cur.fetchone() is not None
    cur = await conn.execute(
        "SELECT mu, scale, df, p50_s, p80_s FROM core.eta_predictions WHERE run_id = %s AND step_id = %s AND attempt = %s", ids)
    shape = await cur.fetchone()
    if shape is None:
        return False
    mu, scale, df, p50, p80 = shape
    carrier = Prediction(key="x|-|x/T0|?", family="x", basis="prior", n=0, mu=mu, scale=scale, df=df, c=1.0, p50_s=p50, p80_s=p80,
                         prior_source="default")
    pit = calibration.pit(wt.work_s, carrier)
    cur = await conn.execute(
        "UPDATE core.eta_predictions SET outcome = 'observed', actual_s = %s, pit = %s, settled_at = now() "
        f"{where} RETURNING key, p80_s", (wt.work_s, pit, *ids))
    row = await cur.fetchone()
    if row is None:
        return False                                  # settled by another tick: nothing else changes (once-only)
    key, p80_s = row
    stats = await _stats(conn, key, lock=True)
    if stats is None:
        raise LookupError(f"no step_stats row for {key}")
    post = model.nig_update(_nig(stats), math.log(max(wt.work_s, model.P50_MIN_S)))
    recent = [*stats["recent_s"], wt.work_s][-RECENT_KEEP:]
    cur = await conn.execute(
        "SELECT count(*), coalesce(sum(duration_ms), 0) FROM core.sandbox_executions "
        "WHERE run_id = %s AND revision = %s AND step_id = %s AND attempt = %s", (run_id, revision, step_id, attempt))
    executes, duration_ms = await cur.fetchone()
    shares = list(stats["recent_kernel_share"])
    if executes > 0:
        shares = [*shares, min(1.0, max(0.0, float(duration_ms) / 1000.0 / wt.work_s))][-RECENT_KEEP:]
    await conn.execute(
        "UPDATE core.step_stats SET n = %s, mu = %s, kappa = %s, alpha = %s, beta = %s, recent_s = %s::float8[], "
        "recent_kernel_share = %s::float8[], p80_total = p80_total + 1, p80_hits = p80_hits + %s, updated_at = now() "
        "WHERE key = %s",
        (post.n, round_computed(post.mu), round_computed(post.kappa), round_computed(post.alpha), round_computed(post.beta),
         recent, shares, 1 if wt.work_s <= p80_s else 0, key))
    return True


async def _predict_and_settle(conn: AsyncConnection, tick: _Tick, limit: int, report: dict[str, int]) -> None:
    while True:
        progressed = False
        full = False
        async with conn.transaction():
            starts = await (await conn.execute(_STARTS, (limit,))).fetchall()
            ends = await (await conn.execute(_ENDS, (limit,))).fetchall()
            cutoffs = [rows[-1][4] for rows in (starts, ends) if len(rows) >= limit]
            full = bool(cutoffs)
            cutoff = min(cutoffs) if cutoffs else None
            items = sorted(
                [(r[4], 0, r[0], r[2], r[3], r[1]) for r in starts] + [(r[4], 1, r[0], r[2], r[3], r[1]) for r in ends],
                key=lambda i: i[:5])
            for time, phase, run_id, step_id, attempt, revision in items:
                if cutoff is not None and time > cutoff:
                    break
                try:
                    async with conn.transaction():
                        if phase == 0:
                            done = await _predict(conn, tick, run_id, revision, step_id, attempt)
                            report["predicted"] += done
                        else:
                            done = await _settle(conn, run_id, revision, step_id, attempt)
                            report["settled"] += done
                    progressed = progressed or done
                except Exception as error:
                    COUNTERS["eta_run_failures"] += 1
                    log.error("eta: attempt %s/%s/%s failed: %s", run_id, step_id, attempt, type(error).__name__)
        if not full or not progressed:
            return


# --- step 2: recompute (section 2.6, 2.8) -------------------------------------------------------------------------------------


_BEYOND: dict[str, set[tuple]] = {}      # run -> the running steps and held slots already counted as beyond support


def _beyond_steps(sim: SimInput) -> list[str]:
    """The run's own running non-gate steps whose elapsed time is beyond the predictive's support."""
    return [s.step_id for s in sim.steps
            if s.state == "running" and not s.gate and montecarlo.truncate(s.pred, s.elapsed_s) is None]


def _count_beyond(sim: SimInput) -> None:
    """Count (eta_beyond_support) once each running step and held slot whose elapsed time is beyond the predictive's support:
    a recompute counts only those that were not beyond at the run's previous recompute (a stuck step is one degradation)."""
    now: set[tuple] = set()
    held_seen: dict[tuple, int] = {}
    for step_id in _beyond_steps(sim):
        now.add(("step", step_id))
    for h in sim.held:
        if montecarlo.truncate(h.pred, h.elapsed_s) is None:
            kind = ("held", h.resource, h.pred.key)
            held_seen[kind] = held_seen.get(kind, 0) + 1
            now.add((*kind, held_seen[kind]))
    COUNTERS["eta_beyond_support"] += len(now - _BEYOND.get(sim.run_id, set()))
    if now:
        _BEYOND[sim.run_id] = now
    else:
        _BEYOND.pop(sim.run_id, None)


async def _prediction_row(conn: AsyncConnection, run_id: str, step_id: str, attempt: int) -> Prediction | None:
    cur = await conn.execute(
        "SELECT key, family, basis, n, mu, scale, df, c, p50_s, p80_s, prior_source, llm_floor_s FROM core.eta_predictions "
        "WHERE run_id = %s AND step_id = %s AND attempt = %s", (run_id, step_id, attempt))
    row = await cur.fetchone()
    if row is None:
        return None
    keys = ("key", "family", "basis", "n", "mu", "scale", "df", "c", "p50_s", "p80_s", "prior_source", "llm_floor_s")
    return Prediction(**dict(zip(keys, row, strict=True)))


async def _held(conn: AsyncConnection, tick: _Tick) -> list[tuple[str, HeldSlot]]:
    if tick.held is None:
        cur = await conn.execute(
            "SELECT a.run_id, a.revision, a.step_id, a.attempt, a.resource FROM core.step_attempts a "
            "JOIN core.eta_predictions p ON p.run_id = a.run_id AND p.step_id = a.step_id AND p.attempt = a.attempt "
            "WHERE a.status = 'running' AND a.started_at IS NOT NULL ORDER BY a.run_id, a.step_id, a.attempt")
        held = []
        for run_id, revision, step_id, attempt, resource in await cur.fetchall():
            pred = await _prediction_row(conn, run_id, step_id, attempt)
            elapsed = (await work_time(conn, run_id, revision, step_id, attempt)).work_s
            held.append((run_id, HeldSlot(resource=resource, pred=pred, elapsed_s=elapsed)))
        tick.held = held
    return tick.held


async def _sim_input(conn: AsyncConnection, tick: _Tick, run_id: str, revision: int) -> SimInput:
    plan = await _plan(conn, tick, run_id, revision)
    project, _, _ = await _run(conn, tick, run_id)
    ids = {s.id for s in plan.steps}
    cur = await conn.execute("SELECT step_id, attempt, revision, status FROM core.step_attempts WHERE run_id = %s", (run_id,))
    done: set[str] = set()                         # ponytail: keyed by step id (no memo or step-key matching)
    live: dict[str, tuple[int, int]] = {}          # step -> (revision, attempt) of its live attempt
    for step_id, attempt, att_revision, status in await cur.fetchall():
        if status in ("succeeded", "degraded", "skipped"):
            done.add(step_id)
        elif status in ("running", "waiting_gate"):
            live[step_id] = (att_revision, attempt)
    priorities = montecarlo.priority_ms(plan)
    steps: list[SimStep] = []
    for s in plan.steps:
        deps = tuple(d for d in _dependencies(s) if d in ids)
        gate = s.kind == "gate"
        state = "done" if s.id in done else "running" if s.id in live else "pending"
        if gate or state == "done":
            steps.append(SimStep(step_id=s.id, depends_on=deps, resource=s.resource, gate=gate, state=state, pred=None,
                                 priority_ms=priorities[s.id]))
            continue
        key = await _key_of(conn, tick, run_id, plan, s)
        pred, elapsed = None, 0.0
        if state == "running":
            att_revision, attempt = live[s.id]
            pred = await _prediction_row(conn, run_id, s.id, attempt)       # None: not predicted yet, from the posterior below
            elapsed = (await work_time(conn, run_id, att_revision, s.id, attempt)).work_s
        if pred is None:
            pred = await _prediction(conn, tick, run_id, plan, s, key)
        kernel, share = None, 0.0
        if any(g.name.startswith("sandbox.exec") for g in s.tools):
            kernel = f"{project}|{step_image(plan, s) or '-'}"
            stats = await _stats(conn, key)
            shares = [] if stats is None else stats["recent_kernel_share"]
            share = sum(shares) / len(shares) if shares else KERNEL_SHARE_PRIOR
        steps.append(SimStep(step_id=s.id, depends_on=deps, resource=s.resource, gate=False, state=state, elapsed_s=elapsed,
                             pred=pred, kernel=kernel, kernel_share=share, priority_ms=priorities[s.id]))
    held = tuple(h for rid, h in await _held(conn, tick) if rid != run_id)
    return SimInput(run_id=run_id, revision=revision, steps=tuple(steps), capacity=DEFAULT_CAPACITY,
                    global_slots=dict(SLOT_CAPACITY), held=held)


async def _method(conn: AsyncConnection) -> str:
    cur = await conn.execute("SELECT value FROM core.settings WHERE key = 'eta.method'")
    row = await cur.fetchone()
    if row is None:
        raise LookupError("the setting eta.method is missing")
    if row[0] not in ("monte_carlo", "critical_path"):
        raise ValueError("the setting eta.method must be monte_carlo or critical_path")
    return row[0]


def _material(previous: dict[str, Any] | None, new: EtaUpdated) -> bool:
    """Section 2.8 step 3: no previous emission, or a changed revision, basis, owner_wait or step, or a 10 % and 30 s move."""
    if previous is None:
        return True
    old_step = (previous.get("step") or {}).get("step_id")
    if (previous.get("revision"), previous.get("basis"), previous.get("owner_wait"), old_step) != (
            new.revision, new.basis, new.owner_wait, None if new.step is None else new.step.step_id):
        return True
    for field in ("p50_s", "p80_s"):
        moved = abs(getattr(new, field) - previous[field])
        if moved >= EMIT_REL * previous[field] and moved >= EMIT_ABS_S:
            return True
    return False


async def _recompute_one(conn: AsyncConnection, tick: _Tick, run_id: str, revision: int, last_seq: int, project: str,
                         method: str) -> bool:
    """One run's estimate; returns whether an `eta.updated` was emitted."""
    sim = await _sim_input(conn, tick, run_id, revision)
    _count_beyond(sim)
    eta: RunEta = await asyncio.to_thread(montecarlo.simulate, sim, method=method)
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM core.gates WHERE run_id = %s AND status = 'open') "
        "OR EXISTS (SELECT 1 FROM core.questions WHERE run_id = %s AND status = 'open')", (run_id, run_id))
    if (await cur.fetchone())[0]:
        eta = eta.model_copy(update={"owner_wait": True})
    step = eta.step
    await conn.execute(
        "INSERT INTO core.eta_runs (run_id, population, revision, computed_at, seen_seq, method, p50_s, p80_s, basis, n, "
        "owner_wait, step_id, step_p50_s, step_p80_s, queue_s, seed) "
        "VALUES (%s, %s, %s, now(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (run_id) DO UPDATE SET population = EXCLUDED.population, revision = EXCLUDED.revision, computed_at = now(), "
        "seen_seq = EXCLUDED.seen_seq, method = EXCLUDED.method, p50_s = EXCLUDED.p50_s, p80_s = EXCLUDED.p80_s, "
        "basis = EXCLUDED.basis, n = EXCLUDED.n, owner_wait = EXCLUDED.owner_wait, step_id = EXCLUDED.step_id, "
        "step_p50_s = EXCLUDED.step_p50_s, step_p80_s = EXCLUDED.step_p80_s, queue_s = EXCLUDED.queue_s, seed = EXCLUDED.seed",
        (run_id, _population(project), revision, last_seq, eta.method, eta.p50_s, eta.p80_s, eta.basis, eta.n, eta.owner_wait,
         None if step is None else step.step_id, None if step is None else step.p50_s, None if step is None else step.p80_s,
         eta.queue_s, eta.seed))
    await conn.execute(                                   # the first estimate, once: never changed after first_at is set
        "UPDATE core.eta_runs SET first_at = f.t, first_revision = %s, first_mc_p50_s = %s, first_mc_p80_s = %s, "
        "first_cp_p50_s = %s, first_cp_p80_s = %s, first_basis = %s "
        "FROM (SELECT min(a.started_at) AS t FROM core.step_attempts a JOIN core.eta_predictions p "
        "ON p.run_id = a.run_id AND p.step_id = a.step_id AND p.attempt = a.attempt "
        "WHERE a.run_id = %s AND a.started_at IS NOT NULL) f WHERE core.eta_runs.run_id = %s AND core.eta_runs.first_at IS NULL "
        "AND f.t IS NOT NULL",
        (revision, eta.mc_p50_s, eta.mc_p80_s, eta.cp_p50_s, eta.cp_p80_s, eta.basis, run_id, run_id))
    beyond = _beyond_steps(sim)
    if beyond:                                            # once per attempt, deduped in the database (R6-1)
        cur = await conn.execute(
            "SELECT a.step_id, a.attempt FROM core.step_attempts a WHERE a.run_id = %s AND a.step_id = ANY(%s) "
            "AND a.status IN ('running','waiting_gate') AND NOT EXISTS (SELECT 1 FROM core.events e WHERE e.run_id = a.run_id "
            "AND e.kind = 'service.degraded' AND e.step_id = a.step_id AND e.attempt = a.attempt "
            "AND e.data ->> 'service' = %s AND e.data ->> 'reason' = %s) ORDER BY a.step_id, a.attempt",
            (run_id, beyond, DEGRADED_SERVICE, BEYOND_REASON))
        for step_id, attempt in await cur.fetchall():
            seq = await append_event(
                conn, run_id, "service.degraded", actor="service:eta", level="warn", step_id=step_id, attempt=attempt,
                data=ServiceDegraded(service=DEGRADED_SERVICE, reason=BEYOND_REASON).model_dump(mode="json"),
                summary="A step is running past its estimate: the time estimate is optimistic")
            await conn.execute("UPDATE core.eta_runs SET seen_seq = %s WHERE run_id = %s", (seq, run_id))
    cur = await conn.execute("SELECT emitted_seq FROM core.eta_runs WHERE run_id = %s", (run_id,))
    emitted_seq = (await cur.fetchone())[0]
    previous = None
    if emitted_seq is not None:
        cur = await conn.execute("SELECT data FROM core.events WHERE run_id = %s AND seq = %s", (run_id, emitted_seq))
        row = await cur.fetchone()
        previous = None if row is None else row[0]
    update = EtaUpdated(revision=revision, p50_s=eta.p50_s, p80_s=eta.p80_s, basis=eta.basis, n=eta.n, owner_wait=eta.owner_wait,
                        method=eta.method, step=eta.step, queue_s=eta.queue_s, seed=eta.seed, draws=eta.draws)
    if not _material(previous, update):
        return False
    seq = await append_event(conn, run_id, "eta.updated", actor="service:eta", data=update.model_dump(mode="json"),
                             summary=f"ETA ~{fmt_duration(eta.p50_s)} ({eta.basis})")
    await conn.execute("UPDATE core.eta_runs SET emitted_seq = %s, seen_seq = %s WHERE run_id = %s", (seq, seq, run_id))
    return True


async def _recompute(conn: AsyncConnection, tick: _Tick, report: dict[str, int]) -> None:
    async with conn.transaction():                        # the run list alone: its locks end before any simulation
        cur = await conn.execute(
            "SELECT r.id, r.project_id, r.current_revision, r.last_seq FROM core.runs r "
            "LEFT JOIN core.eta_runs e ON e.run_id = r.id WHERE r.status IN ('awaiting_gate', 'running', 'draining') "
            "AND r.current_revision IS NOT NULL AND (e.run_id IS NULL OR r.last_seq > e.seen_seq "
            "OR e.computed_at < now() - make_interval(secs => %s)) ORDER BY r.created_at, r.id", (RECOMPUTE_S,))
        runs = await cur.fetchall()
        method = await _method(conn) if runs else "monte_carlo"
    for run_id, project, revision, last_seq in runs:
        try:
            async with conn.transaction():                # one transaction per run: append_event's run-row lock ends with it
                emitted = await _recompute_one(conn, tick, run_id, revision, last_seq, project, method)
            report["computed"] += 1
            report["emitted"] += emitted
        except Exception as error:
            COUNTERS["eta_run_failures"] += 1
            log.error("eta: recompute of %s failed: %s", run_id, type(error).__name__)


# --- steps 4 and 5: settle runs, calibrate ----------------------------------------------------------------------------


async def _settle_runs(conn: AsyncConnection) -> None:
    async with conn.transaction():
        await conn.execute(
            "UPDATE core.eta_runs e SET run_outcome = 'excluded' FROM core.runs r WHERE r.id = e.run_id "
            "AND e.run_outcome IS NULL AND r.status IN ('failed', 'cancelled')")
        cur = await conn.execute(
            "SELECT e.run_id, e.first_at, r.finished_at FROM core.eta_runs e JOIN core.runs r ON r.id = e.run_id "
            "WHERE e.run_outcome IS NULL AND r.status = 'completed' AND e.first_at IS NOT NULL AND r.finished_at IS NOT NULL")
        for run_id, first_at, finished_at in await cur.fetchall():
            waits = list(await (await conn.execute(
                "SELECT created_at, coalesce(decided_at, %s) FROM core.gates WHERE run_id = %s",
                (finished_at, run_id))).fetchall())
            waits += list(await (await conn.execute(
                "SELECT created_at, coalesce(answered_at, %s) FROM core.questions WHERE run_id = %s",
                (finished_at, run_id))).fetchall())
            span = max(0.0, (finished_at - first_at).total_seconds())
            actual = max(0.0, span - _union_seconds(waits, first_at, finished_at))
            await conn.execute("UPDATE core.eta_runs SET run_outcome = 'observed', actual_s = %s WHERE run_id = %s",
                               (round_computed(actual), run_id))


async def _calibrate(conn: AsyncConnection) -> None:
    async with conn.transaction():
        # READ COMMITTED: the month check below runs after the wait, on a fresh snapshot
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (CALIBRATE_LOCK,))
        cur = await conn.execute(
            "SELECT NOT EXISTS (SELECT 1 FROM core.eta_calibration "
            "WHERE adjusted_for = date_trunc('month', now() AT TIME ZONE 'UTC')::date), "
            "date_trunc('month', now() AT TIME ZONE 'UTC')::date")
        first_of_month_pending, month = await cur.fetchone()
        if not first_of_month_pending:
            return
        cur = await conn.execute(
            "SELECT family, count(*), count(*) FILTER (WHERE actual_s <= p80_s) FROM core.eta_predictions "
            "WHERE outcome = 'observed' AND population = 'production' AND settled_at >= now() - make_interval(days => %s) "
            "GROUP BY family ORDER BY family", (calibration.CAL_WINDOW_DAYS,))
        for family, n, hits in await cur.fetchall():
            cur = await conn.execute("SELECT c FROM core.eta_calibration WHERE family = %s", (family,))
            row = await cur.fetchone()
            c = round_computed(calibration.next_c(1.0 if row is None else row[0], hits, n))
            await conn.execute(
                "INSERT INTO core.eta_calibration (family, c, window_n, coverage_80, adjusted_for, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, now()) ON CONFLICT (family) DO UPDATE SET c = EXCLUDED.c, "
                "window_n = EXCLUDED.window_n, coverage_80 = EXCLUDED.coverage_80, adjusted_for = EXCLUDED.adjusted_for, "
                "updated_at = now()", (family, c, n, hits / n, month))


# --- the tick and the service ------------------------------------------------------------------------------------------------


async def tick(conn: AsyncConnection, *, now_limit: int = 500) -> TickReport:
    if conn.autocommit or conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("tick needs a non-autocommit connection with no open transaction")
    cache = _Tick()
    report = {"predicted": 0, "settled": 0, "computed": 0, "emitted": 0}
    await _predict_and_settle(conn, cache, now_limit, report)
    await _recompute(conn, cache, report)
    await _settle_runs(conn)
    await _calibrate(conn)
    return TickReport(**report)


async def run_service(pool: AsyncConnectionPool) -> None:
    announced = False
    while True:
        lock = None
        try:
            lock = await connect(pool.conninfo, autocommit=True, application_name="dsa-eta")
            got = (await (await lock.execute("SELECT pg_try_advisory_lock(hashtext('dsa:eta'))")).fetchone())[0]
            if not got:
                if not announced:
                    log.info("eta: another service holds the lock dsa:eta; waiting")
                    announced = True
            else:
                announced = False
                while not (lock.broken or lock.closed):
                    await lock.execute("SELECT 1")        # a dead lock session raises here: the lock is gone, so take it anew
                    try:
                        async with pool.connection() as conn:
                            await tick(conn)
                    except Exception as error:
                        COUNTERS["eta_tick_failures"] += 1
                        log.error("eta: tick failed: %s", type(error).__name__)
                    await asyncio.sleep(POLL_S)
                continue
        except Exception as error:
            COUNTERS["eta_tick_failures"] += 1
            log.error("eta: the lock session failed: %s", type(error).__name__)
        finally:
            if lock is not None:
                await lock.close()
        await asyncio.sleep(LOCK_RETRY_S)
