import numpy as np
from scipy import stats
import importlib.util, sys
sys.argv = ["x"]
spec = importlib.util.spec_from_file_location("sim", "A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad/adr13/sim.py")
s = importlib.util.module_from_spec(spec); spec.loader.exec_module(s)
r = np.random.default_rng(505)
for sds, n in [((1, 1, 4), 12), ((1, 2, 4), 12), ((1, 1, 4), 25), ((1, 1, 1, 1, 4), 10)]:
    arms = [r.normal(0, sd, (20000, n)) for sd in sds]
    print("normal sds", sds, "n", n, {k: round(float(v.mean()), 4) for k, v in s.flags(arms).items()})
