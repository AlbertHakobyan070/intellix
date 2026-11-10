"""Candidate skew_severe flags. G1 via the shipped design.g1_or_none."""
import importlib.util
import numpy as np
from scipy import optimize, stats

_spec = importlib.util.spec_from_file_location("design", "A:/DS_Agents/app/images/ds-py/dsa_kernel/design.py")
design = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(design)
g1 = design.g1_or_none
CUT = 2.0

def pooled(arms):
    x = np.concatenate(arms)
    if x.size < 5: return None
    g = g1(x); return None if g is None else abs(g) > CUT

def perarm(arms, m=5):
    gs = [g1(a) for a in arms if a.size >= m]
    gs = [g for g in gs if g is not None]
    return None if not gs else max(abs(g) for g in gs) > CUT

def resid(arms):
    r = np.concatenate([a - a.mean() for a in arms])
    if r.size < 5: return None
    g = g1(r); return None if g is None else abs(g) > CUT

def medcouple(x):
    # naive O(n^2); pairs tied at the median get kernel 0 (approximation of Brys et al. 2004's tie rule)
    x = np.sort(np.asarray(x, float)); med = np.median(x)
    zp = x[x >= med] - med; zm = x[x <= med] - med
    a = zp[:, None]; b = zm[None, :]
    den = a - b
    with np.errstate(invalid="ignore", divide="ignore"):
        h = np.where(den > 0, (a + b) / den, 0.0)
    return float(np.median(h))

def bowley(x):
    q1, q2, q3 = np.quantile(x, [0.25, 0.5, 0.75])
    return 0.0 if q3 == q1 else float((q3 + q1 - 2 * q2) / (q3 - q1))

# calibration: lognormal sigma whose population G1 is 2, and that distribution's MC and Bowley
S_STAR = optimize.brentq(lambda s: (np.exp(s*s) + 2) * np.sqrt(np.exp(s*s) - 1) - 2, 0.01, 2)
_z = stats.norm.ppf([0.25, 0.5, 0.75]); _q = np.exp(S_STAR * _z)
BOWLEY_CUT = float((_q[2] + _q[0] - 2 * _q[1]) / (_q[2] - _q[0]))
_rng = np.random.default_rng(12345)
MC_CUT = float(np.mean([medcouple(_rng.lognormal(0, S_STAR, 3000)) for _ in range(3)]))

def resid_mc(arms):
    r = np.concatenate([a - np.median(a) for a in arms]); return None if r.size < 5 else abs(medcouple(r)) > MC_CUT

def resid_bowley(arms):
    r = np.concatenate([a - np.median(a) for a in arms]); return None if r.size < 5 else abs(bowley(r)) > BOWLEY_CUT

FLAGS = {"pooled": pooled, "perarm": perarm, "resid": resid, "resid_mc": resid_mc, "resid_bowley": resid_bowley}

def zresid(arms):
    # arm-standardised residuals pooled: invariant to each arm's location and scale; arms of 1 value carry no shape and are dropped
    parts = []
    for a in arms:
        if a.size < 2: continue
        s = a.std(ddof=1)
        parts.append((a - a.mean()) / s if s > 0 else np.zeros_like(a))
    if not parts: return None
    z = np.concatenate(parts)
    if z.size < 5: return None
    g = g1(z); return None if g is None else abs(g) > CUT

FLAGS["zresid"] = zresid

def g1_within(arms):
    """Pooled within-arm skewness: per-arm unbiased k3 (Fisher's k-statistic) on arms of >= 3 values, weighted by n_i - 2,
    over k2 = within-arm SS / (N - k). Invariant to any per-arm location shift. None below 5 values or with k2 == 0."""
    arms = [np.asarray(a, float) for a in arms if len(a) >= 3]
    if sum(a.size for a in arms) < 5: return None
    r = [a - a.mean() for a in arms]; n = np.array([a.size for a in arms])
    k3 = np.array([m * np.sum(x**3) / ((m - 1) * (m - 2)) for m, x in zip(n, r)])
    k2 = sum(float(np.sum(x**2)) for x in r) / (n.sum() - len(arms))
    if k2 <= 1e-18: return None
    return float(np.sum((n - 2) * k3) / np.sum(n - 2) / k2**1.5)

def resid_k3(arms):
    g = g1_within(arms); return None if g is None else abs(g) > CUT

FLAGS["resid_k3"] = resid_k3
