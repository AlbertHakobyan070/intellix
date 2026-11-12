"""I: resid_k3 under location and scale effects, imbalance, one skewed arm (same seeds as sim_z for shared rows)."""
import sys; sys.path.insert(0, "A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad/adr13")
import numpy as np
from flags import pooled, resid_k3
F = {"pooled": pooled, "resid_k3": resid_k3}; R = 2000
def run(label, make, seed):
    rng = np.random.default_rng(seed); h = dict.fromkeys(F, 0)
    for _ in range(R):
        arms = make(rng)
        for k, f in F.items(): h[k] += bool(f(arms))
    print(f"{label}: " + " ".join(f"{k}={h[k]/R:.3f}" for k in F), flush=True)
for d in (0, 2, 4):
    run(f"lognormal1 (20,20) shift={d}", lambda r, d=d: [r.lognormal(0, 1, 20), r.lognormal(0, 1, 20) + d], 100 + d)
for d in (0, 2, 4):
    run(f"lognormal1 (10,10) shift={d}", lambda r, d=d: [r.lognormal(0, 1, 10), r.lognormal(0, 1, 10) + d], 200 + d)
for c in (1, 4, 10):
    run(f"lognormal1 (20,20) arm b x{c}", lambda r, c=c: [r.lognormal(0, 1, 20), c * r.lognormal(0, 1, 20)], 70)
for d in (0, 5, 8):
    run(f"normal (40,5) shift {d}", lambda r, d=d: [r.normal(0, 1, 40), r.normal(d, 1, 5)], 50 + d)
run("one skewed arm: normal 20 + lognormal1 20", lambda r: [r.normal(0, 1, 20), r.lognormal(0, 1, 20)], 90)
run("one skewed arm of 5: normal 25,25,25 + lognormal1 5", lambda r: [r.normal(0, 1, 25), r.normal(0, 1, 25), r.normal(0, 1, 25), r.lognormal(0, 1, 5)], 91)
run("normal (10,10) one outlier +8 sd in arm b", lambda r: [r.normal(0, 1, 10), np.r_[r.normal(0, 1, 9), 8.0]], 92)
