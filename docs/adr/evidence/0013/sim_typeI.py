"""C: type I error of the two-stage procedure (flag & n_min<30 -> Brunner-Munzel, else Welch) under identical arm distributions."""
import sys; sys.path.insert(0, "A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad/adr13")
import numpy as np
from scipy import stats
from flags import pooled, perarm, resid, zresid
F = {"pooled": pooled, "perarm": perarm, "resid": resid, "zresid": zresid}
R = 6000; A = 0.05
gens = {"normal": lambda r, n: r.normal(0, 1, n), "lognormal0.75": lambda r, n: r.lognormal(0, 0.75, n),
        "lognormal1": lambda r, n: r.lognormal(0, 1, n), "exp": lambda r, n: r.exponential(1, n),
        "lognormal1.5": lambda r, n: r.lognormal(0, 1.5, n)}
for gl, gen in gens.items():
    for sizes in ((10, 10), (20, 20), (10, 25), (15, 40)):
        rng = np.random.default_rng([list(gens).index(gl), *sizes])
        pw = np.empty(R); pb = np.empty(R); fl = {k: np.zeros(R, bool) for k in F}
        for i in range(R):
            a, b = gen(rng, sizes[0]), gen(rng, sizes[1])
            pw[i] = stats.ttest_ind(a, b, equal_var=False).pvalue
            pb[i] = stats.brunnermunzel(a, b).pvalue
            for k, f in F.items(): fl[k][i] = bool(f([a, b]))
        out = [f"welch_only={np.mean(pw < A):.4f} bm_only={np.mean(pb < A):.4f}"]
        for k, m in fl.items():
            p = np.where(m, pb, pw)
            cw = np.mean(pw[~m] < A) if (~m).any() else float('nan'); cb = np.mean(pb[m] < A) if m.any() else float('nan')
            out.append(f"{k}: flag={m.mean():.3f} overall={np.mean(p < A):.4f} welch|noflag={cw:.4f} bm|flag={cb:.4f}")
        print(f"{gl:13s} n={sizes}: " + " | ".join(out), flush=True)
