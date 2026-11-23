"""eta.montecarlo (docs/contracts/M8.md section 2.6): the seed, the draw, kernel sharing, held slots, the truncated
predictive and the critical path. Hermetic and deterministic (every reference value is a frozen literal or an analytic
quantile)."""
import math
import random

import pytest

from ds_agents.eta import montecarlo, service
from ds_agents.eta.model import nig_prior, nig_update, predictive
from ds_agents.eta.models import HeldSlot, Prediction, SimInput, SimStep
from ds_agents.eta.montecarlo import Draw, Truncated, schedule_draw, seed_for, simulate, truncate, typical
from ds_agents.eta.tdist import t_cdf, t_ppf
from ds_agents.plan.ir import Capacity, EtaPrior, Origin
from tests.engine.test_schedule import mk_plan, mk_step

RUN = "run_01JC000000000000000000000A"
LN60 = math.log(60)
CAP = Capacity(per_class={"interactive": 3, "batch": 3, "gpu": 1, "argus": 1}, max_parallel_steps=3)
BIG = {"interactive": 100, "batch": 100, "gpu": 100, "argus": 100}


def pr(mu=LN60, scale=0.5, df=4.0, n=0) -> Prediction:
    return Prediction(key="a.b|-|p/T2|?", family="a", basis="history" if n >= 3 else "prior", n=n, mu=mu, scale=scale, df=df,
                      c=1.0, p50_s=math.exp(mu), p80_s=math.exp(mu + t_ppf(0.8, df) * scale), prior_source="default")


def st(sid, *, deps=(), state="pending", gate=False, resource="batch", elapsed=0.0, kernel=None, share=0.0, prio=0, pred=None,
       **pred_args) -> SimStep:
    if pred is None and not gate and state != "done":
        pred = pr(**pred_args)
    return SimStep(step_id=sid, depends_on=tuple(deps), resource=resource, gate=gate, state=state, elapsed_s=elapsed, pred=pred,
                   kernel=kernel, kernel_share=share, priority_ms=prio)


def mk(*steps, held=(), draws=1000, slots=None, cap=CAP, revision=1) -> SimInput:
    return SimInput(run_id=RUN, revision=revision, steps=steps, capacity=cap, global_slots=slots or dict(BIG), held=held,
                    draws=draws)


# --- the seed and determinism ---------------------------------------------------------------------------------------------


def test_seed_literals_and_width():
    assert seed_for(RUN, 1) == 7505610097333006 and seed_for(RUN, 2) == 4645466498468160
    assert seed_for(RUN, 1) < 2**53


def test_two_calls_are_byte_equal_and_the_seed_ignores_elapsed_time():
    a = mk(st("d.a", state="running", elapsed=20.0), st("d.b", deps=("d.a",)), draws=200)
    b = mk(st("d.a", state="running", elapsed=40.0), st("d.b", deps=("d.a",)), draws=200)
    r1, r2 = simulate(a, method="monte_carlo"), simulate(a, method="monte_carlo")
    assert r1.model_dump_json() == r2.model_dump_json()
    assert simulate(b, method="monte_carlo").seed == r1.seed == seed_for(RUN, 1)


# --- the draw against analytic quantiles -----------------------------------------------------------------------------------


def t_pdf(x: float, df: float) -> float:
    norm = math.exp(math.lgamma((df + 1) / 2) - math.lgamma(df / 2)) / math.sqrt(df * math.pi)
    return norm * (1 + x * x / df) ** (-(df + 1) / 2)


@pytest.mark.parametrize("q", [0.5, 0.8])
def test_a_one_step_plan_matches_the_analytic_quantile_within_three_standard_errors(q):
    mu, scale, df, n = math.log(60), 0.5, 4.0, 1000
    run = simulate(mk(st("d.a", mu=mu, scale=scale, df=df), draws=n), method="monte_carlo")
    z = t_ppf(q, df)
    x_q = math.exp(mu + scale * z)
    se = math.sqrt(q * (1 - q) / n) / (t_pdf(z, df) / (scale * x_q))
    got = run.mc_p50_s if q == 0.5 else run.mc_p80_s
    assert abs(got - x_q) < 3 * se


def test_the_critical_path_of_a_diamond_is_the_sum_of_the_longest_branch():
    steps = (st("d.a", mu=math.log(10)), st("d.b", deps=("d.a",), mu=math.log(30)), st("d.c", deps=("d.a",), mu=math.log(20)),
             st("d.d", deps=("d.b", "d.c"), mu=math.log(5)))
    sim = mk(*steps)
    p = {s.step_id: s.pred for s in steps}
    cp50, cp80 = montecarlo.critical_path(sim)
    assert cp50 == pytest.approx(p["d.a"].p50_s + max(p["d.b"].p50_s, p["d.c"].p50_s) + p["d.d"].p50_s)
    assert cp80 == pytest.approx(p["d.a"].p80_s + max(p["d.b"].p80_s, p["d.c"].p80_s) + p["d.d"].p80_s)


# --- kernel sharing, held slots, queue time --------------------------------------------------------------------------------


@pytest.mark.parametrize(("k1", "k2", "share", "expected"),
                         [("k", "k", 1.0, 200.0), ("k", "j", 1.0, 100.0), ("k", "k", 0.5, 150.0)])
def test_two_parallel_kernel_steps_serialise_by_their_kernel_share(k1, k2, share, expected):
    sim = mk(st("d.a", kernel=k1, share=share), st("d.b", kernel=k2, share=share))
    assert schedule_draw(sim, {"d.a": 100.0, "d.b": 100.0}, ()).makespan == pytest.approx(expected)


def test_a_held_gpu_slot_delays_a_gpu_step_and_counts_as_queue_time():
    held = (HeldSlot(resource="gpu", pred=pr(), elapsed_s=0.0),)
    sim = mk(st("d.a", resource="gpu"), held=held, slots={**BIG, "gpu": 1})
    d = schedule_draw(sim, {"d.a": 100.0}, [50.0])
    assert (d.makespan, d.queue_s) == (150.0, 50.0)


def test_a_deadlock_raises_and_a_missing_duration_raises():
    sim = mk(st("d.a", resource="gpu"), slots={**BIG, "gpu": 0})
    with pytest.raises(ValueError, match="d.a"):
        schedule_draw(sim, {"d.a": 1.0}, ())
    with pytest.raises(ValueError, match="duration"):
        schedule_draw(mk(st("d.a")), {}, ())


def test_queue_s_is_the_median_of_the_draws_not_the_mean(monkeypatch):
    queues = iter([1.0, 2.0, 100.0])
    monkeypatch.setattr(montecarlo, "schedule_draw", lambda sim, durations, held, static=None: Draw(10.0, next(queues), {}))
    run = simulate(mk(st("d.a"), draws=3), method="monte_carlo")
    assert run.queue_s == 2.0


# --- owner wait, basis, the step shown ---------------------------------------------------------------------------------------


def test_owner_wait_is_true_with_a_pending_gate_and_false_without():
    gate = st("g.ask", gate=True, resource="interactive")
    assert simulate(mk(gate, st("d.a", deps=("g.ask",)), draws=5), method="monte_carlo").owner_wait
    assert not simulate(mk(st("d.a"), draws=5), method="monte_carlo").owner_wait
    done_gate = st("g.ask", gate=True, state="done", resource="interactive")
    assert not simulate(mk(done_gate, st("d.a", deps=("g.ask",)), draws=5), method="monte_carlo").owner_wait


def test_the_basis_is_prior_and_n_the_minimum_when_one_unfinished_step_has_n_below_three():
    run = simulate(mk(st("d.a", n=5), st("d.b", n=2), st("d.c", n=5), draws=5), method="monte_carlo")
    assert (run.basis, run.n) == ("prior", 2)
    run = simulate(mk(st("d.a", n=5), st("d.b", n=3), draws=5), method="monte_carlo")
    assert (run.basis, run.n) == ("history", 3)
    done = st("d.z", state="done")
    assert simulate(mk(done, st("d.a", n=4), draws=5), method="monte_carlo").n == 4


def test_the_step_shown_is_the_latest_finishing_running_step_and_none_without_one():
    sim = mk(st("d.a", state="running", mu=math.log(30)), st("d.b", state="running", mu=math.log(300)),
             st("d.c", state="running", mu=math.log(100)), draws=200)
    assert simulate(sim, method="monte_carlo").step.step_id == "d.b"
    assert simulate(mk(st("d.a"), draws=5), method="monte_carlo").step is None


def test_the_method_picks_the_shown_pair_and_both_are_stored():
    sim = mk(st("d.a"), st("d.b", deps=("d.a",)), draws=100)
    mc, cp = simulate(sim, method="monte_carlo"), simulate(sim, method="critical_path")
    assert (mc.p50_s, mc.p80_s) == (mc.mc_p50_s, mc.mc_p80_s) and (cp.p50_s, cp.p80_s) == (cp.cp_p50_s, cp.cp_p80_s)
    assert (mc.mc_p50_s, mc.cp_p50_s) == (cp.mc_p50_s, cp.cp_p50_s)


# --- the truncated predictive ------------------------------------------------------------------------------------------------


def test_beyond_the_prediction_golden_is_finite_positive_and_deterministic():
    pred = pr(mu=math.log(10), scale=0.3, df=204.0, n=200)
    trunc = truncate(pred, 300.0)
    assert trunc is not None and trunc.s == pytest.approx(1.0082e-23, rel=1e-4)
    assert 1.0 - t_cdf((math.log(300) - pred.mu) / pred.scale, pred.df) == 0.0       # the lower-tail form loses it
    draws = [trunc.draw(random.Random(7).random()) for _ in range(2)]
    assert draws[0] == draws[1] and math.isfinite(draws[0]) and draws[0] > 0
    sim = mk(st("d.a", state="running", elapsed=300.0, pred=pred), draws=50)
    r = simulate(sim, method="monte_carlo")
    assert r.mc_p50_s > 0 and math.isfinite(r.mc_p80_s)
    assert r.model_dump_json() == simulate(sim, method="monte_carlo").model_dump_json()


def test_an_elapsed_time_beyond_support_has_remaining_zero_and_is_counted(monkeypatch):
    monkeypatch.setattr(service, "COUNTERS", {"eta_tick_failures": 0, "eta_run_failures": 0, "eta_beyond_support": 0})
    pred = pr(mu=math.log(10), scale=0.3, df=204.0, n=200)
    assert truncate(pred, 1e300) is None
    sim = mk(st("d.a", state="running", elapsed=1e300, pred=pred), draws=20)
    assert simulate(sim, method="monte_carlo").mc_p50_s == 0.0
    service._count_beyond(sim)
    assert service.COUNTERS["eta_beyond_support"] == 1


@pytest.mark.parametrize("r", [5.0, 30.0, 120.0, 600.0])
def test_the_truncated_draw_follows_the_conditional_distribution(r):
    mu, scale, df, e, n = math.log(60), 0.8, 4.0, 90.0, 10**5
    trunc = truncate(pr(mu=mu, scale=scale, df=df), e)
    rnd = random.Random(1)
    rem = [trunc.draw(rnd.random()) for _ in range(n)]

    def surv(x):
        return t_cdf(-(math.log(x) - mu) / scale, df)

    expected = (surv(e) - surv(e + r)) / surv(e)
    empirical = sum(1 for v in rem if v <= r) / n
    assert abs(empirical - expected) < 3 * math.sqrt(expected * (1 - expected) / n)


def test_the_truncated_quantile_is_exact_and_ordered():
    trunc = truncate(pr(), 90.0)
    assert isinstance(trunc, Truncated)
    assert 0.0 < trunc.quantile(0.5) < trunc.quantile(0.8)
    surv = lambda x: t_cdf(-(math.log(x) - trunc.mu) / trunc.scale, trunc.df)  # noqa: E731
    q = trunc.quantile(0.5)
    assert (surv(90.0) - surv(90.0 + q)) / surv(90.0) == pytest.approx(0.5, abs=1e-9)


def test_the_critical_path_of_a_running_step_uses_the_truncated_quantiles():
    pred = pr()
    sim = mk(st("d.a", state="running", elapsed=90.0, pred=pred), st("d.b", deps=("d.a",)))
    trunc = truncate(pred, 90.0)
    cp50, cp80 = montecarlo.critical_path(sim)
    assert cp50 == pytest.approx(trunc.quantile(0.5) + pred.p50_s) and cp80 == pytest.approx(trunc.quantile(0.8) + pred.p80_s)


# --- typical, priority_ms ------------------------------------------------------------------------------------------------------


def test_typical_of_a_chain_with_one_key_in_stats_and_one_prior():
    a = mk_step("d.a", origin=Origin(cookbook="c.x", version="1.0.0", step="one"), p50=100)
    b = mk_step("d.b", deps=("d.a",), origin=Origin(cookbook="c.x", version="1.0.0", step="two"), p50=50)
    plan = mk_plan(a, b)
    key_a = "c.x.one|-|prof/T2|?"
    post = nig_prior(EtaPrior(p50_s=100, p80_s=100))
    for _ in range(4):
        post = nig_update(post, math.log(40))
    p50, p80, basis, n = typical(plan, {key_a: post}, profile="prof", tier="T2", bucket="?")
    pa = predictive(post, key=key_a, c=1.0, prior_source="cookbook", llm_floor_s=None)
    pb = predictive(nig_prior(b.eta_prior), key="c.x.two|-|prof/T2|?", c=1.0, prior_source="cookbook", llm_floor_s=None)
    assert (basis, n) == ("prior", 0)
    assert p50 == pytest.approx(pa.p50_s + pb.p50_s) and p80 == pytest.approx(pa.p80_s + pb.p80_s)


def test_typical_of_a_plan_of_gates_only():
    plan = mk_plan(mk_step("g.a", kind="gate"))
    assert typical(plan, {}, profile="p", tier="T2", bucket="?") == (0.0, 0.0, "prior", 0)


def test_priority_ms_is_the_remaining_critical_path_in_integer_milliseconds():
    plan = mk_plan(mk_step("d.a", p50=10), mk_step("d.b", deps=("d.a",), p50=2.0004), mk_step("d.c", deps=("d.a",)))
    assert montecarlo.priority_ms(plan) == {"d.a": 12000, "d.b": 2000, "d.c": 0}


def test_a_subnormal_survival_probability_gives_a_finite_remaining_time_never_an_exception():
    pred = pr(mu=math.log(10), scale=0.05, df=1004.0, n=1000)
    trunc = truncate(pred, 181.496)
    assert trunc is not None and 0.0 < trunc.s < 1e-310
    sim = mk(st("d.a", state="running", elapsed=181.496, pred=pred), draws=30)
    run = simulate(sim, method="monte_carlo")
    assert math.isfinite(run.mc_p50_s) and run.mc_p50_s >= 0.0 and math.isfinite(run.cp_p80_s)
    assert all(math.isfinite(trunc.quantile(q)) and trunc.quantile(q) >= 0.0 for q in (0.0, 0.5, 0.8, 1.0))
    assert all(math.isfinite(z) for z in trunc.grid)


def test_one_beyond_support_step_is_counted_once_per_stay_beyond_and_again_after_it_recovers(monkeypatch):
    monkeypatch.setattr(service, "COUNTERS", {"eta_tick_failures": 0, "eta_run_failures": 0, "eta_beyond_support": 0})
    pred = pr(mu=math.log(10), scale=0.3, df=204.0, n=200)
    stuck = mk(st("d.a", state="running", elapsed=1e300, pred=pred), draws=5)
    for _ in range(3):
        service._count_beyond(stuck)
    assert service.COUNTERS["eta_beyond_support"] == 1
    service._count_beyond(mk(st("d.a", state="running", elapsed=5.0, pred=pred), draws=5))
    service._count_beyond(stuck)
    assert service.COUNTERS["eta_beyond_support"] == 2
    held = HeldSlot(resource="gpu", pred=pred, elapsed_s=1e300)
    twice = mk(st("d.a", state="running", elapsed=1e300, pred=pred), held=(held, held), draws=5)
    service._count_beyond(twice)
    service._count_beyond(twice)
    assert service.COUNTERS["eta_beyond_support"] == 4


def test_schedule_draw_with_shared_static_equals_one_without_and_is_deterministic():
    steps = [st("d.a", prio=3000), st("d.b", deps=("d.a",), prio=2000),
             st("g.ask", gate=True, deps=("d.a",), resource="interactive"), st("d.c", deps=("g.ask",), prio=1000),
             st("d.r", state="running", elapsed=1.0)]
    sim = mk(*steps, cap=CAP)
    durations = {"d.a": 3.0, "d.b": 4.0, "d.c": 5.0, "d.r": 2.0}
    plain = schedule_draw(sim, durations, ())
    shared = schedule_draw(sim, durations, (), montecarlo._static(sim))
    assert plain == shared == schedule_draw(sim, durations, ())
    assert plain.finish["d.c"] == 8.0 and plain.makespan == 8.0
