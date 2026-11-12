"""H: pooled within-arm k-statistics (k3 per arm unbiased, df-weighted; k2 = SS/(N-k)) vs plain resid G1; arms with n>=3 only."""
import sys; sys.path.insert(0, "A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad/adr13")
import numpy as np
from flags import pooled, resid
def k3flag(arms):
    arms = [a for a in arms if a.size >= 3]
    if sum(a.size for a in arms) < 5: return None
    r = [a - a.mean() for a in arms]; n = np.array([a.size for a in arms])
    k3 = np.array([m * np.sum(x**3) / ((m - 1) * (m - 2)) for m, x in zip(n, r)])
    k3p = np.sum((n - 2) * k3) / np.sum(n - 2); k2 = sum(np.sum(x**2) for x in r) / (n.sum() - len(arms))
    return None if k2 <= 0 else abs(k3p / k2**1.5) > 2
F = {"pooled": pooled, "resid": resid, "resid_k3": k3flag}; R = 2000
def run(label, make, seed):
    rng = np.random.default_rng(seed); h = dict.fromkeys(F, 0); nn = dict.fromkeys(F, 0)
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
        for n in (5, 8, 10, 29):
            run(f"{gl} k={k} n={n}", lambda r, g=g, k=k, n=n: [g(r, n) for _ in range(k)], 1000 * k + n)
x = [np.array([1, 2, 3, 4, 5.]), np.array([6, 7, 8, 9, 40.])]
print("tiny_skew5 resid_k3:", k3flag(x))
