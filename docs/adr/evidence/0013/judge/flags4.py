"""Judge: the four candidate flags as functions of a list of per-arm arrays (unpaired)."""
import numpy as np
from scipy.stats import skew, kstat

def g1(x):
    x = np.asarray(x, float)
    if x.size < 3 or np.ptp(x) <= 1e-9 * max(1.0, np.abs(x).max()):
        return None
    g = float(skew(x, bias=False)); return g if np.isfinite(g) else None

def fl(g, n):
    return None if (n < 5 or g is None) else abs(g) > 2

def pooled(gs):
    x = np.concatenate(gs); return fl(g1(x), x.size), g1(x)

def resid_mean(gs):          # proposal 1
    kept = [g for g in gs if g.size >= 2]
    r = np.concatenate([g - g.mean() for g in kept]) if kept else np.empty(0)
    return fl(g1(r), r.size), g1(r)

def resid_median(gs):        # proposal 3
    r = np.concatenate([g - np.median(g) for g in gs if g.size])
    return fl(g1(r), r.size), g1(r)

def g1_within(gs):           # proposal 2
    A = [g for g in gs if g.size >= 3]
    n = sum(g.size for g in A)
    if n < 5: return None, None
    w3 = np.array([g.size - 2 for g in A], float); w2 = np.array([g.size - 1 for g in A], float)
    k3 = np.array([kstat(g, 3) for g in A]); k2 = np.array([kstat(g, 2) for g in A])
    k2w = (w2 * k2).sum() / w2.sum()
    if k2w <= 1e-18: return None, None
    G = (w3 * k3).sum() / w3.sum() / k2w ** 1.5
    if not np.isfinite(G): return None, None
    return abs(G) > 2, float(G)

RULES = {"pooled": pooled, "P1_mean_resid": resid_mean, "P2_G1w": g1_within, "P3_median_resid": resid_median}
