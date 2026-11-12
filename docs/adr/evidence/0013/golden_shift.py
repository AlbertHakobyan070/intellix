"""Deterministic golden: two symmetric arms (a: 80 evenly spaced in [-1,1], b: 10 evenly spaced in [-1,1] + c).
Only c (the effect) changes. Pooled |G1| crosses 2 -> row flips cont2 (welch_t) -> cont2_small_skew (brunner_munzel)."""
import numpy as np
from scipy.stats import skew
a, b0 = np.linspace(-1, 1, 80), np.linspace(-1, 1, 10)
for c in (0, 1, 2, 3, 4, 6, 10):
    b = b0 + c
    P = abs(skew(np.r_[a, b], bias=False)); R = abs(skew(np.r_[a - a.mean(), b - b.mean()], bias=False))
    M = max(abs(skew(a, bias=False)), abs(skew(b, bias=False)))
    print(f"c {c:2d}: pooled {P:.3f} max-arm {M:.3f} resid {R:.3f} -> rows P:{'cont2_small_skew' if P > 2 else 'cont2'} R:{'cont2_small_skew' if R > 2 else 'cont2'}")
