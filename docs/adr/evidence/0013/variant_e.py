"""E: pooled G1 of arm-standardised residuals (arm mean, arm sd ddof=1; arms with >=2 values and sd>0). Same seeds as sim.py/hetero_k3.py."""
import importlib.util, io, pathlib
import numpy as np, pandas as pd, yaml
from scipy import stats
ROOT = pathlib.Path("A:/DS_Agents/app")
spec = importlib.util.spec_from_file_location("design", ROOT / "images/ds-py/dsa_kernel/design.py")
d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d)
def E_vec(arms):
    z = [(a - a.mean(1, keepdims=True)) / a.std(1, ddof=1, keepdims=True) for a in arms]
    return np.abs(stats.skew(np.concatenate(z, 1), axis=1, bias=False)) > 2
def D_vec(arms):
    return np.abs(stats.skew(np.concatenate([a - np.median(a, 1, keepdims=True) for a in arms], 1), axis=1, bias=False)) > 2
def A_vec(arms):
    return np.abs(stats.skew(np.concatenate(arms, 1), axis=1, bias=False)) > 2
# goldens
for gp in sorted((ROOT / "cookbooks/stats/goldens").glob("*.yaml")):
    G = yaml.safe_load(gp.read_text(encoding="utf-8")); p = G.get("params") or {}
    data = (G.get("inputs") or {}).get("data") or {}
    if p.get("paired") or p.get("layout") != "long" or not p.get("arm_column"): continue
    f = pd.read_csv(ROOT / data["path"]) if "path" in data else pd.read_csv(io.StringIO(data["csv"]))
    a, y = p["arm_column"], p["outcome_column"]
    f = f[[a, y]].dropna()
    if not pd.api.types.is_numeric_dtype(f[y]) or f[y].nunique() <= 2: continue
    zs = [ (g[y].to_numpy(float) - g[y].mean()) / g[y].std(ddof=1) for _, g in f.groupby(a) if len(g) >= 2 and g[y].std(ddof=1) > 0]
    z = np.concatenate(zs) if zs else np.array([])
    ge = d.g1_or_none(z) if z.size >= 5 else None
    print("GOLDEN", gp.stem, "E_G1", None if ge is None else round(ge, 3), "E_flag", None if ge is None else abs(ge) > 2)
R = 4000
DIST = {"normal": lambda r, s: r.normal(0, 1, s), "lognorm1": lambda r, s: r.lognormal(0, 1, s), "exp": lambda r, s: r.exponential(1, s),
        "t3": lambda r, s: r.standard_t(3, s)}
for dist, ns in [("lognorm1", (15, 15)), ("lognorm1", (40, 15)), ("exp", (20, 10)), ("t3", (12, 12)), ("normal", (12, 12, 12))]:
    r = np.random.default_rng(101)
    arms = [DIST[dist](r, (R, n)) for n in ns]
    print("NULL", dist, ns, "A", A_vec(arms).mean().round(3), "D", D_vec(arms).mean().round(3), "E", E_vec(arms).mean().round(3))
r = np.random.default_rng(303)
for k in (2, 3, 5, 10):
    arms = [r.normal(0, 1, (20000, 10)) for _ in range(k)]
    print("normal k", k, "n10 E", E_vec(arms).mean().round(4), "D", D_vec(arms).mean().round(4))
for k in (2, 3, 5):
    arms = [r.lognormal(0, 1, (20000, 10)) for _ in range(k)]
    print("lognorm k", k, "n10 A", A_vec(arms).mean().round(4), "E", E_vec(arms).mean().round(4), "D", D_vec(arms).mean().round(4))
for n in (5, 6, 8):
    arms = [r.lognormal(0, 1, (20000, n)) for _ in range(2)]
    print("lognorm 2 arms n", n, "A", A_vec(arms).mean().round(4), "E", E_vec(arms).mean().round(4), "D", D_vec(arms).mean().round(4))
r = np.random.default_rng(505)
for sds, n in [((1, 1, 4), 12), ((1, 1, 4), 25), ((1, 1, 1, 1, 4), 10)]:
    arms = [r.normal(0, sd, (20000, n)) for sd in sds]
    print("hetero normal", sds, n, "A", A_vec(arms).mean().round(4), "D", D_vec(arms).mean().round(4), "E", E_vec(arms).mean().round(4))
r = np.random.default_rng(404)
a, b = r.lognormal(0, .5, (R, 40)), r.lognormal(0, 1.5, (R, 15))
print("lognorm .5x40/1.5x15", "A", A_vec([a, b]).mean().round(3), "D", D_vec([a, b]).mean().round(3), "E", E_vec([a, b]).mean().round(3))
# two-stage power/type I for E vs A vs D (BM t-approx when flag and n_min<30, else Welch)
for dist, ns in [("lognorm1", (15, 15)), ("lognorm1", (25, 8)), ("exp", (15, 15)), ("lognorm1", (10, 10))]:
    for delta in (0, 0.5, 1.0):
        r = np.random.default_rng(202)
        sd = {"lognorm1": np.sqrt((np.e - 1) * np.e), "exp": 1.0}[dist]
        a = DIST[dist](r, (R, ns[0])); b = DIST[dist](r, (R, ns[1])) + delta * sd
        pw = stats.ttest_ind(a, b, axis=1, equal_var=False).pvalue < .05
        pb = stats.brunnermunzel(a, b, axis=1).pvalue < .05
        res = {k: np.where(f(([a, b])), pb, pw).mean().round(4) for k, f in (("A", A_vec), ("D", D_vec), ("E", E_vec))}
        print("2STAGE", dist, ns, delta, "flagE", E_vec([a, b]).mean().round(3), res)
