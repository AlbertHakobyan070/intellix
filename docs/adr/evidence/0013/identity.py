import sys; sys.path.insert(0, "A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad/adr13")
import numpy as np
from scipy.stats import kstat
from flags import g1, g1_within
def g1_within_kstat(arms):
    arms = [np.asarray(a, float) for a in arms if len(a) >= 3]
    n = np.array([a.size for a in arms])
    k3 = np.average([kstat(a, 3) for a in arms], weights=n - 2)
    k2 = np.average([kstat(a, 2) for a in arms], weights=n - 1)
    return float(k3 / k2**1.5)
rng = np.random.default_rng(5)
for _ in range(5):
    x = rng.lognormal(0, 1, int(rng.integers(5, 40)))
    assert abs(g1([x][0]) - g1_within([x])) < 1e-9 and abs(g1_within([x]) - g1_within_kstat([x])) < 1e-9
arms = [rng.lognormal(0, 1, 7), rng.normal(0, 1, 12) + 3, rng.exponential(1, 4)]
print("one-arm identity holds; k=3:", round(g1_within(arms), 9), round(g1_within_kstat(arms), 9))
