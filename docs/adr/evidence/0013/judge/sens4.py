"""Judge: flag rates of the four rules (same replicates for all): small arms, k arms, unequal spreads, scale effect. Seeded."""
import sys, pathlib
import numpy as np
sys.path.insert(0, str(pathlib.Path(__file__).parent)); from flags4 import RULES
R = int(sys.argv[1]) if len(sys.argv) > 1 else 10000
def rate(gen, sizes, seed):
    rng = np.random.default_rng(seed); c = {k: 0 for k in RULES}
    for _ in range(R):
        gs = [gen(rng, i, n) for i, n in enumerate(sizes)]
        for k, fn in RULES.items(): c[k] += bool(fn(gs)[0])
    return "  ".join(f"{k}={v / R:.4f}" for k, v in c.items())
norm = lambda r, i, n: r.normal(0, 1, n)
ln = lambda r, i, n: r.lognormal(0, 1, n)
ex = lambda r, i, n: r.exponential(1, n)
cases = [
 ("normal 5/5", norm, [5, 5]), ("normal 8/8", norm, [8, 8]), ("normal 5x5arms", norm, [5]*5), ("normal 8x10arms", norm, [8]*10),
 ("lognormal 5/5", ln, [5, 5]), ("lognormal 6/6", ln, [6, 6]), ("lognormal 8/8", ln, [8, 8]), ("lognormal 9/5", ln, [9, 5]),
 ("exp 5/5", ex, [5, 5]), ("exp 8/8", ex, [8, 8]),
 ("normal sd1x40 sd4x15", lambda r, i, n: r.normal(0, [1, 4][i], n), [40, 15]),
 ("normal sd1,1,4 x12", lambda r, i, n: r.normal(0, [1, 1, 4][i], n), [12]*3),
 ("normal sd1x4,4 x10", lambda r, i, n: r.normal(0, [1, 1, 1, 1, 4][i], n), [10]*5),
 ("normal sd1x8 sd3x8", lambda r, i, n: r.normal(0, [1, 3][i], n), [8, 8]),
 ("lognormal arm2 x4 (scale effect) 15/15", lambda r, i, n: r.lognormal(0, 1, n) * [1, 4][i], [15, 15]),
 ("normal x40 + lognormal x15", lambda r, i, n: r.normal(0, 1, n) if i == 0 else r.lognormal(0, 1, n), [40, 15]),
 ("singletons: lognormal 8 + three arms of 1", ln, [8, 1, 1, 1]),
]
for j, (name, g, s) in enumerate(cases):
    print(f"{name:42s} {rate(g, s, 1000 + j)}", flush=True)
