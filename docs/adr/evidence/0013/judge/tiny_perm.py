"""Judge: the cont2_tiny_skew row as shipped (n_min < 10: flag -> studentized permutation Brunner-Munzel, else Welch) under H0
(identical arms). Overall and conditional type I per selector. Permutation p: m random relabelings, (b+1)/(m+1) per tail,
two-sided = twice the smaller tail capped at 1 (M4b section 11 rule). Seeded."""
import sys
import numpy as np
from scipy.stats import ttest_ind
R = int(sys.argv[1]) if len(sys.argv) > 1 else 4000
M = 499
def g1(x):
    n = x.size
    if n < 3 or np.ptp(x) <= 1e-9 * max(1.0, np.abs(x).max()): return None
    d = x - x.mean(); m2 = (d**2).mean(); m3 = (d**3).mean()
    return np.sqrt(n * (n - 1)) / (n - 2) * m3 / m2**1.5
def fl(g, n): return False if (n < 5 or g is None) else abs(g) > 2   # null would block the row -> Welch-like; treat as no flag
def f_pooled(x, y): z = np.r_[x, y]; return fl(g1(z), z.size)
def f_mean(x, y): r = np.r_[x - x.mean(), y - y.mean()]; return fl(g1(r), r.size)
def f_median(x, y): r = np.r_[x - np.median(x), y - np.median(y)]; return fl(g1(r), r.size)
def f_w(x, y):
    k2 = []; k3 = []; w2 = []; w3 = []
    for g in (x, y):
        n = g.size; d = g - g.mean(); m2 = (d**2).mean(); m3 = (d**3).mean()
        k2.append(n / (n - 1) * m2); k3.append(n * n / ((n - 1) * (n - 2)) * m3); w2.append(n - 1); w3.append(n - 2)
    k2w = np.dot(w2, k2) / sum(w2)
    if k2w <= 1e-18: return False
    return abs(np.dot(w3, k3) / sum(w3) / k2w**1.5) > 2
RULES = {"pooled": f_pooled, "P1_mean": f_mean, "P2_G1w": f_w, "P3_median": f_median}
def bm_stat(xr, yr):
    n1, n2 = xr.shape[1], yr.shape[1]
    xi = np.argsort(np.argsort(xr, axis=1), axis=1) + 1; yi = np.argsort(np.argsort(yr, axis=1), axis=1) + 1
    xb = xr.mean(1, keepdims=True); yb = yr.mean(1, keepdims=True)
    s1 = ((xr - xi - xb + (n1 + 1) / 2) ** 2).sum(1) / (n1 - 1); s2 = ((yr - yi - yb + (n2 + 1) / 2) ** 2).sum(1) / (n2 - 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        t = n1 * n2 * (yb[:, 0] - xb[:, 0]) / ((n1 + n2) * np.sqrt(n1 * s1 + n2 * s2))
    return np.nan_to_num(t, nan=0.0)
def perm_bm_p(x, y, rng):
    z = np.r_[x, y]; n1 = x.size; N = z.size
    rz = np.argsort(np.argsort(z)) + 1.0
    t0 = bm_stat(rz[None, :n1], rz[None, n1:])[0]
    idx = np.argsort(rng.random((M, N)), axis=1); P = rz[idx]
    t = bm_stat(P[:, :n1], P[:, n1:])
    hi = ((t >= t0).sum() + 1) / (M + 1); lo = ((t <= t0).sum() + 1) / (M + 1)
    return min(1.0, 2 * min(hi, lo))
gens = {"lognormal": lambda r, n: r.lognormal(0, 1, n), "lognormal_s1.5": lambda r, n: r.lognormal(0, 1.5, n),
        "exp": lambda r, n: r.exponential(1, n)}
for j, (gname, gen) in enumerate(gens.items()):
    for k, (n1, n2) in enumerate([(5, 5), (6, 6), (8, 8), (9, 9), (9, 5), (5, 9)]):
        rng = np.random.default_rng(7000 + 10 * j + k)
        rej = {r: 0 for r in RULES}; nf = {r: 0 for r in RULES}; rejf = {r: 0 for r in RULES}; rejn = {r: 0 for r in RULES}
        welch = bmall = 0
        for _ in range(R):
            x, y = gen(rng, n1), gen(rng, n2)
            pw = ttest_ind(x, y, equal_var=False).pvalue < 0.05
            pb = perm_bm_p(x, y, rng) <= 0.05
            welch += pw; bmall += pb
            for r, f in RULES.items():
                if f(x, y): nf[r] += 1; rejf[r] += pb; rej[r] += pb
                else: rejn[r] += pw; rej[r] += pw
        cells = "  ".join(f"{r}: all={rej[r]/R:.4f} flag={nf[r]/R:.3f} rej|flag={rejf[r]/max(nf[r],1):.4f} rej|noflag={rejn[r]/max(R-nf[r],1):.4f}"
                          for r in RULES)
        print(f"{gname:15s} {n1}/{n2} welch={welch/R:.4f} permBM={bmall/R:.4f} | {cells}", flush=True)
