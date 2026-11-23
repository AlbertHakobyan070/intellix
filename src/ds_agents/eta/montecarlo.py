"""The run estimate (docs/contracts/M8.md section 2.6; pure, stdlib).

Contract:
- `seed_for` gives 53 bits by (run, revision): common random numbers across the recomputes of one revision.
- `simulate` draws `sim.draws` times with `random.Random(seed)`; in each draw a pending step's duration is a Student-t draw
  of its predictive, a running step's remaining time comes from the predictive truncated at its elapsed time in survival
  space (`Truncated`), a held slot's release time likewise, and `schedule_draw` list-schedules the run exactly as
  `engine/schedule.py` starts steps (`priority_ms` is its `_Call.critical_paths` rule, proved equal by the equivalence test).
  Two calls on one input are byte-equal. A running step beyond the predictive's floating-point support has remaining time 0
  (`truncate` returns None; the service counts `eta_beyond_support`): never an exception.
- Quantiles are Hyndman-Fan type 7; `queue_s` is the median of the draws' queue times.
- `critical_path` is the longest path by p50 and by p80 durations without capacity; `typical` is that of a whole plan from
  the stored posteriors."""
from __future__ import annotations

import functools
import hashlib
import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ds_agents.engine.schedule import _dependencies
from ds_agents.eta.model import HISTORY_N, P50_MIN_S, eta_key, nig_prior, predictive, prior_for
from ds_agents.eta.models import Basis, Bucket, EtaMethod, Nig, Prediction, RunEta, SimInput, SimStep, StepEta
from ds_agents.eta.tdist import t_cdf, t_ppf, t_ppf_descending
from ds_agents.plan.canonical import round_computed
from ds_agents.plan.ir import PlanRevision, Tier

DRAWS = 1000
GRID = 1024


def _exp(v: float) -> float:
    # ponytail: the clip at 700 gives about 1e304 s and never raises; an exponent that large is far outside any real run
    return math.exp(min(v, 700.0))


def seed_for(run_id: str, revision: int) -> int:
    return int.from_bytes(hashlib.sha256(f"dsa:eta:{run_id}:{revision}".encode()).digest()[:8], "big") >> 11


def _q7(sorted_xs: Sequence[float], p: float) -> float:
    """Hyndman-Fan type 7 quantile of an ascending sequence (statistics.quantiles refuses a single point)."""
    h = (len(sorted_xs) - 1) * p
    lo = math.floor(h)
    hi = min(lo + 1, len(sorted_xs) - 1)
    return sorted_xs[lo] + (h - lo) * (sorted_xs[hi] - sorted_xs[lo])


def priority_ms(plan: PlanRevision) -> dict[str, int]:
    """`_Call.critical_paths`' rule over every step: the longest sum, in integer ms of round(eta_prior.p50_s * 1000) (0 without a
    prior), from the step to a sink."""
    steps = {s.id: s for s in plan.steps}
    deps = {sid: _dependencies(s) for sid, s in steps.items()}
    dependents: dict[str, list[str]] = {sid: [] for sid in steps}
    for sid, ds in deps.items():
        for d in ds:
            if d in dependents:
                dependents[d].append(sid)
    lengths: dict[str, int] = {}

    def walk(sid: str, trail: set[str]) -> int:
        if sid not in lengths:
            if sid in trail:
                raise ValueError(f"the plan's dependencies form a cycle through {sid}")
            trail.add(sid)
            prior = steps[sid].eta_prior
            own = round(prior.p50_s * 1000) if prior is not None else 0
            lengths[sid] = own + max((walk(t, trail) for t in dependents[sid]), default=0)
            trail.discard(sid)
        return lengths[sid]

    for sid in steps:
        walk(sid, set())
    return lengths


def _tail(s: float, u: float) -> float:
    """S * (1 - u), at least the smallest positive float (a subnormal S underflows to 0 near the end of the grid)."""
    return max(s * (1.0 - u), math.ulp(0.0))


@functools.lru_cache(maxsize=256)
def _grid(s: float, df: float) -> tuple[float, ...]:
    """The standardised survival-space grid; it depends on (S, df) only, so equal held slots share one."""
    return tuple(-z for z in t_ppf_descending([_tail(s, (i + 0.5) / GRID) for i in range(GRID)], df))


@dataclass(frozen=True)
class Truncated:
    """A predictive truncated at `elapsed_s`, in survival space: `s` is the upper tail at the elapsed time, so the grid
    never subtracts two numbers near 1."""
    mu: float
    scale: float
    df: float
    elapsed_s: float
    s: float

    @functools.cached_property
    def grid(self) -> tuple[float, ...]:
        return _grid(self.s, self.df)

    def _remaining(self, z: float) -> float:
        return max(0.0, _exp(self.mu + self.scale * z) - self.elapsed_s)

    def draw(self, u: float) -> float:
        grid = self.grid
        pos = u * GRID - 0.5
        if pos <= 0.0:
            z = grid[0]
        elif pos >= GRID - 1:
            z = grid[-1]
        else:
            i = int(pos)
            z = grid[i] + (pos - i) * (grid[i + 1] - grid[i])
        return self._remaining(z)

    def quantile(self, q: float) -> float:
        return self._remaining(-t_ppf(_tail(self.s, q), self.df))


def truncate(pred: Prediction, elapsed_s: float) -> Truncated | None:
    """None when the elapsed time is beyond the predictive's floating-point support (S is 0)."""
    z_e = (math.log(max(elapsed_s, P50_MIN_S)) - pred.mu) / pred.scale
    s = t_cdf(-z_e, pred.df)
    return None if s == 0.0 else Truncated(mu=pred.mu, scale=pred.scale, df=pred.df, elapsed_s=elapsed_s, s=s)


@dataclass(frozen=True)
class Draw:
    makespan: float
    queue_s: float
    finish: dict[str, float]


@dataclass(frozen=True)
class _Static:
    """What one simulate shares across its draws: the steps by id, the dependency counts and the priority keys."""
    steps: dict[str, SimStep]
    needs: tuple[str, ...]                                # steps that need a duration
    done: frozenset[str]
    gates_running: tuple[str, ...]
    running: tuple[str, ...]                              # own non-gate steps running
    waiting: tuple[str, ...]
    dependents: dict[str, tuple[str, ...]]                # step -> pending steps that wait on it
    indegree: dict[str, int]                              # pending step -> dependencies not done yet
    keys: dict[str, tuple[int, int, str]]


def _static(sim: SimInput) -> _Static:
    steps = {s.step_id: s for s in sim.steps}
    done = frozenset(sid for sid, s in steps.items() if s.state == "done" or (s.gate and s.state == "running"))
    waiting = tuple(sid for sid, s in steps.items() if s.state == "pending")
    dependents: dict[str, list[str]] = {}
    indegree: dict[str, int] = {}
    for sid in waiting:
        open_deps = {d for d in steps[sid].depends_on if d in steps and d not in done}
        indegree[sid] = len(open_deps)
        for d in open_deps:
            dependents.setdefault(d, []).append(sid)
    return _Static(
        steps=steps, needs=tuple(sid for sid, s in steps.items() if not s.gate and s.state != "done"), done=done,
        gates_running=tuple(sid for sid, s in steps.items() if s.gate and s.state == "running"),
        running=tuple(sid for sid, s in steps.items() if s.state == "running" and not s.gate), waiting=waiting,
        dependents={d: tuple(ws) for d, ws in dependents.items()}, indegree=indegree,
        keys={sid: (-steps[sid].priority_ms, i, sid) for i, sid in enumerate(steps) if sid in indegree})


def schedule_draw(sim: SimInput, durations: Mapping[str, float], held_release: Sequence[float],
                  static: _Static | None = None) -> Draw:
    """List scheduling of one draw from time 0 (section 2.6 step 2). `durations` holds one entry per pending or running
    non-gate step (a running step's is its remaining time); `held_release[i]` is when sim.held[i] frees its global slot.
    A step becomes ready when its dependency count reaches zero, so a draw never rescans the pending steps."""
    st = _static(sim) if static is None else static
    steps, keys, dependents = st.steps, st.keys, st.dependents
    for sid in st.needs:
        if sid not in durations:
            raise ValueError(f"no duration for step {sid}")
    if len(held_release) != len(sim.held):
        raise ValueError("one release time per held slot")
    cap = sim.capacity
    done = set(st.done)
    finish: dict[str, float] = dict.fromkeys(st.gates_running, 0.0)
    running: dict[str, float] = {}                       # own non-gate steps holding capacity: finish time
    kernel_free: dict[str, float] = {}
    for sid in st.running:
        s = steps[sid]
        running[sid] = finish[sid] = durations[sid]
        if s.kernel is not None:
            kernel_free[s.kernel] = max(kernel_free.get(s.kernel, 0.0), s.kernel_share * durations[sid])
    indegree = dict(st.indegree)
    ready = [sid for sid in st.waiting if indegree[sid] == 0]
    unstarted = len(st.waiting)
    waiting = st.waiting

    def finish_step(sid: str) -> None:
        done.add(sid)
        for w in dependents.get(sid, ()):
            indegree[w] -= 1
            if indegree[w] == 0:
                ready.append(w)

    release = list(held_release)
    queue_s, t = 0.0, 0.0
    while True:
        for sid in [sid for sid, f in running.items() if f <= t]:
            del running[sid]
            finish_step(sid)
        blocked: list[str] = []
        while True:                                                       # passes at the instant t
            ready.sort(key=keys.__getitem__)
            blocked = []
            started: set[str] = set()
            gates_done: list[str] = []
            for sid in ready:
                s = steps[sid]
                if s.gate:
                    gates_done.append(sid)
                    finish[sid] = t
                    started.add(sid)
                    continue
                own_class = sum(1 for r in running if steps[r].resource == s.resource)
                fits_run = len(running) + 1 <= cap.max_parallel_steps and own_class + 1 <= cap.per_class[s.resource]
                held_now = sum(1 for h, r in zip(sim.held, release, strict=True) if h.resource == s.resource and r > t)
                if not fits_run:
                    continue
                if own_class + held_now + 1 > sim.global_slots[s.resource]:
                    blocked.append(sid)
                    continue
                d = durations[sid]
                if s.kernel is not None:
                    k = max(t, kernel_free.get(s.kernel, 0.0))
                    kernel_free[s.kernel] = k + s.kernel_share * d
                    end = k + d
                else:
                    end = t + d
                running[sid] = finish[sid] = end
                started.add(sid)
            ready = [sid for sid in ready if sid not in started]          # a gate's dependents wait for the next pass
            unstarted -= len(started)
            for sid in gates_done:
                finish_step(sid)
            if not started:
                break
        times = [f for f in running.values()] + [r for r in release if r > t]
        if not unstarted and not running:
            break
        if not times:
            stuck = next(sid for sid in waiting if sid not in finish)
            raise ValueError(f"step {stuck} can never start: no slot or dependency can free up")
        t_next = max(t, min(times))
        queue_s += (t_next - t) * len(blocked)
        t = t_next
    return Draw(makespan=max(finish.values(), default=0.0), queue_s=queue_s, finish=finish)


@dataclass(frozen=True)
class _Prepared:
    truncs: dict[str, Truncated | None]
    held: tuple[Truncated | None, ...]


def _prepare(sim: SimInput) -> _Prepared:
    return _Prepared(
        truncs={s.step_id: truncate(s.pred, s.elapsed_s) for s in sim.steps if s.state == "running" and not s.gate},
        held=tuple(truncate(h.pred, h.elapsed_s) for h in sim.held))


def simulate(sim: SimInput, *, method: EtaMethod) -> RunEta:
    rng = random.Random(seed_for(sim.run_id, sim.revision))
    prep = _prepare(sim)
    static = _static(sim)
    makespans: list[float] = []
    queues: list[float] = []
    running = [s.step_id for s in sim.steps if s.state == "running" and not s.gate]
    finishes: dict[str, list[float]] = {sid: [] for sid in running}
    for _ in range(sim.draws):
        durations: dict[str, float] = {}
        for s in sim.steps:
            if s.gate or s.state == "done":
                continue
            if s.state == "pending":
                z = rng.gauss(0.0, 1.0)
                g = 2.0 * rng.gammavariate(s.pred.df / 2.0, 1.0)
                durations[s.step_id] = _exp(s.pred.mu + s.pred.scale * (z / math.sqrt(g / s.pred.df)))
            else:
                u = rng.random()
                trunc = prep.truncs[s.step_id]
                durations[s.step_id] = 0.0 if trunc is None else trunc.draw(u)
        releases = []
        for trunc in prep.held:
            u = rng.random()
            releases.append(0.0 if trunc is None else trunc.draw(u))
        d = schedule_draw(sim, durations, releases, static)
        makespans.append(d.makespan)
        queues.append(d.queue_s)
        for sid in running:
            finishes[sid].append(d.finish[sid])
    makespans.sort()
    queues.sort()
    mc50, mc80 = _q7(makespans, 0.5), _q7(makespans, 0.8)
    cp50, cp80 = critical_path(sim)
    step: StepEta | None = None
    best = -1.0
    for sid in running:                                                   # plan order; a tie keeps the earlier step
        values = sorted(finishes[sid])
        median = _q7(values, 0.5)
        if median > best:
            best = median
            step = StepEta(step_id=sid, p50_s=round_computed(median), p80_s=round_computed(_q7(values, 0.8)))
    unfinished = [s.pred.n for s in sim.steps if not s.gate and s.state != "done"]
    n = min(unfinished, default=0)
    p50, p80 = (mc50, mc80) if method == "monte_carlo" else (cp50, cp80)
    return RunEta(
        method=method, p50_s=round_computed(p50), p80_s=round_computed(p80), mc_p50_s=round_computed(mc50),
        mc_p80_s=round_computed(mc80), cp_p50_s=round_computed(cp50), cp_p80_s=round_computed(cp80), step=step,
        queue_s=round_computed(_q7(queues, 0.5)), basis="history" if n >= HISTORY_N else "prior", n=n,
        owner_wait=any(s.gate and s.state != "done" for s in sim.steps), seed=seed_for(sim.run_id, sim.revision),
        draws=sim.draws)


def _longest(deps: Mapping[str, Sequence[str]], own: Mapping[str, float]) -> float:
    """The longest path over a DAG: `own[id]` plus the longest of its dependencies; a cycle raises."""
    memo: dict[str, float] = {}

    def walk(sid: str, trail: set[str]) -> float:
        if sid not in memo:
            if sid in trail:
                raise ValueError(f"the plan's dependencies form a cycle through {sid}")
            trail.add(sid)
            memo[sid] = own[sid] + max((walk(d, trail) for d in deps[sid] if d in own), default=0.0)
            trail.discard(sid)
        return memo[sid]

    return max((walk(sid, set()) for sid in own), default=0.0)


def critical_path(sim: SimInput) -> tuple[float, float]:
    """(p50 path, p80 path) in seconds over the unfinished steps; a running step contributes its truncated quantiles."""
    deps = {s.step_id: s.depends_on for s in sim.steps}
    own50: dict[str, float] = {}
    own80: dict[str, float] = {}
    for s in sim.steps:
        if s.gate or s.state == "done":
            own50[s.step_id] = own80[s.step_id] = 0.0
        elif s.state == "pending":
            own50[s.step_id], own80[s.step_id] = s.pred.p50_s, s.pred.p80_s
        else:
            trunc = truncate(s.pred, s.elapsed_s)
            own50[s.step_id], own80[s.step_id] = (0.0, 0.0) if trunc is None else (trunc.quantile(0.5), trunc.quantile(0.8))
    return _longest(deps, own50), _longest(deps, own80)


def typical(plan: PlanRevision, stats: Mapping[str, Nig], *, profile: str, tier: Tier,
            bucket: Bucket) -> tuple[float, float, Basis, int]:
    deps = {s.id: _dependencies(s) for s in plan.steps}
    own50: dict[str, float] = {}
    own80: dict[str, float] = {}
    ns: list[int] = []
    for s in plan.steps:
        if s.kind == "gate":
            own50[s.id] = own80[s.id] = 0.0
            continue
        key = eta_key(s, profile=profile, tier=tier, bucket=bucket)
        prior, source = prior_for(s, adapter=None)
        post = stats.get(key) or nig_prior(prior)
        p = predictive(post, key=key, c=1.0, prior_source=source, llm_floor_s=None)
        own50[s.id], own80[s.id] = p.p50_s, p.p80_s
        ns.append(p.n)
    if not ns:
        return 0.0, 0.0, "prior", 0
    n = min(ns)
    return _longest(deps, own50), _longest(deps, own80), "history" if n >= HISTORY_N else "prior", n
