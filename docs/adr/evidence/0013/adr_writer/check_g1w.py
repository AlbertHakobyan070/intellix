"""ADR-0013 writer's check: the centred closed-form G1_w (the rule the ADR adopts) on fixtures and the named goldens."""
import math, numpy as np, pandas as pd
from scipy.stats import skew, kstat
F = "A:/DS_Agents/app/tests/fixtures/stats/"
TOL = 1e-9

def g1_within(groups):
    arms = [np.asarray(g, float) for g in groups]
    arms = [a for a in arms if a.size >= 3]
    n = np.array([a.size for a in arms]); N = int(n.sum())
    if N < 5: return None
    k2s, k3s = [], []
    for a in arms:
        m = a.size; d = a - a.mean()
        k2s.append(m / (m - 1) * (d**2).mean()); k3s.append(m * m / ((m - 1) * (m - 2)) * (d**3).mean())
    k2 = float(np.dot(n - 1, k2s) / (N - len(arms)))
    scale = max(1.0, max(float(np.abs(a - a.mean()).max()) for a in arms))
    if k2 <= (TOL * scale) ** 2: return None
    g = float(np.dot(n - 2, k3s) / (n - 2).sum() / k2 ** 1.5)
    return g if math.isfinite(g) else None

def pooled(groups):
    x = np.concatenate([np.asarray(g, float) for g in groups]); return float(skew(x, bias=False))

def by_arm(path):
    df = pd.read_csv(F + path); return [g["y"].to_numpy(float) for _, g in df.groupby("arm", sort=True)]

rng = np.random.default_rng(20261110)
y = rng.lognormal(0, 1, 30)
print("one-arm identity (scipy G1 vs G1_w vs raw kstat ratio) at offsets:")
for off in (0, 1e4, 1e6, 1e8):
    z = y + off
    raw = kstat(z, 3) / kstat(z, 2) ** 1.5
    print(f"  +{off:g}: scipy {skew(z, bias=False):.10f}  G1_w {g1_within([z]):.10f}  raw-kstat {raw:.6g}")

print("fixtures (pooled G1 | G1_w | G1_w with +1000 on the last arm):")
for p in ("revenue_int30.csv", "hetero_null55.csv", "contk_spreads.csv", "trap15.csv", "headers_free.csv"):
    try:
        g = by_arm(p)
    except KeyError:
        df = pd.read_csv(F + p); g = [gg.iloc[:, 1].to_numpy(float) for _, gg in df.groupby(df.columns[0], sort=True)]
    s = g[:-1] + [g[-1] + 1000]
    print(f"  {p}: {pooled(g):.3f} | {g1_within(g):.4f} | {g1_within(s):.4f}  pooled shifted {pooled(s):.3f}")
t = [np.array([1, 2, 3, 4, 5.]), np.array([6, 7, 8, 9, 40.])]
print(f"  tiny_skew5: pooled {pooled(t):.3f} | G1_w {g1_within(t):.3f}")
print("golden_shift a=linspace(-1,1,80), b=linspace(-1,1,10)+c:")
for c in (0, 4, 6, 10):
    g = [np.linspace(-1, 1, 80), np.linspace(-1, 1, 10) + c]
    print(f"  c={c}: pooled {pooled(g):.3f}  G1_w {g1_within(g):.2e}")
a = 10 * np.array([0, 1, 2, 3, 4, 6, 9, 14.])
print(f"dominant arm: own G1 {skew(a, bias=False):.3f}; G1_w k=2,3,5,10:",
      [round(g1_within([a] + [np.linspace(-0.01, 0.01, 8)] * (k - 1)), 3) for k in (2, 3, 5, 10)])
print("all arms constant but different (1,1,1 | 2,2,2,2): G1_w", g1_within([[1, 1, 1], [2, 2, 2, 2]]))
print("arms of 2 dropped: arms (2,2,4) ->", g1_within([[1, 2], [3, 5], [1, 2, 3, 9]]))
