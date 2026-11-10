"""G: zresid vs the others on the steering, k-inflation and sensitivity cases (same seeds as sim_steer for the shared rows)."""
import sys; sys.path.insert(0, "A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad/adr13")
import numpy as np
from flags import pooled, perarm, resid, zresid
F = {"pooled": pooled, "perarm": perarm, "resid": resid, "zresid": zresid}; R = 2000
def run(label, make, seed):
    rng = np.random.default_rng(seed); h = {k: 0 for k in F}; nn = {k: 0 for k in F}
    for _ in range(R):
        arms = make(rng)
        for k, f in F.items():
            v = f(arms)
            if v is not None: nn[k] += 1; h[k] += v
    print(f"{label}: " + " ".join(f"{k}={h[k]/max(nn[k],1):.3f}" for k in F), flush=True)
G = {"normal": lambda r, n: r.normal(0, 1, n), "t3": lambda r, n: r.standard_t(3, n), "lognormal0.5": lambda r, n: r.lognormal(0, 0.5, n),
     "lognormal1": lambda r, n: r.lognormal(0, 1, n)}
for gl, g in G.items():
    for k in (2, 5):
        for n in (5, 10, 29):
            run(f"{gl} k={k} n={n}", lambda r, g=g, k=k, n=n: [g(r, n) for _ in range(k)], 1000 * k + n)
for d in (0, 2, 4):
    run(f"lognormal1 (20,20) shift={d}", lambda r, d=d: [r.lognormal(0, 1, 20), r.lognormal(0, 1, 20) + d], 100 + d)
for c in (1, 4, 10):
    run(f"lognormal1 (20,20) arm b x{c}", lambda r, c=c: [r.lognormal(0, 1, 20), c * r.lognormal(0, 1, 20)], 70)
run("normal (100,8) shift 8", lambda r: [r.normal(0, 1, 100), r.normal(8, 1, 8)], 58)
run("one skewed arm: normal 20 + lognormal1 20", lambda r: [r.normal(0, 1, 20), r.lognormal(0, 1, 20)], 90)
run("one skewed arm of 5: normal 25,25,25 + lognormal1 5", lambda r: [r.normal(0, 1, 25), r.normal(0, 1, 25), r.normal(0, 1, 25), r.lognormal(0, 1, 5)], 91)
