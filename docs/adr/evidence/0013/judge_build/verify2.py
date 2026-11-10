"""Judge: kstat cancellation at realistic offsets; small-n calibration of pooled / C / W / Wc (arm-centred kstat) / D."""
import sys, numpy as np
sys.path.insert(0, "A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad/adr13/judge_build")
from scipy.stats import kstat, skew
import verify as V   # reuses C, W, D (prints its own report first)
def Wc(groups):  # W with each arm centred before kstat
    return V.W([np.asarray(g, float) - np.mean(g) for g in groups])
print("\n== one arm, y = offset + lognormal(0,1) n=30, scipy skew vs W vs Wc ==")
rng = np.random.default_rng(5); x = rng.lognormal(0, 1, 30)
for off in (0, 1e4, 1e6, 1e8):
    print(off, round(float(skew(x + off, bias=False)), 6), V.W([x + off]), Wc([x + off]))
print("\n== flag rates, 20000 reps, seed 17 ==")
rng = np.random.default_rng(17)
cells = [("LN(0,1) 5/5", lambda: [rng.lognormal(0, 1, 5) for _ in range(2)]),
         ("LN(0,1) 8/8", lambda: [rng.lognormal(0, 1, 8) for _ in range(2)]),
         ("N 5 x k=10", lambda: [rng.normal(0, 1, 5) for _ in range(10)]),
         ("N sd1x40 vs sd4x15", lambda: [rng.normal(0, 1, 40), rng.normal(0, 4, 15)])]
for name, gen in cells:
    hits = np.zeros(5); R = 20000
    for _ in range(R):
        g = gen(); p = np.concatenate(g)
        vals = [V.g1(p), V.C(g), V.W(g), Wc(g), V.D(g)]
        hits += [bool(v is not None and abs(v) > 2) for v in vals]
    print(f"{name:22s} pooled/C/W/Wc/D", np.round(hits / R, 4))
