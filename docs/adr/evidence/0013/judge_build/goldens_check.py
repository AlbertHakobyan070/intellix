import io, contextlib, sys, numpy as np, pandas as pd
sys.path.insert(0, "A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad/adr13/judge_build")
with contextlib.redirect_stdout(io.StringIO()):
    import verify as V
a = np.linspace(-1, 1, 80)
for c in (0, 4, 6, 10):
    b = np.linspace(-1, 1, 10) + c
    print("P1 golden c", c, "pooled", round(V.g1(np.concatenate([a, b])), 3), "C", V.C([a, b]), "W", V.W([a, b]), "D", V.D([a, b]))
fr = pd.read_csv("A:/DS_Agents/app/tests/fixtures/stats/revenue_int30.csv")
lv = sorted(fr.arm.unique()); fr2 = fr.copy(); fr2.loc[fr2.arm == lv[1], "y"] += 1000
for name, f in (("orig", fr), ("+1000", fr2)):
    out, _ = V.d.outcome_and_arms(f, {"arm_column": "arm", "outcome_column": "y"})
    g = [v.y.to_numpy() for _, v in f.groupby("arm")]
    print("P3 golden", name, "current flag", out["skew_severe"], "pooled", round(V.g1(f.y.to_numpy()), 3), "C", V.C(g), "W", V.W(g), "D", V.D(g))
