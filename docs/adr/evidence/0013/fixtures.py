"""D: every unpaired continuous golden with k >= 2: flags under each candidate, and the row each would pick."""
import io, sys; sys.path.insert(0, "A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad/adr13")
from pathlib import Path
import numpy as np, pandas as pd, yaml
from flags import FLAGS, g1
root = Path("A:/DS_Agents/app")
def row(k, nmin, f):
    if k == 2: return "cont2_tiny_skew" if (nmin < 10 and f) else "cont2_small_skew" if (nmin < 30 and f) else "cont2"
    return "contk_small_skew" if (nmin < 30 and f) else "contk"
for p in sorted((root / "cookbooks/stats/goldens").glob("*.yaml")):
    g = yaml.safe_load(p.read_text(encoding="utf-8")); pr = g.get("params", {})
    if pr.get("paired") or pr.get("outcome_type") != "continuous" or pr.get("layout") != "long": continue
    d = g["inputs"]["data"]
    df = pd.read_csv(io.StringIO(d["csv"])) if "csv" in d else pd.read_csv(root / d["path"])
    ac, yc = pr.get("arm_column"), pr.get("outcome_column")
    if ac is None or ac not in df or yc not in df: continue
    df = df[[ac, yc]].dropna()
    if not pd.api.types.is_numeric_dtype(df[yc]) or df[yc].nunique() <= 2: continue
    arms = [df.loc[df[ac] == lv, yc].to_numpy(float) for lv in sorted(df[ac].unique(), key=str)]
    k, nmin = len(arms), min(a.size for a in arms)
    if k < 2: continue
    want = g.get("expect", {}).get("method_choices", {}).get("select", {}).get("rule_id")
    from flags import g1_within; gs = [g1(a) for a in arms]; gw = g1_within(arms); gp = g1(np.concatenate(arms)); gr = g1(np.concatenate([a - a.mean() for a in arms]))
    res = {n: f(arms) for n, f in FLAGS.items()}
    print(f"{p.stem}: k={k} n={[a.size for a in arms]} expected={want} | G1 pooled={gp:.3f} resid={gr:.3f} within_k3={gw:.3f} perarm={[None if x is None else round(x,3) for x in gs]}")
    print("    " + " ".join(f"{n}={v}->{row(k, nmin, v)}" for n, v in res.items()))
