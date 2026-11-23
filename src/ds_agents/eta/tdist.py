"""Student-t distribution functions in the stdlib (docs/contracts/M8.md section 2.2; stub, W0m-a).

Contract: `t_cdf` through the regularised incomplete beta function, the tail on the side of `x`; `t_ppf` by bracketing and
bisection; both raise `ValueError` for `df <= 0` or `p` outside (0, 1). M8-1 fills the bodies."""
from __future__ import annotations


def t_cdf(x: float, df: float) -> float:
    raise NotImplementedError("M8-1: docs/contracts/M8.md §2.2")


def t_ppf(p: float, df: float) -> float:
    raise NotImplementedError("M8-1: docs/contracts/M8.md §2.2")
