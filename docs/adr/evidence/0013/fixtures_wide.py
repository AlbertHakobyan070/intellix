"""Wide fixtures read unpaired: pooled / max per-arm / residual |G1| at cut 2."""
import numpy as np, pandas as pd
from scipy.stats import skew
R = "A:/DS_Agents/app/tests/fixtures/stats/"
for f in ("paired12", "paired_skewdiff20", "paired_skewlevel20", "paired_median0_20", "paired_const12"):
    d = pd.read_csv(R + f + ".csv")
    cols = [c for c in d.columns if c in ("A", "B")]
    g = [d[c].dropna().to_numpy(float) for c in cols]
    P = abs(skew(np.concatenate(g), bias=False)); M = max(abs(skew(x, bias=False)) for x in g)
    Rr = abs(skew(np.concatenate([x - x.mean() for x in g]), bias=False))
    print(f"{f:20s} {list(d.columns)} {P:.2f} {M:.2f} {Rr:.2f} -> {P > 2} {M > 2} {Rr > 2}")
