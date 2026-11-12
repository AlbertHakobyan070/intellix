# Judge (statistical validity): re-check the ADR-13 candidates against pooled G1 with the REAL table routing.
# A pooled G1; B max per-arm |G1| (arms n>=5); C arm-mean residual G1 (scipy, N df); W G1_w (k-statistics); D arm-median residual G1.
# Routing (test_selector.csv): flag and n_min<10 -> studentized permutation BM; flag and n_min<30 -> asymptotic BM; else Welch.
import sys
import numpy as np
from scipy import stats
CUT = 2.0
def G1(x):
    return stats.skew(x, axis=1, bias=False)
def gw(arms):
    r = [a - a.mean(1, keepdims=True) for a in arms]
    n = np.array([a.shape[1] for a in arms], float)
    k3 = np.stack([m * (x**3).sum(1) / ((m - 1) * (m - 2)) for m, x in zip(n, r)], 1)
    k2 = sum((x**2).sum(1) for x in r) / (n.sum() - len(arms))
    return (k3 * (n - 2)).sum(1) / (n - 2).sum() / k2**1.5
def flags(arms):
    per = [np.abs(G1(a)) for a in arms if a.shape[1] >= 5]
    return {"A": np.abs(G1(np.concatenate(arms, 1))) > CUT,
            "B": (np.max(per, 0) > CUT) if per else np.zeros(arms[0].shape[0], bool),
            "C": np.abs(G1(np.concatenate([a - a.mean(1, keepdims=True) for a in arms], 1))) > CUT,
            "W": np.abs(gw(arms)) > CUT,
            "D": np.abs(G1(np.concatenate([a - np.median(a, 1, keepdims=True) for a in arms], 1))) > CUT}
def bm_stat(x, y):
    n1, n2 = x.shape[-1], y.shape[-1]
    rc = stats.rankdata(np.concatenate([x, y], -1), axis=-1)
    rx, ry = stats.rankdata(x, axis=-1), stats.rankdata(y, axis=-1)
    r1, r2 = rc[..., :n1], rc[..., n1:]
    m1, m2 = r1.mean(-1), r2.mean(-1)
    s1 = ((r1 - rx - m1[..., None] + (n1 + 1) / 2) ** 2).sum(-1) / (n1 - 1)
    s2 = ((r2 - ry - m2[..., None] + (n2 + 1) / 2) ** 2).sum(-1) / (n2 - 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        w = n1 * n2 * (m2 - m1) / ((n1 + n2) * np.sqrt(n1 * s1 + n2 * s2))
    return np.nan_to_num(w, nan=0.0)
def perm_bm_p(a, b, P, rng):
    n1 = a.shape[1]
    z = np.concatenate([a, b], 1)
    N = z.shape[1]
    t0 = np.abs(bm_stat(a, b))
    cnt = np.zeros(len(a))
    for _ in range(P // 100):
        idx = np.argsort(rng.random((100, N)), 1)
        zp = z[:, idx]
        t = np.abs(bm_stat(zp[..., :n1], zp[..., n1:]))
        cnt += (t >= t0[:, None] - 1e-12).sum(1)
    return (1 + cnt) / (P + 1)
def pvals(a, b, rng, P=500):
    nmin = min(a.shape[1], b.shape[1])
    pw = stats.ttest_ind(a, b, axis=1, equal_var=False).pvalue
    pb = perm_bm_p(a, b, P, rng) if nmin < 10 else stats.brunnermunzel(a, b, axis=1).pvalue
    return pw, np.where(np.isfinite(pb), pb, 1.0)
DIST = {"normal": lambda r, s: r.normal(0, 1, s),
        "lognorm1": lambda r, s: (r.lognormal(0, 1, s) - np.exp(.5)) / np.sqrt((np.e - 1) * np.e),
        "exp": lambda r, s: r.exponential(1, s) - 1,
        "t3": lambda r, s: r.standard_t(3, s) / np.sqrt(3)}
def t1_goldens():
    print("== T1 deterministic goldens")
    import pandas as pd
    a0, b0 = np.linspace(-1, 1, 80), np.linspace(-1, 1, 10)
    for c in (0, 4, 6, 10):
        arms = [a0[None], (b0 + c)[None]]
        fl = flags(arms)
        print(f"golden_shift c={c}: " + " ".join(f"{k}={bool(v[0])}" for k, v in fl.items()),
              f"| A G1={G1(np.concatenate(arms, 1))[0]:.3f} W G1={gw(arms)[0]:.3f}")
    df = pd.read_csv("A:/DS_Agents/app/tests/fixtures/stats/revenue_int30.csv")
    a = df.loc[df.arm == "a", "y"].to_numpy(float)
    b = df.loc[df.arm == "b", "y"].to_numpy(float)
    for c in (0.0, 1000.0, 1000.37, 1e6 + 0.37, 1e9 + 0.37, 1e13 + 0.37):
        arms = [a[None], (b + c)[None]]
        vals = {"A": G1(np.concatenate(arms, 1))[0], "C": G1(np.concatenate([x - x.mean() for x in arms], 1))[0],
                "W": gw(arms)[0], "D": G1(np.concatenate([x - np.median(x) for x in arms], 1))[0]}
        print(f"revenue_int30 b+{c!r}: " + " ".join(f"{k}={v!r}" for k, v in vals.items()))
    t = [np.array([[1., 2, 3, 4, 5]]), np.array([[6., 7, 8, 9, 40]])]
    print("tiny_skew5:", {k: bool(v[0]) for k, v in flags(t).items()}, "W G1", round(float(gw(t)[0]), 3),
          "C G1", round(float(G1(np.concatenate([x - x.mean(1, keepdims=True) for x in t], 1))[0]), 3))
def t2_null():
    print("== T2 P(flag) under H0 (identical arms), R=20000")
    r = np.random.default_rng(7)
    for dist in ("normal", "t3", "lognorm1"):
        for k, n in ((1, 5), (1, 8), (1, 15), (2, 5), (2, 8), (2, 15), (2, 29), (5, 5), (5, 10), (10, 8), (20, 5)):
            arms = [DIST[dist](r, (20000, n)) for _ in range(k)]
            if k == 1:
                print(f"{dist:8s} single n={n}: P(|G1|>2)={np.mean(np.abs(G1(arms[0])) > CUT):.4f}")
                continue
            print(f"{dist:8s} k={k:2d} n={n:2d}: " + " ".join(f"{kk}={v.mean():.4f}" for kk, v in flags(arms).items()))
def t3_hetero():
    print("== T3 symmetric normal arms, unequal SDs (no skew anywhere), R=20000; then lognormal scale effect")
    r = np.random.default_rng(8)
    for name, spec in (("2 arms sd1x40/sd4x15", ((1, 40), (4, 15))), ("2 arms sd1x8/sd4x8", ((1, 8), (4, 8))),
                       ("2 arms sd1x15/sd4x5", ((1, 15), (4, 5))), ("k3 sd1,1,4 x12", ((1, 12), (1, 12), (4, 12))),
                       ("k5 sd1,1,1,1,4 x10", ((1, 10),) * 4 + ((4, 10),)), ("k5 sd1,1,1,1,4 x6", ((1, 6),) * 4 + ((4, 6),))):
        arms = [r.normal(0, s, (20000, n)) for s, n in spec]
        print(f"{name:22s}: " + " ".join(f"{k}={v.mean():.4f}" for k, v in flags(arms).items()))
    for c in (1, 4, 10):
        arms = [r.lognormal(0, 1, (20000, 20)), c * r.lognormal(0, 1, (20000, 20))]
        print(f"lognormal (20,20) arm b x{c:2d}: " + " ".join(f"{k}={v.mean():.4f}" for k, v in flags(arms).items()))
def t4_steer():
    print("== T4 common random numbers: flag rate at shift 0 -> d and share of replicates that flip, R=20000")
    r = np.random.default_rng(9)
    for ns in ((15, 15), (8, 8), (25, 6)):
        a, b = DIST["lognorm1"](r, (20000, ns[0])), DIST["lognorm1"](r, (20000, ns[1]))
        f0 = flags([a, b])
        for d in (1.0, 3.0):
            f1 = flags([a, b + d])
            print(f"lognorm1 {ns} d={d}: " + " ".join(f"{k}:{f0[k].mean():.3f}->{f1[k].mean():.3f} flip {np.mean(f0[k] != f1[k]):.4f}" for k in f0))
def t5_typeI(R):
    print(f"== T5 two-stage, REAL routing (perm BM P=500 below n_min 10), H0 identical arms, R={R}")
    for dist in ("lognorm1", "exp", "normal"):
        for ns in ((5, 5), (6, 9), (8, 8), (9, 9), (5, 25), (12, 12)):
            r = np.random.default_rng([11, ns[0], ns[1], len(dist)])
            a, b = DIST[dist](r, (R, ns[0])), DIST[dist](r, (R, ns[1]))
            fl = flags([a, b])
            pw, pb = pvals(a, b, np.random.default_rng(99))
            out = [f"welch={np.mean(pw < .05):.4f} bm={np.mean(pb < .05):.4f}"]
            for k in ("A", "B", "C", "W", "D"):
                f = fl[k]
                use = np.where(f, pb, pw)
                cf = np.mean(pb[f] < .05) if f.any() else np.nan
                cn = np.mean(pw[~f] < .05) if (~f).any() else np.nan
                out.append(f"{k}: fl={f.mean():.3f} rej={np.mean(use < .05):.4f} |f={cf:.4f} |nf={cn:.4f}")
            print(f"{dist:8s} {ns}: " + " ; ".join(out), flush=True)
def t6_power(R):
    print(f"== T6 power, lognormal, shift d SD on arm b, real routing, R={R}")
    for ns, d in (((6, 9), 1.0), ((8, 8), 1.0), ((15, 15), 0.5), ((25, 8), 0.5)):
        r = np.random.default_rng([12, ns[0], ns[1]])
        a, b = DIST["lognorm1"](r, (R, ns[0])), DIST["lognorm1"](r, (R, ns[1])) + d
        fl = flags([a, b])
        pw, pb = pvals(a, b, np.random.default_rng(98))
        print(f"{ns} d={d}: welch={np.mean(pw < .05):.3f} bm={np.mean(pb < .05):.3f} " +
              " ".join(f"{k}={np.mean(np.where(fl[k], pb, pw) < .05):.3f}" for k in ("A", "B", "C", "W", "D")), flush=True)
if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    if which in ("all", "fast"):
        t1_goldens(); t2_null(); t3_hetero(); t4_steer()
    if which in ("all", "slow"):
        t5_typeI(int(sys.argv[2]) if len(sys.argv) > 2 else 4000); t6_power(3000)
