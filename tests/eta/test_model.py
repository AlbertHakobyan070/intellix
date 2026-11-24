"""eta.model: key, family, bucket, priors, the NIG posterior and the predictive (docs/contracts/M8.md sections 2.1-2.2).

Hermetic. Every reference value is a frozen literal."""
import math

import pytest

from ds_agents.eta.model import (
    DEFAULT_PRIORS,
    EtaKeyError,
    acquisition,
    eta_key,
    key_family,
    nig_batch,
    nig_prior,
    nig_update,
    predictive,
    prior_for,
    size_bucket,
)
from ds_agents.eta.models import Nig
from ds_agents.plan.canonical import round_computed
from ds_agents.plan.ir import EtaPrior, Origin, ToolGrant
from tests.engine.test_schedule import mk_plan, mk_step

KEY = "stats.ttest.s1|analyst|free-proxy/T2|?"


@pytest.mark.parametrize(("b", "acq", "expected"), [(0, False, "?"), (2**20 - 1, False, "0"), (2**20, False, "0"),
                                                    (2**21, False, "1"), (2**52, False, "12"), (2**60, False, "12"),
                                                    (2**30, True, "?")])
def test_bucket_edges(b, acq, expected):
    assert size_bucket(b, acquisition=acq) == expected


def test_a_negative_byte_count_raises():
    with pytest.raises(ValueError):
        size_bucket(-1, acquisition=False)


def grant(name, **args):
    return ToolGrant(name=name, level="L1", args=args)


def test_an_acquisition_ancestor_makes_its_descendants_acquisitions_and_leaves_other_branches():
    fetch = mk_step("d.fetch", tools=()).model_copy(update={"tools": (grant("data.fetch_url"),)})
    use = mk_step("d.use", deps=("d.fetch",))
    other = mk_step("d.other")
    plan = mk_plan(fetch, use, other)
    assert acquisition(plan, "d.fetch") and acquisition(plan, "d.use")
    assert not acquisition(plan, "d.other")


def test_an_egress_grant_counts_and_an_unknown_step_raises():
    egress = mk_step("d.a").model_copy(update={"tools": (grant("sandbox.exec", allow_hosts=["x.org"]),)})
    plain = mk_step("d.b").model_copy(update={"tools": (grant("sandbox.exec"),)})
    plan = mk_plan(egress, plain)
    assert acquisition(plan, "d.a") and not acquisition(plan, "d.b")
    with pytest.raises(ValueError):
        acquisition(plan, "d.nope")


def test_only_the_tools_grants_count_not_the_tool_field():
    step = mk_step("d.a", tool="data.fetch_url")
    assert not acquisition(mk_plan(step), "d.a")


def test_a_dependency_outside_the_plan_is_ignored():
    step = mk_step("d.a", deps=("d.ghost",))
    assert not acquisition(mk_plan(step), "d.a")


def test_key_and_family_with_and_without_an_origin():
    with_origin = mk_step("d.s1", origin=Origin(cookbook="stats.ttest", version="1.0.0", step="s1")).model_copy(
        update={"agent": "analyst"})
    key = eta_key(with_origin, profile="free-proxy", tier="T2", bucket="?")
    assert key == KEY and key_family(key) == "stats.ttest"
    without = mk_step("d.s2")
    key2 = eta_key(without, profile="free-proxy", tier="T2", bucket="3")
    assert key2 == "adhoc.tool|-|free-proxy/T2|3" and key_family(key2) == "adhoc"


def test_a_key_over_300_characters_raises_and_a_key_without_bars_has_no_family():
    with pytest.raises(EtaKeyError):
        eta_key(mk_step("d.s"), profile="p" * 300, tier="T2", bucket="?")
    with pytest.raises(EtaKeyError):
        key_family("nobars")


def test_prior_for_precedence_and_sources():
    own = mk_step("d.a", p50=30)
    assert prior_for(own, adapter=EtaPrior(p50_s=1, p80_s=2)) == (own.eta_prior, "cookbook")
    plain = mk_step("d.b", kind="free")
    assert prior_for(plain, adapter=None) == (DEFAULT_PRIORS["free"], "default")
    adapter = EtaPrior(p50_s=5, p80_s=9)
    assert prior_for(mk_step("d.k", kind="knowledge"), adapter=adapter) == (adapter, "noetrix_stats")
    researcher = mk_step("d.r", kind="agent_task").model_copy(update={"agent": "researcher"})
    assert prior_for(researcher, adapter=adapter) == (adapter, "argus")
    with pytest.raises(ValueError):
        prior_for(mk_step("d.t"), adapter=adapter)
    with pytest.raises(ValueError):
        prior_for(mk_step("d.g", kind="gate"), adapter=None)


def test_nig_prior_floors():
    zero = nig_prior(EtaPrior(p50_s=0, p80_s=0))
    assert zero.mu == 0.0 and zero.beta == 0.0625 and (zero.kappa, zero.alpha, zero.n) == (2.0, 2.0, 0)
    equal = nig_prior(EtaPrior(p50_s=60, p80_s=60))
    assert equal.beta == pytest.approx(0.25**2) and equal.mu == pytest.approx(math.log(60))


def test_two_observations_at_the_median_leave_beta_and_move_kappa_and_alpha():
    prior = nig_prior(EtaPrior(p50_s=60, p80_s=120))
    post = nig_update(nig_update(prior, math.log(60)), math.log(60))
    assert (post.n, post.kappa, post.alpha) == (2, 4.0, 3.0)
    assert post.mu == pytest.approx(math.log(60), rel=1e-12) and post.beta == pytest.approx(prior.beta, rel=1e-12)


def test_one_update_equals_a_batch_of_one_and_an_empty_batch_is_the_prior():
    prior = nig_prior(EtaPrior(p50_s=60, p80_s=120))
    one, batch = nig_update(prior, 4.5), nig_batch(prior, [4.5])
    for name in ("mu", "kappa", "alpha", "beta"):
        assert getattr(one, name) == pytest.approx(getattr(batch, name), rel=1e-12)
    assert nig_batch(prior, []) == prior


def test_twenty_sequential_updates_equal_the_batch():
    prior = nig_prior(EtaPrior(p50_s=45, p80_s=130))
    xs = [3.0 + 0.37 * ((i * 7) % 11) - 0.05 * i for i in range(20)]
    seq = prior
    for x in xs:
        seq = nig_update(seq, x)
    batch = nig_batch(prior, xs)
    assert seq.n == batch.n == 20
    for name in ("mu", "kappa", "alpha", "beta"):
        assert getattr(seq, name) == pytest.approx(getattr(batch, name), rel=1e-12, abs=1e-12)


def pred_of(post, *, c=1.0, floor=None):
    return predictive(post, key=KEY, c=c, prior_source="cookbook", llm_floor_s=floor)


def test_the_prior_reference_p80_is_291_398_not_300():
    p = pred_of(nig_prior(EtaPrior(p50_s=120, p80_s=300)))
    assert p.p50_s == pytest.approx(120.0, rel=1e-12) and round(p.p80_s, 3) == 291.398
    assert p.p80_s == pytest.approx(291.39789363623146, rel=1e-9)
    assert (p.df, p.basis, p.n, p.family, p.llm_floor_s) == (4.0, "prior", 0, "stats.ttest", None)


def test_c_scales_the_scale_and_history_starts_at_three():
    post = nig_prior(EtaPrior(p50_s=120, p80_s=300))
    assert pred_of(post, c=2.0).scale == pytest.approx(2 * pred_of(post).scale, rel=1e-11)
    grown = post
    for n in (1, 2, 3):
        grown = nig_update(grown, math.log(100))
        assert pred_of(grown).basis == ("history" if n >= 3 else "prior")
    with pytest.raises(ValueError):
        pred_of(post, c=0.0)


def test_the_llm_floor_lifts_p50_on_a_prior_basis_only():
    prior = nig_prior(EtaPrior(p50_s=120, p80_s=300))
    base = pred_of(prior)
    lifted = pred_of(prior, floor=500.0)
    assert lifted.p50_s == pytest.approx(500.0, rel=1e-11) and lifted.scale == base.scale and lifted.llm_floor_s == 500.0
    assert lifted.p80_s > base.p80_s
    below = pred_of(prior, floor=50.0)
    assert (below.p50_s, below.p80_s, below.llm_floor_s) == (base.p50_s, base.p80_s, 50.0)
    grown = prior
    for _ in range(3):
        grown = nig_update(grown, math.log(100))
    assert pred_of(grown, floor=5000.0) == pred_of(grown)
    assert pred_of(grown, floor=5000.0).llm_floor_s is None


def test_every_returned_float_is_rounded():
    p = pred_of(nig_update(nig_prior(EtaPrior(p50_s=77, p80_s=190)), 4.123456789012345), floor=900.1234567890123)
    for name in ("mu", "scale", "df", "c", "p50_s", "p80_s", "llm_floor_s"):
        value = getattr(p, name)
        assert value == round_computed(value)


def test_nig_is_a_frozen_model():
    assert isinstance(nig_prior(EtaPrior(p50_s=1, p80_s=1)), Nig)
