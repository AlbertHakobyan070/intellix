"""Judge (build-cost lens): recompute the three candidates on every golden; float shift invariance; edge cases. Read-only on the repo."""
import importlib.util, io, pathlib
import numpy as np, pandas as pd, yaml
from scipy.stats import kstat, skew
ROOT = pathlib.Path("A:/DS_Agents/app")
spec = importlib.util.spec_from_file_location("design", ROOT / "images/ds-py/dsa_kernel/design.py")
d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d)
g1 = d.g1_or_none

def C(groups):   # P1: arm-mean residuals, arms >= 2
    kept = [np.asarray(g, float) for g in groups if np.asarray(g).size >= 2]
    r = np.concatenate([g - g.mean() for g in kept]) if kept else np.empty(0)
    return None if r.size < 5 else g1(r)

def W(groups):   # P2: G1_w, arms >= 3
    A = [np.asarray(g, float) for g in groups if np.asarray(g).size >= 3]
    if sum(a.size for a in A) < 5: return None
    k2 = sum((a.size - 1) * kstat(a, 2) for a in A) / sum(a.size - 1 for a in A)
    if k2 <= 0: return None
    k3 = sum((a.size - 2) * kstat(a, 3) for a in A) / sum(a.size - 2 for a in A)
    g = k3 / k2 ** 1.5
    return g if np.isfinite(g) else None

def D(groups):   # P3: arm-median residuals, all arms
    r = np.concatenate([np.asarray(g, float) - np.median(g) for g in groups if len(g)])
    return None if r.size < 5 else g1(r)

def f(g): return None if g is None else abs(g) > 2
def r3(g): return None if g is None else round(g, 3)

print("== goldens, unpaired numeric with arms ==")
for gp in sorted((ROOT / "cookbooks/stats/goldens").glob("*.yaml")):
    G = yaml.safe_load(gp.read_text(encoding="utf-8")); p = dict(G.get("params") or {})
    data = (G.get("inputs") or {}).get("data") or {}
    if p.get("paired"): continue
    frame = pd.read_csv(ROOT / data["path"]) if "path" in data else pd.read_csv(io.StringIO(data["csv"])) if "csv" in data else None
    if frame is None: continue
    if p.get("layout") == "wide":
        groups = [frame[c].dropna().to_numpy() for c in p["value_columns"]]
    else:
        y, a = p.get("outcome_column"), p.get("arm_column")
        sub = frame[[c for c in (a, y) if c]].dropna()
        if not pd.api.types.is_numeric_dtype(sub[y]): print(gp.stem, "non-numeric"); continue
        groups = [v[y].to_numpy() for _, v in sub.groupby(a)] if a else [sub[y].to_numpy()]
    pooled = np.concatenate(groups).astype(float)
    if np.unique(pooled).size <= 2: continue
    rule = ((G.get("expect") or {}).get("method_choices") or {}).get("select", {}).get("rule_id")
    pg = None if pooled.size < 5 else g1(pooled)
    print(f"{gp.stem:28s} n={[len(g) for g in groups]} rule={rule} pooled={r3(pg)}:{f(pg)} C={r3(C(groups))}:{f(C(groups))} "
          f"W={r3(W(groups))}:{f(W(groups))} D={r3(D(groups))}:{f(D(groups))}")

print("== fixtures ==")
for name in ("trap15.csv", "hetero_null55.csv", "revenue_int30.csv"):
    fr = pd.read_csv(ROOT / "tests/fixtures/stats" / name)
    groups = [v["y"].to_numpy() for _, v in fr.groupby("arm")]
    pooled = np.concatenate(groups).astype(float)
    print(name, "pooled", r3(g1(pooled)), "C", r3(C(groups)), "W", r3(W(groups)), "D", r3(D(groups)))

print("== float shift invariance (non-integer data, even arm sizes, c = 0.1, 1e3, 1e9) ==")
rng = np.random.default_rng(13)
a, b = rng.lognormal(0, 1, 12), rng.lognormal(0, 1, 8)
for name, fn in (("C", C), ("W", W), ("D", D)):
    base = fn([a, b])
    vals = [fn([a, b + c]) for c in (0.1, 1e3, 1e9)]
    print(name, "base", repr(base), "bit-equal", [v == base for v in vals], "absdiff", [None if v is None else abs(v - base) for v in vals])

print("== current pooled helper on a string outcome via outcome_and_arms (baseline) ==")
fr = pd.DataFrame({"arm": list("aaabbb"), "y": ["x", "y", "z", "x", "y", "w"]})
print(d.outcome_and_arms(fr, {"arm_column": "arm", "outcome_column": "y"})[0])
print("P1 helper on string groups:")
try:
    C([fr.y[fr.arm == "a"].to_numpy(), fr.y[fr.arm == "b"].to_numpy()]); print("ok")
except Exception as e:
    print("raises", type(e).__name__, e)

print("== P1 section-7 invariance claim vs the pooled NumericSummary of the outcome column ==")
fr = pd.read_csv(ROOT / "tests/fixtures/stats/revenue_int30.csv"); fr2 = fr.copy(); fr2.loc[fr2.arm == fr2.arm.iloc[-1], "y"] += 1000
print("pooled mean", fr.y.mean(), "->", fr2.y.mean(), "q50", fr.y.median(), "->", fr2.y.median())

print("== constant-but-different arms (a: 1,1,1  b: 2,2,2,2) ==")
grp = [np.array([1., 1, 1]), np.array([2., 2, 2, 2])]
print("pooled", f(g1(np.concatenate(grp))), "C", C(grp), "W", W(grp), "D", D(grp))
print("== one arm with one value, other with 5: a=[7], b=1..4,40 ==")
grp = [np.array([7.]), np.array([1., 2, 3, 4, 40])]
print("pooled", r3(g1(np.concatenate(grp))), "C", r3(C(grp)), "W", r3(W(grp)), "D", r3(D(grp)))
print("== near-cut: does W exceed the single-sample Dalen ceiling? max |W| over 20000 lognormal 5/5 ==")
m = 0
for _ in range(20000):
    w = W([rng.lognormal(0, 2, 5), rng.lognormal(0, 2, 5)]); m = max(m, abs(w or 0))
print("max|W| 5/5", round(m, 3), "single-sample n=10 ceiling", round((10 - 2) / np.sqrt(9) * np.sqrt(90) / 8, 3))
