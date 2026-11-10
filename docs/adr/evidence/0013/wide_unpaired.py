import importlib.util, pathlib
import numpy as np, pandas as pd
ROOT = pathlib.Path("A:/DS_Agents/app")
spec = importlib.util.spec_from_file_location("design", ROOT / "images/ds-py/dsa_kernel/design.py")
d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d)
for name in ("paired12", "paired_skewdiff20", "paired_skewlevel20", "paired_median0_20", "paired_const12"):
    f = pd.read_csv(ROOT / f"tests/fixtures/stats/{name}.csv")
    out, _ = d.outcome_and_arms(f, {"value_columns": ["A", "B"], "paired": False, "declared_outcome_type": "continuous"})
    cols = [f[c].dropna().to_numpy(float) for c in ("A", "B")]
    per = [d.g1_or_none(c) for c in cols]
    gm = d.g1_or_none(np.concatenate([c - c.mean() for c in cols]))
    gd = d.g1_or_none(np.concatenate([c - np.median(c) for c in cols]))
    print(name, "current", out["skew_severe"], "pooled", round(d.g1_or_none(np.concatenate(cols)), 3), "per", [round(p, 3) for p in per],
          "B", max(abs(p) for p in per) > 2, "C", round(gm, 3), abs(gm) > 2, "D", round(gd, 3), abs(gd) > 2)
# determinism and exact shift invariance of D on revenue_int30
f = pd.read_csv(ROOT / "tests/fixtures/stats/revenue_int30.csv")
def D(fr):
    return d.g1_or_none(np.concatenate([g.y.to_numpy(float) - np.median(g.y.to_numpy(float)) for _, g in fr.groupby("arm")]))
g = f.copy(); g.loc[g.arm == "b", "y"] += 1000
print("revenue D", D(f), "after +1000 on arm b", D(g), "pooled after shift", d.g1_or_none(g.y.to_numpy(float)))
