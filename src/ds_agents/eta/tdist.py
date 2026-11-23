"""Student-t distribution functions in the stdlib (docs/contracts/M8.md section 2.2; pure, no numpy or scipy).

Contract:
- `t_cdf(x, df)` goes through the regularised incomplete beta function (Lentz's continued fraction) and computes the tail on
  the side of `x`: for `x < 0` it is `0.5 * I_w(df/2, 1/2)`, so a lower tail keeps full relative precision down to the smallest
  positive float. Callers that need an upper tail use `t_cdf(-z)`, never `1 - t_cdf(z)`.
- `t_ppf(p, df)` brackets by doubling from -1 and +1 and bisects on `t_cdf`; it works for every `p` in (0, 1),
  subnormals included.
- `t_ppf_descending(ps, df)` inverts a non-increasing sequence of probabilities in one sweep: each point starts from the
  previous root (the roots are monotone) with a safeguarded Newton step on the closed-form pdf inside the bisection bracket;
  every root agrees with `t_ppf` to the same tolerance (`max(1e-10, 1e-12 * |x|)`). A pdf below 1e-290 uses bisection.
- Both raise `ValueError` for `df` that is NaN, infinite or <= 0, for a NaN `x` and for `p` outside (0, 1); a continued
  fraction that does not converge raises `ArithmeticError`: no silent value."""
from __future__ import annotations

import math

_TINY, _EPS, _MAX_ITER = 1e-300, 1e-15, 300


def _betacf(a: float, b: float, x: float) -> float:
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > _TINY else _TINY)
    h = d
    for m in range(1, _MAX_ITER + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > _TINY else _TINY)
        c = 1.0 + aa / c
        c = c if abs(c) > _TINY else _TINY
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > _TINY else _TINY)
        c = 1.0 + aa / c
        c = c if abs(c) > _TINY else _TINY
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < _EPS:
            return h
    raise ArithmeticError(f"the incomplete beta continued fraction did not converge in {_MAX_ITER} iterations "
                          f"(a={a}, b={b}, x={x})")


def _lfront(a: float, b: float) -> float:
    """lgamma(a + b) - lgamma(a) - lgamma(b). With one of them 1/2 and the other large the gamma terms are about 1e4 and cancel,
    so lgamma(x + 1/2) - lgamma(x) comes from its asymptotic series (the beta prefactor then holds 1e-13 at df = 1e4)."""
    big = a if b == 0.5 else b if a == 0.5 else 0.0
    if big >= 50.0:
        ratio = 0.5 * math.log(big) - 1 / (8 * big) + 1 / (192 * big**3) - 1 / (640 * big**5) + 17 / (14336 * big**7)
        return ratio - math.lgamma(0.5)
    return math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)


def _betai(a: float, b: float, w: float, w1: float, lw: float, lw1: float) -> float:
    """The regularised incomplete beta I_w(a, b); `w1` is 1 - w, `lw` and `lw1` their logs, all from the caller without
    cancellation or underflow (w may underflow to 0 while its log is finite)."""
    front = math.exp(_lfront(a, b) + a * lw + b * lw1)
    if w < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, w) / a
    return 1.0 - front * _betacf(b, a, w1) / b


def _check_df(df: float) -> None:
    if not math.isfinite(df) or df <= 0:
        raise ValueError(f"df must be finite and positive, got {df}")


def t_cdf(x: float, df: float) -> float:
    _check_df(df)
    if math.isnan(x):
        raise ValueError("x is NaN")
    if x == 0:
        return 0.5
    if math.isinf(x):
        return 0.0 if x < 0 else 1.0
    ax = abs(x)
    if ax / math.sqrt(df) > 1e150:
        lw = math.log(df) - 2.0 * math.log(ax)
        w, w1, lw1 = math.exp(lw), 1.0, 0.0
    else:
        w, w1 = df / (df + x * x), x * x / (df + x * x)
        lw, lw1 = math.log(w), math.log(w1)
    tail = 0.5 * _betai(df / 2.0, 0.5, w, w1, lw, lw1)
    return tail if x < 0 else 1.0 - tail


def t_ppf(p: float, df: float) -> float:
    _check_df(df)
    if not 0.0 < p < 1.0:                         # NaN fails the comparison too
        raise ValueError(f"p must be in (0, 1), got {p}")
    lo, hi = -1.0, 1.0
    while t_cdf(lo, df) > p:
        lo, hi = lo * 2.0, lo
        if math.isinf(lo):
            raise ArithmeticError(f"t_ppf({p}, {df}) has no finite lower bracket")
    while t_cdf(hi, df) < p:
        lo, hi = hi, hi * 2.0
        if math.isinf(hi):
            raise ArithmeticError(f"t_ppf({p}, {df}) has no finite upper bracket")
    while hi - lo > max(1e-10, 1e-12 * max(abs(lo), abs(hi))):
        mid = (lo + hi) / 2.0
        if t_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def _lpdf(x: float, df: float) -> float:
    lg = _lfront(df / 2.0, 0.5) - 0.5 * math.log(df)
    ax = abs(x)
    return lg - (df + 1.0) / 2.0 * (math.log1p(x * x / df) if ax < 1e150 else 2.0 * math.log(ax) - math.log(df))


def _root(p: float, df: float, lo: float, hi: float) -> float:
    """The root of t_cdf(x) = p in [lo, hi] (t_cdf(lo) <= p <= t_cdf(hi)): safeguarded Newton from `hi` (the t cdf is convex
    on the lower tail, so it converges from the right); a step under 1e-6 ends it (the error after it is below 1e-10).
    Bisection takes over when Newton leaves the bracket, the pdf underflows or after 40 steps."""
    x, fx = hi, t_cdf(hi, df)
    for _ in range(40):
        if fx >= p:
            hi = x
        else:
            lo = x
        pdf = math.exp(_lpdf(x, df))
        if pdf <= 1e-290:
            break
        nxt = x - (fx - p) / pdf
        if not lo < nxt < hi:
            break
        if abs(nxt - x) <= 1e-6 * max(1.0, abs(nxt)):
            return nxt
        x, fx = nxt, t_cdf(nxt, df)
    while hi - lo > max(1e-10, 1e-12 * max(abs(lo), abs(hi))):
        mid = (lo + hi) / 2.0
        if t_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def t_ppf_descending(ps: list[float], df: float) -> list[float]:
    _check_df(df)
    out: list[float] = []
    for p in ps:
        if not 0.0 < p < 1.0:
            raise ValueError(f"p must be in (0, 1), got {p}")
        if out and p > ps[len(out) - 1]:
            raise ValueError("ps must be non-increasing")
        if not out:
            out.append(t_ppf(p, df))
            continue
        hi, step = out[-1], 1.0
        while t_cdf(hi, df) < p:                      # the previous root sits within tolerance of the bracket's edge
            hi += step
            step *= 2.0
        lo, step = hi - 1.0, 1.0
        while t_cdf(lo, df) > p:
            lo, step = lo - step * 2.0, step * 2.0
            if math.isinf(lo):
                raise ArithmeticError(f"t_ppf({p}, {df}) has no finite lower bracket")
        out.append(_root(p, df, lo, hi))
    return out
