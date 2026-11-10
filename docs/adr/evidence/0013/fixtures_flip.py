"""Read-only: current pooled flag vs candidates on every committed fixture/golden (unpaired, numeric, >2 distinct)."""
import importlib.util, io, pathlib
import numpy as np, pandas as pd, yaml
from scipy.stats import skew
ROOT = pathlib.Path("A:/DS_Agents/app")
spec = importlib.util.spec_from_file_location("design", ROOT / "images/ds-py/dsa_kernel/design.py")
d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d)

def g1(x):
    return d.g1_or_none(np.asarray(x, float))

def flag(g, n):
    return None if (n < 5 or g is None) else abs(g) > 2

def groups(frame, p):
    if p.get("layout") == "wide" or p.get("value_columns"):
        return {c: frame[c].dropna().astype(float).to_numpy() for c in p["value_columns"]}
    y, a = p["outcome_column"], p.get("arm_column")
    f = frame[[c for c in (a, y) if c]].dropna()
    if a is None:
        return {"all": f[y].astype(float).to_numpy()}
    return {str(k): v[y].astype(float).to_numpy() for k, v in f.groupby(a)}

rows = []
for gp in sorted((ROOT / "cookbooks/stats/goldens").glob("*.yaml")):
    G = yaml.safe_load(gp.read_text(encoding="utf-8"))
    p = dict(G.get("params") or {}); data = (G.get("inputs") or {}).get("data") or {}
    if "path" in data: frame = pd.read_csv(ROOT / data["path"])
    elif "csv" in data: frame = pd.read_csv(io.StringIO(data["csv"]))
    else: continue
    args = {k: p.get(k) for k in ("arm_column", "outcome_column", "unit_column", "value_columns", "paired")}
    args["declared_outcome_type"] = p.get("outcome_type")
    if p.get("layout") == "wide": args["arm_column"] = args["outcome_column"] = None
    try:
        out, arms = d.outcome_and_arms(frame, args)
    except Exception as e:
        rows.append((gp.stem, "refused " + str(e)[:40])); continue
    rule = (G.get("expect") or {}).get("method_choices", {}).get("select", {}).get("rule_id")
    if p.get("paired") or out["skew_severe"] is None and not any(True for _ in [0]):
        pass
    if p.get("paired"):
        rows.append((gp.stem, f"paired: current {out['skew_severe']} (differences; unchanged by every candidate) rule {rule}")); continue
    try:
        gr = groups(frame, p)
    except Exception as e:
        rows.append((gp.stem, f"groups err {e}")); continue
    pooled = np.concatenate(list(gr.values()))
    if np.unique(pooled).size <= 2 or out["skew_severe"] is None and g1(pooled) is None:
        rows.append((gp.stem, f"current {out['skew_severe']} (<=2 distinct/const) rule {rule}")); continue
    gp1 = g1(pooled)
    per = {k: g1(v) for k, v in gr.items() if v.size >= 5}
    per_ok = {k: v for k, v in per.items() if v is not None}
    B = None if not per_ok else max(abs(v) for v in per_ok.values()) > 2
    res_m = np.concatenate([v - v.mean() for v in gr.values() if v.size >= 2])
    res_md = np.concatenate([v - np.median(v) for v in gr.values() if v.size >= 2])
    C = flag(g1(res_m), res_m.size); D = flag(g1(res_md), res_md.size)
    rows.append((gp.stem, f"type={p.get('outcome_type')} n={ {k: v.size for k, v in gr.items()} } rule={rule} | current={out['skew_severe']} pooledG1={gp1:.3f} "
                 f"| B maxarm={B} per={ {k: (None if v is None else round(v,3)) for k, v in per.items()} } | C resid_mean={C} G1={g1(res_m) if g1(res_m) is None else round(g1(res_m),3)} "
                 f"| D resid_median={D} G1={g1(res_md) if g1(res_md) is None else round(g1(res_md),3)}"))
for r in rows: print(r[0], "::", r[1])
# M4-7p fixtures not covered above, unpaired view
for name, a, y in [("trap15.csv", "arm", "y"), ("hetero_null55.csv", "arm", "y"), ("revenue_int30.csv", "arm", "y"), ("headers_free.csv", "Group", "Revenue (USD)")]:
    f = pd.read_csv(ROOT / "tests/fixtures/stats" / name)
    gr = {str(k): v[y].dropna().astype(float).to_numpy() for k, v in f.groupby(a)}
    res = np.concatenate([v - v.mean() for v in gr.values()])
    print("FIXTURE", name, "pooled", round(g1(np.concatenate(list(gr.values()))), 3), "per", {k: round(g1(v), 3) for k, v in gr.items()}, "resid", round(g1(res), 3))
