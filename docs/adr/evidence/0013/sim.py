"""Seeded: skew_severe candidates A pooled G1, B max per-arm |G1| (arms n>=5), C pooled G1 of arm-mean residuals,
D pooled G1 of arm-median residuals. Two-stage: n_min<30 and flag -> Brunner-Munzel (t approx), else Welch."""
import numpy as np
from scipy import stats
R = 4000

def G1(x):  # bias-adjusted Fisher G1 along axis 1 (scipy skew(bias=False))
    return stats.skew(x, axis=1, bias=False)

def flags(arms):
    pooled = np.concatenate(arms, axis=1)
    A = np.abs(G1(pooled)) > 2
    per = [np.abs(G1(a)) for a in arms if a.shape[1] >= 5]
    B = np.max(per, axis=0) > 2 if per else np.zeros(len(pooled), bool)
    C = np.abs(G1(np.concatenate([a - a.mean(1, keepdims=True) for a in arms], axis=1))) > 2
    D = np.abs(G1(np.concatenate([a - np.median(a, 1, keepdims=True) for a in arms], axis=1))) > 2
    return {"A_pooled": A, "B_maxarm": B, "C_resid_mean": C, "D_resid_median": D}

DIST = {
    "normal": lambda r, s: r.normal(0, 1, s),
    "lognorm1": lambda r, s: (r.lognormal(0, 1, s) - np.exp(0.5)) / np.sqrt((np.e - 1) * np.e),
    "exp": lambda r, s: r.exponential(1, s) - 1,
    "t3": lambda r, s: r.standard_t(3, s) / np.sqrt(3),
}

def draw(seed, dist, ns, shifts):
    r = np.random.default_rng(seed)
    return [DIST[dist](r, (R, n)) + d for n, d in zip(ns, shifts)]

def s1():
    print("== S1 flag rate vs location shift delta (SD units); k=3 shifts 0, delta, 2*delta")
    for dist, ns in [("normal", (15, 15)), ("normal", (40, 15)), ("normal", (25, 8)), ("lognorm1", (15, 15)), ("lognorm1", (40, 15)),
                     ("exp", (20, 10)), ("normal", (12, 12, 12))]:
        for delta in (0, 0.5, 1, 2, 3):
            sh = [0, delta] if len(ns) == 2 else [0, delta, 2 * delta]
            f = flags(draw(101, dist, ns, sh))
            print(f"{dist:8s} n={ns} delta={delta}: " + " ".join(f"{k}={v.mean():.3f}" for k, v in f.items()))

def s2_s3():
    print("== S2/S3 two-stage rejection rate at alpha 0.05 (two arms); delta 0 = type I under identical distributions")
    for dist, ns in [("normal", (10, 10)), ("normal", (25, 8)), ("lognorm1", (10, 10)), ("lognorm1", (25, 8)), ("lognorm1", (15, 15)),
                     ("exp", (15, 15)), ("t3", (12, 12)), ("lognorm1", (6, 6))]:
        for delta in (0, 0.5, 1.0):
            a, b = draw(202, dist, ns, [0, delta])
            pw = stats.ttest_ind(a, b, axis=1, equal_var=False).pvalue < 0.05
            pb = stats.brunnermunzel(a, b, axis=1).pvalue < 0.05
            f = flags([a, b])
            out = [f"welch={pw.mean():.4f} bm={pb.mean():.4f}"]
            for k, v in f.items():
                use = np.where(v & (min(ns) < 30), pb, pw)
                cond = f"{use[v].mean():.3f}|{use[~v].mean():.3f}" if v.any() and (~v).any() else "-"
                out.append(f"{k}: flag={v.mean():.3f} rej={use.mean():.4f} cond(flag|noflag)={cond}")
            print(f"{dist:8s} n={ns} delta={delta}: " + " ; ".join(out))

def s4():
    print("== S4 P(|G1|>2) one sample of size n; and max over k arms of n=10 (normal)")
    r = np.random.default_rng(303)
    for dist in ("normal", "t3", "exp", "lognorm1"):
        print(dist, {n: round(float((np.abs(G1(DIST[dist](r, (20000, n)))) > 2).mean()), 4) for n in (5, 8, 10, 15, 20, 30, 60)})
    for k in (2, 3, 5, 10):
        arms = [DIST["normal"](r, (20000, 10)) for _ in range(k)]
        f = flags(arms)
        print(f"normal k={k} n=10 each:", {kk: round(float(v.mean()), 4) for kk, v in f.items()})
    for k in (2, 3, 5):
        arms = [DIST["lognorm1"](r, (20000, 10)) for _ in range(k)]
        f = flags(arms)
        print(f"lognorm1 k={k} n=10 each:", {kk: round(float(v.mean()), 4) for kk, v in f.items()})
    print("bias-adjusted G1 ceiling at n:", {n: round((n - 2) / np.sqrt(n - 1) * np.sqrt(n * (n - 1)) / (n - 2), 3) for n in (4, 5, 6, 8)})

def s5():
    print("== S5 scale-only difference (null of equal location): normal sd 1 vs sd 4, lognorm sigma .5 vs 1.5 (equal medians)")
    r = np.random.default_rng(404)
    for name, a, b in [("normal sd1 x40 / sd4 x15", r.normal(0, 1, (R, 40)), r.normal(0, 4, (R, 15))),
                       ("normal sd1 x15 / sd4 x15", r.normal(0, 1, (R, 15)), r.normal(0, 4, (R, 15))),
                       ("lognorm .5 x40 / 1.5 x15", r.lognormal(0, .5, (R, 40)), r.lognormal(0, 1.5, (R, 15)))]:
        print(name, {k: round(float(v.mean()), 3) for k, v in flags([a, b]).items()})

if __name__ == "__main__":
    s1(); s2_s3(); s4(); s5()
