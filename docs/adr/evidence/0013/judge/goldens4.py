"""Judge: the four flags on every unpaired golden with an arm column; plus the NumericSummary check of P1's invariance test."""
import io, pathlib, sys
import numpy as np, pandas as pd, yaml
sys.path.insert(0, str(pathlib.Path(__file__).parent)); from flags4 import RULES
ROOT = pathlib.Path("A:/DS_Agents/app")
for gp in sorted((ROOT / "cookbooks/stats/goldens").glob("*.yaml")):
    G = yaml.safe_load(gp.read_text(encoding="utf-8")); p = G.get("params") or {}
    data = (G.get("inputs") or {}).get("data") or {}
    if p.get("paired"): continue
    fr = pd.read_csv(ROOT / data["path"]) if "path" in data else pd.read_csv(io.StringIO(data["csv"])) if "csv" in data else None
    if fr is None: continue
    if p.get("layout") == "wide":
        gs = [fr[c].dropna().astype(float).to_numpy() for c in p["value_columns"]]
    else:
        y, a = p.get("outcome_column"), p.get("arm_column")
        if a is None or not pd.api.types.is_numeric_dtype(fr[y]) or fr[y].nunique() <= 2: continue
        f = fr[[a, y]].dropna(); gs = [v[y].astype(float).to_numpy() for _, v in f.groupby(a)]
    rule = ((G.get("expect") or {}).get("method_choices") or {}).get("select", {}).get("rule_id")
    cells = []
    for k, fn in RULES.items():
        b, g = fn(gs); cells.append(f"{k}={b}({'-' if g is None else f'{g:.3f}'})")
    print(f"{gp.stem:28s} n={[g.size for g in gs]} rule={rule}  " + "  ".join(cells))
# P1's proposed invariance test: "profile equal field by field after adding a constant to one arm"
fr = pd.read_csv(ROOT / "tests/fixtures/stats/revenue_int30.csv")
print(fr.columns.tolist())
a = fr.columns[0]; y = fr.columns[1]
s = fr.copy(); s.loc[s[a] == s[a].unique()[1], y] += 1000
for name, f in (("orig", fr), ("+1000 arm2", s)):
    v = f[y].astype(float); print(name, "pooled NumericSummary mean %.2f std %.2f q50 %.2f q75 %.2f n_unique %d" % (v.mean(), v.std(), v.median(), v.quantile(.75), v.nunique()))
