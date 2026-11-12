"""ADR-13 panel part 2: k arms, one skewed arm among unequal sizes, weak nulls, and the shipped fixtures under P, M, R."""
import io
import re
import numpy as np
import pandas as pd
from scipy import stats

REPS = 20000


def G(a):
    return stats.skew(a, axis=-1, bias=False)


def flags_k(arms):          # arms: list of (reps, n_i)
    P = np.abs(G(np.concatenate(arms, 1))) > 2
    M = np.max([np.abs(G(a)) for a in arms if a.shape[1] >= 5], 0) > 2
    R = np.abs(G(np.concatenate([a - a.mean(1, keepdims=True) for a in arms], 1))) > 2
    return P, M, R


print("A. k arms under H0 (identical arms): flag rate P / M / R")
for dist in ("normal", "lognormal"):
    for n in (8, 15, 25):
        for k in (2, 3, 5, 10):
            rng = np.random.default_rng(10 * n + k + (0 if dist == "normal" else 5000))
            arms = [rng.standard_normal((REPS, n)) for _ in range(k)]
            if dist == "lognormal":
                arms = [np.exp(a) for a in arms]
            P, M, R = flags_k(arms)
            print(f"  {dist:9s} n {n:2d} k {k:2d}: {P.mean():.3f} {M.mean():.3f} {R.mean():.3f}")

print("B. k=3, n 15 each, one arm shifted by d sd: flag rate and flips vs d=0 (P / M / R)")
for dist in ("normal", "lognormal"):
    sd = 1.0 if dist == "normal" else float(np.sqrt((np.e - 1) * np.e))
    rng = np.random.default_rng(77 if dist == "normal" else 78)
    base = [rng.standard_normal((REPS, 15)) for _ in range(3)]
    if dist == "lognormal":
        base = [np.exp(a) for a in base]
    f0 = flags_k(base)
    for d in (0.5, 1.0, 2.0):
        f = flags_k([base[0], base[1], base[2] + d * sd])
        print(f"  {dist:9s} d {d}: rate {' '.join(f'{x.mean():.3f}' for x in f)}  flips {' '.join(f'{(x != y).mean():.3f}' for x, y in zip(f, f0))}")

print("C. one arm skewed, one normal (shape differs between arms; no location effect): flag rate P / M / R")
for n1, n2, skewed in ((40, 15, "small"), (40, 15, "large"), (15, 15, "one"), (8, 8, "one")):
    rng = np.random.default_rng(n1 * 100 + n2 + len(skewed))
    a, b = rng.standard_normal((REPS, n1)), rng.standard_normal((REPS, n2))
    if skewed == "large":
        a = np.exp(a)
    else:
        b = np.exp(b)
    P, M, R = flags_k([a, b])
    print(f"  normal x{n1} vs lognormal x{n2} ({skewed} arm skewed)" if skewed != "large" else
          f"  lognormal x{n1} vs normal x{n2} (large arm skewed)", f": {P.mean():.3f} {M.mean():.3f} {R.mean():.3f}")

print("D. weak nulls (n 40 vs 15): flag rate P / M / R")
rng = np.random.default_rng(2025)
a, b = rng.standard_normal((REPS, 40)), 4 * rng.standard_normal((REPS, 15))
print("  N(0,1)x40 vs N(0,16)x15 (Welch null true):", " ".join(f"{x.mean():.3f}" for x in flags_k([a, b])))
a, b = np.exp(0.5 * rng.standard_normal((REPS, 40))), np.exp(1.5 * rng.standard_normal((REPS, 15)))
print("  LN(0,.5)x40 vs LN(0,1.5)x15 equal medians (BM null true, Welch null false):", " ".join(f"{x.mean():.3f}" for x in flags_k([a, b])))

print("E. shipped fixtures: |G1| pooled / max per arm / residual (and the flag at cut 2)")
ROOT = "A:/DS_Agents/app/"
tiny = pd.DataFrame({"arm": list("aaaaabbbbb"), "y": [1, 2, 3, 4, 5, 6, 7, 8, 9, 40]})
cfe = open(ROOT + "cookbooks/stats/goldens/contk_fallback_effect.yaml", encoding="utf-8").read()
cfe_csv = "\n".join(l.strip() for l in cfe.split("csv: |", 1)[1].splitlines() if re.match(r"^\s+\w+,[-\d.]+\s*$|^\s+arm,y\s*$", l))
cases = {"tiny_skew5 (inline)": tiny, "contk_fallback_effect (inline)": pd.read_csv(io.StringIO(cfe_csv))}
for f in ("trap15", "hetero_null55", "revenue_int30", "contk_spreads", "headers_free"):
    cases[f] = pd.read_csv(ROOT + f"tests/fixtures/stats/{f}.csv")
for name, df in cases.items():
    arm, y = ("Group", "Revenue (USD)") if name == "headers_free" else ("arm", "y")
    df = df.dropna(subset=[arm, y])
    groups = [g[y].to_numpy(float) for _, g in df.groupby(arm)]
    pooled = abs(float(G(df[y].to_numpy(float))))
    per = max(abs(float(G(g))) for g in groups if g.size >= 5)
    res = abs(float(G(np.concatenate([g - g.mean() for g in groups]))))
    print(f"  {name:32s} n {[g.size for g in groups]}: {pooled:.2f} {per:.2f} {res:.2f} -> {pooled > 2} {per > 2} {res > 2}")
