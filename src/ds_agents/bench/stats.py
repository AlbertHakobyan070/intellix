"""The bench's statistics (docs/contracts/M8.md section 7.8, M8-D34; EVALUATION section 7). Pure, stdlib only.

Contract (7.8's signatures; every function is deterministic in its inputs and seed, rule 1.4.5):
- `quantile7(xs, q)`: Hyndman-Fan type 7 (linear interpolation between order statistics; `xs` is sorted here). Empty `xs` or
  `q` outside [0, 1] is a `ValueError`.
- `pass_at_1(successes)` is the mean over a task's k runs; `pass_at_k` is "at least one success" (Chen et al. 2021). Empty input
  is a `ValueError`.
- `bootstrap_ci(values, *, b, seed, level)`: one value per `TaskKey` (task id, version), never a rep; `xs = [values[k] for k in
  sorted(values)]`, so insertion order never matters; one `random.Random(seed)`, whose `choices(xs, k=len(xs))` is drawn `b`
  times; `Interval{mean, lo, hi, se, n, b, seed, level}`: the sample mean, `quantile7` of the resampled means at (1 - level)/2
  and 1 - (1 - level)/2, and the sample standard deviation of the resampled means. No values, or `b < 2`, is a `ValueError`.
- `paired_delta(base, cand, *, b, seed)`: `d = cand - base` on the keys in both, `bootstrap_ci(d)` (None when no key is in
  both); the keys in one side only are listed, sorted, never paired (M8-D37).
- `seed_of(ids)`: `int(sha256("\\n".join(sorted(set(ids)))).hexdigest()[:13], 16)` (52 bits) over the `bench_run_id`s of the
  input result files.
- `mcnemar_basis(k_base, k_cand)`: `"majority"` only when both k are equal and odd, else `"rep1"`. `discordant(base, cand,
  basis)` counts (b, c) = (base success and candidate failure, base failure and candidate success) per task on the keys in both:
  majority success is pass@1 > 0.5, rep1 the first run (`successes[0]`, ordered by rep); `"majority"` with unequal or even k is
  a `ValueError`. `mcnemar_exact(b, c)` = min(1, 2 * sum_{i <= min(b, c)} C(b + c, i) / 2**(b + c)), exact (integer
  arithmetic), 1.0 when b + c = 0.
- `wilson(k, n, *, z)`: the Wilson score interval, clamped to [0, 1]; (0, 1) when n = 0 (as `bench.traps.wilson`).
- `holm(pvalues, *, alpha)`: Holm's step-down adjustment, monotone: p sorted ascending (ties by key), adj_i = max_{j <= i}
  min(1, (m - j) p_j); `reject` exactly when adj <= alpha.
- `weighted_kappa(r1, r2, *, categories)`: linear weights w_ij = 1 - |i - j| / (Q - 1); `Agreement{n, p_o, p_e, kappa, ac1}`
  with the weighted p_o and p_e computed exactly (`Fraction`), so golden A's p_o = p_e gives kappa 0 exactly; kappa None when
  p_e = 1; `ac1` is `gwet_ac1`. `gwet_ac1` is (p_o - p_e*) / (1 - p_e*), p_e* = sum_q pi_q (1 - pi_q) / (Q - 1), pi_q the two
  raters' mean share of category q, p_o unweighted. A score outside `categories`, unequal lengths, no items or fewer than two
  categories is a `ValueError`.
- `agreement(r1, r2)` (7.7 item 5): `AgreementVerdict{verdict, agreement}`: `small_sample` below `KAPPA_MIN_ITEMS` items (the
  numbers shown when there is at least one), else `prevalence` when the weighted p_e >= `PREVALENCE_PE` (this holds whenever
  kappa is None), else `measured`. Whether a measured kappa passes is the gate's (`bench.gates`).
- `fleiss_kappa(table)`: items x categories counts, every row the same number m >= 2 of raters; None when P_e = 1.
- Section 9.6's bench constants are module constants with their names.
"""
from __future__ import annotations

import hashlib
import math
import random
import statistics
from collections.abc import Iterable, Mapping, Sequence
from fractions import Fraction
from typing import Literal

from ds_agents.plan.ir import Frozen, NonNegInt, PosInt

__all__ = ["AGREE_PCT", "B", "DIAG_N", "KAPPA_MIN", "KAPPA_MIN_ITEMS", "NOISE_MULT", "OWNER_PCT", "PREVALENCE_PE", "SUITE_MARGIN",
           "Agreement", "AgreementVerdict", "Interval", "PairedDelta", "TaskKey", "agreement", "bootstrap_ci", "discordant",
           "fleiss_kappa", "gwet_ac1", "holm", "mcnemar_basis", "mcnemar_exact", "paired_delta", "pass_at_1", "pass_at_k",
           "quantile7", "seed_of", "weighted_kappa", "wilson"]

B = 2000
AGREE_PCT = 20
OWNER_PCT = 5
KAPPA_MIN = 0.6
KAPPA_MIN_ITEMS = 30
PREVALENCE_PE = 0.9
DIAG_N = 10
SUITE_MARGIN = 0.02
NOISE_MULT = 3.6
Z95 = 1.959963984540054

TaskKey = tuple[str, int]
Basis = Literal["majority", "rep1"]
CATEGORIES = (0, 0.5, 1)


class Interval(Frozen):
    mean: float
    lo: float
    hi: float
    se: float
    n: PosInt
    b: PosInt
    seed: NonNegInt
    level: float


class PairedDelta(Frozen):
    n: NonNegInt                                    # keys in both sides
    interval: Interval | None                       # None when n = 0
    base_only: tuple[TaskKey, ...]
    cand_only: tuple[TaskKey, ...]


class Agreement(Frozen):
    n: PosInt
    p_o: float                                      # weighted
    p_e: float                                      # weighted
    kappa: float | None                             # None when p_e = 1
    ac1: float


class AgreementVerdict(Frozen):
    verdict: Literal["measured", "small_sample", "prevalence"]
    agreement: Agreement | None                     # None only for an empty sample


def quantile7(xs: Sequence[float], q: float) -> float:
    if not xs:
        raise ValueError("quantile7 needs at least one value")
    if not 0.0 <= q <= 1.0:
        raise ValueError(f"q must be in [0, 1], got {q}")
    ordered = sorted(xs)
    h = (len(ordered) - 1) * q
    lo = math.floor(h)
    if lo + 1 >= len(ordered):
        return float(ordered[-1])
    return ordered[lo] + (h - lo) * (ordered[lo + 1] - ordered[lo])


def pass_at_1(successes: Sequence[bool]) -> float:
    if not successes:
        raise ValueError("pass@1 needs at least one run")
    return sum(map(bool, successes)) / len(successes)


def pass_at_k(successes: Sequence[bool]) -> bool:
    if not successes:
        raise ValueError("pass@k needs at least one run")
    return any(successes)


def bootstrap_ci(values: Mapping[TaskKey, float], *, b: int = B, seed: int, level: float = 0.95) -> Interval:
    if not values:
        raise ValueError("the bootstrap needs at least one task")
    if b < 2:
        raise ValueError(f"the bootstrap needs b >= 2 resamples, got {b}")
    xs = [values[k] for k in sorted(values)]
    rng = random.Random(seed)
    means = [statistics.fmean(rng.choices(xs, k=len(xs))) for _ in range(b)]
    tail = (1 - level) / 2
    return Interval(mean=statistics.fmean(xs), lo=quantile7(means, tail), hi=quantile7(means, 1 - tail),
                    se=statistics.stdev(means), n=len(xs), b=b, seed=seed, level=level)


def paired_delta(base: Mapping[TaskKey, float], cand: Mapping[TaskKey, float], *, b: int = B, seed: int) -> PairedDelta:
    both = sorted(base.keys() & cand.keys())
    d = {k: cand[k] - base[k] for k in both}
    return PairedDelta(n=len(both), interval=bootstrap_ci(d, b=b, seed=seed) if d else None,
                       base_only=tuple(sorted(base.keys() - cand.keys())), cand_only=tuple(sorted(cand.keys() - base.keys())))


def seed_of(ids: Iterable[str]) -> int:
    return int(hashlib.sha256("\n".join(sorted(set(ids))).encode()).hexdigest()[:13], 16)


def mcnemar_basis(k_base: int, k_cand: int) -> Basis:
    return "majority" if k_base == k_cand and k_base % 2 == 1 else "rep1"


def discordant(base: Mapping[TaskKey, Sequence[bool]], cand: Mapping[TaskKey, Sequence[bool]], basis: Basis) -> tuple[int, int]:
    def success(runs: Sequence[bool]) -> bool:
        if basis == "rep1":
            return bool(runs[0])
        return pass_at_1(runs) > 0.5

    keys = sorted(base.keys() & cand.keys())
    if basis == "majority" and any(len(base[k]) != len(cand[k]) or len(base[k]) % 2 == 0 for k in keys):
        raise ValueError("the majority basis needs the same odd k on both sides")
    b = sum(success(base[k]) and not success(cand[k]) for k in keys)
    c = sum(not success(base[k]) and success(cand[k]) for k in keys)
    return b, c


def mcnemar_exact(b: int, c: int) -> float:
    if b < 0 or c < 0:
        raise ValueError("discordant counts are non-negative")
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(b, c) + 1))
    return float(min(Fraction(2 * tail, 2 ** n), Fraction(1)))


def wilson(k: int, n: int, *, z: float = Z95) -> tuple[float, float]:
    if not 0 <= k <= n:
        raise ValueError(f"k must be within 0..n, got {k} of {n}")
    if n == 0:
        return 0.0, 1.0
    p = k / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (centre - half) / (1 + z * z / n)), min(1.0, (centre + half) / (1 + z * z / n))


def holm(pvalues: Mapping[str, float], *, alpha: float = 0.05) -> Mapping[str, tuple[float, bool]]:
    order = sorted(pvalues, key=lambda k: (pvalues[k], k))
    m, running, out = len(order), 0.0, {}
    for j, key in enumerate(order):
        running = max(running, min(1.0, (m - j) * pvalues[key]))
        out[key] = (running, running <= alpha)
    return out


def _indices(r1: Sequence[float], r2: Sequence[float], categories: Sequence[float]) -> tuple[list[int], list[int]]:
    if len(r1) != len(r2):
        raise ValueError(f"the two raters scored {len(r1)} and {len(r2)} items")
    if not r1:
        raise ValueError("agreement needs at least one item")
    if len(categories) < 2:
        raise ValueError("agreement needs at least two categories")
    index = {Fraction(c): i for i, c in enumerate(categories)}
    try:
        return [index[Fraction(x)] for x in r1], [index[Fraction(x)] for x in r2]
    except KeyError as error:
        raise ValueError(f"a score {float(error.args[0])} is not one of the categories {tuple(categories)}") from None


def gwet_ac1(r1: Sequence[float], r2: Sequence[float], *, categories: Sequence[float] = CATEGORIES) -> float:
    a, b = _indices(r1, r2, categories)
    n, q = len(a), len(categories)
    p_o = Fraction(sum(x == y for x, y in zip(a, b, strict=True)), n)
    pi = [Fraction(a.count(i) + b.count(i), 2 * n) for i in range(q)]
    p_e = sum(p * (1 - p) for p in pi) / (q - 1)
    return float((p_o - p_e) / (1 - p_e))


def weighted_kappa(r1: Sequence[float], r2: Sequence[float], *, categories: Sequence[float] = CATEGORIES) -> Agreement:
    a, b = _indices(r1, r2, categories)
    n, q = len(a), len(categories)

    def w(i: int, j: int) -> Fraction:
        return 1 - Fraction(abs(i - j), q - 1)

    p_o = sum((w(x, y) for x, y in zip(a, b, strict=True)), Fraction(0)) / n
    m1 = [Fraction(a.count(i), n) for i in range(q)]
    m2 = [Fraction(b.count(j), n) for j in range(q)]
    p_e = sum((w(i, j) * m1[i] * m2[j] for i in range(q) for j in range(q)), Fraction(0))
    kappa = None if p_e == 1 else float((p_o - p_e) / (1 - p_e))
    return Agreement(n=n, p_o=float(p_o), p_e=float(p_e), kappa=kappa, ac1=gwet_ac1(r1, r2, categories=categories))


def agreement(r1: Sequence[float], r2: Sequence[float]) -> AgreementVerdict:
    if len(r1) != len(r2):
        raise ValueError(f"the two raters scored {len(r1)} and {len(r2)} items")
    if not r1:
        return AgreementVerdict(verdict="small_sample", agreement=None)
    measured = weighted_kappa(r1, r2)
    if measured.n < KAPPA_MIN_ITEMS:
        return AgreementVerdict(verdict="small_sample", agreement=measured)
    if measured.p_e >= PREVALENCE_PE:
        return AgreementVerdict(verdict="prevalence", agreement=measured)
    return AgreementVerdict(verdict="measured", agreement=measured)


def fleiss_kappa(table: Sequence[Sequence[int]]) -> float | None:
    if not table or not table[0]:
        raise ValueError("Fleiss' kappa needs at least one item and one category")
    if any(x < 0 for item in table for x in item) or len({len(item) for item in table}) != 1:
        raise ValueError("every item needs a count, >= 0, for every category")
    raters = {sum(item) for item in table}
    if len(raters) != 1 or (m := raters.pop()) < 2:
        raise ValueError("every item needs the same number of raters, at least two")
    n = len(table)
    p_bar = sum(Fraction(sum(x * x for x in item) - m, m * (m - 1)) for item in table) / n
    p_e = sum(Fraction(sum(item[j] for item in table), n * m) ** 2 for j in range(len(table[0])))
    return None if p_e == 1 else float((p_bar - p_e) / (1 - p_e))
