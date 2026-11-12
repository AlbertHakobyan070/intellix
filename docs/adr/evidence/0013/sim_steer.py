"""A: does the effect steer the flag? B: null false-positive and true-skew sensitivity by n and k."""
import sys; sys.path.insert(0, "A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad/adr13")
import numpy as np
from flags import FLAGS, S_STAR, MC_CUT, BOWLEY_CUT
print(f"calibration: lognormal sigma* {S_STAR:.4f} (G1=2); MC cut {MC_CUT:.4f}; Bowley cut {BOWLEY_CUT:.4f}")
R = 2000
names = list(FLAGS)
def rate(gen, sizes, shifts, seed):
    rng = np.random.default_rng(seed); hits = {k: 0 for k in names}; nn = {k: 0 for k in names}
    for _ in range(R):
        arms = [gen(rng, n) + s for n, s in zip(sizes, shifts)]
        for k in names:
            v = FLAGS[k](arms)
            if v is not None: nn[k] += 1; hits[k] += v
    return " ".join(f"{k}={hits[k]/max(nn[k],1):.3f}" for k in names)
normal = lambda r, n: r.normal(0, 1, n)
ln05 = lambda r, n: r.lognormal(0, 0.5, n)   # population G1 1.75
ln1 = lambda r, n: r.lognormal(0, 1.0, n)    # population G1 6.18
t3 = lambda r, n: r.standard_t(3, n)
print("\n== A. steering: flag rate vs shift (in SD units of N(0,1); lognormal shifts in raw units)")
for label, gen in (("normal", normal), ("lognormal0.5", ln05), ("lognormal1", ln1)):
    for sizes in ((10, 10), (20, 20), (10, 25), (25, 10)):
        for d in (0, 1, 2, 3, 4):
            print(f"{label:12s} n={sizes} shift={d}: {rate(gen, sizes, (0, d), 100 + d)}")
for sizes, shifts in (((10, 10, 10), (0, 0, 3)), ((10, 10, 10), (0, 0, 0)), ((10, 10, 10), (0, 2, 4)), ((8, 8, 8, 8, 8), (0, 0, 0, 0, 3))):
    print(f"normal k={len(sizes)} n={sizes} shifts={shifts}: {rate(normal, sizes, shifts, 7)}")
print("\n== B. null (normal, t3) false-positive and true-skew (lognormal sigma 1, and 0.75 [G1 3.3]) sensitivity, no shift")
ln075 = lambda r, n: r.lognormal(0, 0.75, n)
for label, gen in (("normal", normal), ("t3", t3), ("lognormal0.5", ln05), ("lognormal0.75", ln075), ("lognormal1", ln1)):
    for k in (2, 3, 5):
        for n in (5, 8, 10, 15, 20, 29):
            print(f"{label:13s} k={k} n={n:2d}: {rate(gen, (n,)*k, (0,)*k, 1000*k + n)}")
