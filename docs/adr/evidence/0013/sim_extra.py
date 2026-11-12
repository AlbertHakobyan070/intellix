"""E: imbalanced normal arms with a shift; F: multiplicative effect on lognormal arms."""
import sys; sys.path.insert(0, "A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad/adr13")
import numpy as np
from flags import pooled, perarm, resid, zresid
F = {"pooled": pooled, "perarm": perarm, "resid": resid, "zresid": zresid}; R = 2000
def run(label, make, seed):
    rng = np.random.default_rng(seed); h = {k: 0 for k in F}
    for _ in range(R):
        arms = make(rng)
        for k, f in F.items(): h[k] += bool(f(arms))
    print(f"{label}: " + " ".join(f"{k}={h[k]/R:.3f}" for k in F), flush=True)
for sizes in ((40, 5), (60, 6), (100, 8), (25, 25, 25, 5)):
    for d in (0, 3, 5, 8):
        run(f"normal n={sizes} last-arm shift={d}", lambda r, s=sizes, d=d: [r.normal(0, 1, n) + (d if i == len(s) - 1 else 0) for i, n in enumerate(s)], 50 + d)
for c in (1, 2, 4, 10):
    run(f"lognormal1 (20,20) arm b x{c}", lambda r, c=c: [r.lognormal(0, 1, 20), c * r.lognormal(0, 1, 20)], 70)
