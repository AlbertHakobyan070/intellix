"""M8-5a: `bench.stats` against docs/contracts/M8.md section 7.8's frozen reference values (and section 11 M8-5a's acceptance).

Hermetic, stdlib only. Every reference value is a literal here (section 12.1); `test_stats_scipy.py` recomputes the ones scipy
has a function for."""
import hashlib
import random
import statistics

import pytest

from ds_agents.bench import stats as s

# --- quantile7, pass@1, pass@k -------------------------------------------------------------------------------------------


def test_quantile7_on_one_to_ten():
    xs = [float(i) for i in range(1, 11)]
    assert s.quantile7(xs, 0.025) == pytest.approx(1.225, abs=1e-12)
    assert s.quantile7(xs, 0.975) == pytest.approx(9.775, abs=1e-12)
    assert s.quantile7(list(reversed(xs)), 0.025) == s.quantile7(xs, 0.025)        # order statistics: input order is irrelevant
    assert s.quantile7(xs, 0.0) == 1.0 and s.quantile7(xs, 1.0) == 10.0 and s.quantile7([3.0], 0.5) == 3.0


@pytest.mark.parametrize("bad", [([], 0.5), ([1.0], -0.1), ([1.0], 1.1)])
def test_quantile7_refuses_empty_input_and_q_outside_the_unit_interval(bad):
    with pytest.raises(ValueError):
        s.quantile7(*bad)


def test_pass_at_1_is_the_mean_and_pass_at_k_any_success():
    assert s.pass_at_1([True, False, True]) == pytest.approx(2 / 3)
    assert s.pass_at_k([False, False, True]) is True and s.pass_at_k([False, False]) is False
    with pytest.raises(ValueError):
        s.pass_at_1([])
    with pytest.raises(ValueError):
        s.pass_at_k([])


# --- bootstrap and the paired delta --------------------------------------------------------------------------------------


def values(n: int = 12) -> dict[tuple[str, int], float]:
    return {(f"t{i:02d}", 1): (i % 3) / 2 for i in range(n)}


def test_bootstrap_is_the_frozen_recipe_and_reproducible_from_its_seed():
    vals = values()
    got = s.bootstrap_ci(vals, b=500, seed=42)
    xs = [vals[k] for k in sorted(vals)]
    rng = random.Random(42)
    means = [statistics.fmean(rng.choices(xs, k=len(xs))) for _ in range(500)]
    assert got.mean == statistics.fmean(xs) and got.n == 12 and got.b == 500 and got.seed == 42
    assert got.lo == s.quantile7(means, 0.025) and got.hi == s.quantile7(means, 0.975)
    assert got.se == statistics.stdev(means)
    assert s.bootstrap_ci(vals, b=500, seed=42) == got and s.bootstrap_ci(vals, b=500, seed=43) != got


def test_bootstrap_ignores_insertion_order():
    vals = values()
    shuffled = dict(sorted(vals.items(), key=lambda kv: hashlib.sha256(kv[0][0].encode()).hexdigest()))
    assert list(shuffled) != list(vals)
    assert s.bootstrap_ci(shuffled, seed=7) == s.bootstrap_ci(vals, seed=7)


def test_bootstrap_resamples_tasks_not_reps():
    # one value per (task id, version): a task with three reps enters as its pass@1, so n counts tasks
    reps = {("a", 1): [True, True, False], ("b", 1): [False, False, False], ("c", 1): [True, True, True]}
    got = s.bootstrap_ci({k: s.pass_at_1(v) for k, v in reps.items()}, b=200, seed=1)
    assert got.n == 3 and got.mean == pytest.approx((2 / 3 + 0 + 1) / 3)


def test_bootstrap_on_a_degenerate_sample_covers_the_mean():
    got = s.bootstrap_ci({(f"t{i}", 1): 0.7 for i in range(9)}, b=300, seed=3)
    assert got.lo <= got.mean <= got.hi and got.lo == got.hi == got.mean and got.se == 0.0


def test_bootstrap_refuses_no_values_and_fewer_than_two_resamples():
    with pytest.raises(ValueError):
        s.bootstrap_ci({}, seed=1)
    with pytest.raises(ValueError):
        s.bootstrap_ci(values(), b=1, seed=1)


def test_the_bootstrap_level_sets_the_quantiles():
    vals = values()
    wide, narrow = s.bootstrap_ci(vals, seed=5, level=0.95), s.bootstrap_ci(vals, seed=5, level=0.5)
    assert wide.lo <= narrow.lo <= narrow.hi <= wide.hi and wide.level == 0.95 and narrow.level == 0.5


def test_paired_delta_pairs_common_keys_and_lists_the_rest():
    base = {("a", 1): 1.0, ("b", 1): 0.0, ("c", 1): 1.0, ("only_base", 1): 1.0}
    cand = {("a", 1): 1.0, ("b", 1): 1.0, ("c", 1): 0.0, ("only_cand", 2): 0.0, ("a", 2): 1.0}
    got = s.paired_delta(base, cand, b=200, seed=9)
    assert got.n == 3 and got.base_only == (("only_base", 1),) and got.cand_only == (("a", 2), ("only_cand", 2))
    assert got.interval == s.bootstrap_ci({("a", 1): 0.0, ("b", 1): 1.0, ("c", 1): -1.0}, b=200, seed=9)


def test_paired_delta_with_nothing_in_common_has_no_interval():
    got = s.paired_delta({("a", 1): 1.0}, {("b", 1): 1.0}, seed=1)
    assert got.n == 0 and got.interval is None and got.base_only == (("a", 1),) and got.cand_only == (("b", 1),)


def test_the_seed_is_the_frozen_hash_of_the_sorted_id_set():
    ids = ["bench_01JD0000000000000000000002", "bench_01JD0000000000000000000001"]
    want = int(hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()[:13], 16)
    assert s.seed_of(ids) == want == s.seed_of(reversed(ids)) == s.seed_of(ids + ids[:1])
    assert want < 2 ** 52


# --- McNemar, Wilson, Holm -------------------------------------------------------------------------------------------------


def test_mcnemar_basis():
    assert s.mcnemar_basis(3, 1) == "rep1" and s.mcnemar_basis(1, 3) == "rep1"
    assert s.mcnemar_basis(3, 3) == "majority" and s.mcnemar_basis(1, 1) == "majority"
    assert s.mcnemar_basis(2, 2) == "rep1"


def test_mcnemar_exact_frozen_values():
    assert s.mcnemar_exact(2, 8) == 0.109375 and s.mcnemar_exact(8, 2) == 0.109375
    assert s.mcnemar_exact(0, 0) == 1.0 and s.mcnemar_exact(3, 3) == 1.0
    with pytest.raises(ValueError):
        s.mcnemar_exact(-1, 2)


def test_discordant_counts_on_each_basis():
    base = {("a", 1): (True, True, True), ("b", 1): (True, False, False), ("c", 1): (False, True, True)}
    cand = {("a", 1): (False,), ("b", 1): (True,), ("c", 1): (True,), ("d", 1): (True,)}
    # rep1: a base T cand F (b), b T/T, c F/T (c); d is in one side only
    assert s.discordant(base, cand, "rep1") == (1, 1)
    base3 = {("a", 1): (True, True, False), ("b", 1): (False, False, True)}
    cand3 = {("a", 1): (False, False, True), ("b", 1): (False, True, True)}
    assert s.discordant(base3, cand3, "majority") == (1, 1)


def test_wilson_frozen_value():
    lo, hi = s.wilson(16, 17)
    assert round(lo, 4) == 0.7302 and round(hi, 4) == 0.9895
    assert s.wilson(0, 0) == (0.0, 1.0)


def test_holm_frozen_example_and_monotone_adjustment():
    got = s.holm({"a": 0.01, "b": 0.04, "c": 0.03})
    assert got["a"][0] == pytest.approx(0.03, abs=1e-12) and got["a"][1] is True
    assert got["c"][0] == pytest.approx(0.06, abs=1e-12) and got["c"][1] is False
    assert got["b"][0] == pytest.approx(0.06, abs=1e-12) and got["b"][1] is False
    order = sorted(got, key=lambda k: {"a": 0.01, "b": 0.04, "c": 0.03}[k])
    adjusted = [got[k][0] for k in order]
    assert adjusted == sorted(adjusted)
    assert s.holm({"x": 0.9, "y": 0.8})["x"][0] == 1.0 and s.holm({}) == {}


# --- agreement -------------------------------------------------------------------------------------------------------------


def test_weighted_kappa_on_two_categories_is_the_unweighted_kappa():
    # the 2 x 2 table of counts [[4, 1], [1, 4]]
    r1 = [0] * 4 + [0] + [1] + [1] * 4
    r2 = [0] * 4 + [1] + [0] + [1] * 4
    got = s.weighted_kappa(r1, r2, categories=(0, 1))
    assert got.kappa == pytest.approx(0.6, abs=1e-12) and got.n == 10 and got.p_o == pytest.approx(0.8)


def test_golden_a_thirty_items_is_prevalence():
    r1, r2 = [1] * 30, [1] * 29 + [0.5]
    got = s.weighted_kappa(r1, r2)
    assert round(got.p_o, 4) == 0.9833 and round(got.p_e, 4) == 0.9833 and got.p_o == got.p_e
    assert got.kappa == 0.0 and round(got.ac1, 4) == 0.9661 and round(s.gwet_ac1(r1, r2), 4) == 0.9661
    verdict = s.agreement(r1, r2)
    assert verdict.verdict == "prevalence" and verdict.agreement == got


def test_golden_a_fifteen_items_is_small_sample():
    verdict = s.agreement([1] * 15, [1] * 14 + [0.5])
    assert verdict.verdict == "small_sample" and round(verdict.agreement.ac1, 4) == 0.9311


def test_golden_b_perfect_agreement_is_prevalence_with_no_kappa():
    got = s.weighted_kappa([1] * 30, [1] * 30)
    assert got.kappa is None and got.p_o == got.p_e == 1.0
    verdict = s.agreement([1] * 30, [1] * 30)
    assert verdict.verdict == "prevalence" and verdict.agreement.kappa is None


def test_a_measured_dimension():
    r1 = [0, 0.5, 1] * 10
    r2 = [0, 0.5, 1] * 9 + [0, 1, 1]
    verdict = s.agreement(r1, r2)
    assert verdict.verdict == "measured" and verdict.agreement.kappa is not None and verdict.agreement.kappa > 0.9


def test_an_empty_sample_is_small_sample_without_numbers():
    verdict = s.agreement([], [])
    assert verdict.verdict == "small_sample" and verdict.agreement is None


@pytest.mark.parametrize("bad", [([1, 1], [1]), ([0.25], [1]), ([], [])])
def test_weighted_kappa_refuses_bad_input(bad):
    with pytest.raises(ValueError):
        s.weighted_kappa(*bad)


def test_fleiss_kappa_on_the_published_worked_example():
    table = [[0, 0, 0, 0, 14], [0, 2, 6, 4, 2], [0, 0, 3, 5, 6], [0, 3, 9, 2, 0], [2, 2, 8, 1, 1],
             [7, 7, 0, 0, 0], [3, 2, 6, 3, 0], [2, 5, 3, 2, 2], [6, 5, 2, 1, 0], [0, 2, 2, 3, 7]]
    assert round(s.fleiss_kappa(table), 3) == 0.210
    assert s.fleiss_kappa([[3, 0], [3, 0]]) is None                        # P_e = 1: undefined


@pytest.mark.parametrize("bad", [[], [[1, 2], [2, 2]], [[1, 0]], [[1, -1]]])
def test_fleiss_kappa_refuses_bad_tables(bad):
    with pytest.raises(ValueError):
        s.fleiss_kappa(bad)


def test_the_section_9_6_constants():
    assert (s.B, s.AGREE_PCT, s.OWNER_PCT, s.KAPPA_MIN, s.KAPPA_MIN_ITEMS, s.PREVALENCE_PE, s.DIAG_N, s.SUITE_MARGIN,
            s.NOISE_MULT) == (2000, 20, 5, 0.6, 30, 0.9, 10, 0.02, 3.6)
