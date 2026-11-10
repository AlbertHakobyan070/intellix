"""ADR-13 panel (validity angle): does the skew_severe flag move with the effect, and what does that do to the two-stage test.
Flags: P = |G1| pooled; M = max per-arm |G1| (arms with n>=5); R = |G1| of arm-mean-centred residuals pooled. Cut 2.
Two-stage = table: n_min<30 & flag -> Brunner-Munzel (t approx; the table's n<10 permutation version is approximated), else Welch."""
import sys
import numpy as np
from scipy import stats

REPS = int(sys.argv[1]) if len(sys.argv) > 1 else 20000
A = 0.05
LN_SD = float(np.sqrt((np.e - 1) * np.e))


def g1(x):
    return stats.skew(x, axis=1, bias=False)


def bm_p(x, y):
    nx, ny = x.shape[1], y.shape[1]
    rc = stats.rankdata(np.concatenate([x, y], 1), axis=1)
    rcx, rcy = rc[:, :nx], rc[:, nx:]
    rx, ry = stats.rankdata(x, axis=1), stats.rankdata(y, axis=1)
    mx, my = rcx.mean(1), rcy.mean(1)
    sx = ((rcx - rx - mx[:, None] + (nx + 1) / 2) ** 2).sum(1) / (nx - 1)
    sy = ((rcy - ry - my[:, None] + (ny + 1) / 2) ** 2).sum(1) / (ny - 1)
    den = nx * sx + ny * sy
    with np.errstate(divide="ignore", invalid="ignore"):
        w = nx * ny * (my - mx) / ((nx + ny) * np.sqrt(den))
        df = den ** 2 / ((nx * sx) ** 2 / (nx - 1) + (ny * sy) ** 2 / (ny - 1))
        p = 2 * stats.t.sf(np.abs(w), df)
    return np.where(den == 0, 0.0, p)   # complete separation: degenerate, counted as a rejection


def flags(x, y):
    P = np.abs(g1(np.concatenate([x, y], 1))) > 2
    M = np.maximum(np.abs(g1(x)), np.abs(g1(y))) > 2
    R = np.abs(g1(np.concatenate([x - x.mean(1, keepdims=True), y - y.mean(1, keepdims=True)], 1))) > 2
    return {"P": P, "M": M, "R": R}


def draw(rng, dist, shape):
    return rng.standard_normal(shape) if dist == "normal" else np.exp(rng.standard_normal(shape))


# sanity: vectorised BM equals scipy
_r = np.random.default_rng(0)
_x, _y = _r.standard_normal((5, 9)), _r.standard_normal((5, 13)) + 0.4
assert np.allclose(bm_p(_x, _y), [stats.brunnermunzel(a, b).pvalue for a, b in zip(_x, _y)])

SIZES = [(8, 8), (15, 15), (30, 30), (100, 100), (40, 15), (15, 40), (21, 8)]
print(f"reps {REPS} per cell, alpha {A}; shift in sd of the arm distribution added to arm 2")
print("dist    n1/n2   d  | flag rate P  M  R | flip vs d=0 P  M  R | Welch  BM   | 2stage P   M     R    | Welch|P=F BM|P=T")
for dist in ("normal", "lognormal"):
    sd = 1.0 if dist == "normal" else LN_SD
    for n1, n2 in SIZES:
        rng = np.random.default_rng(1000 * n1 + n2 + (0 if dist == "normal" else 7))
        x0, y0 = draw(rng, dist, (REPS, n1)), draw(rng, dist, (REPS, n2))
        f0 = flags(x0, y0)
        small = min(n1, n2) < 30
        for d in (0.0, 0.5, 1.0, 2.0):
            y = y0 + d * sd
            f = flags(x0, y)
            pw, pb = stats.ttest_ind(x0, y, axis=1, equal_var=False).pvalue, bm_p(x0, y)
            rate = {k: f[k].mean() for k in f}
            flip = {k: (f[k] != f0[k]).mean() for k in f}
            two = {k: (np.where(f[k] & small, pb, pw) < A).mean() for k in f}
            cw = (pw[~f["P"]] < A).mean() if (~f["P"]).any() else np.nan
            cb = (pb[f["P"]] < A).mean() if f["P"].any() else np.nan
            print(f"{dist:9s} {n1:3d}/{n2:<3d} {d:3.1f} | {rate['P']:.3f} {rate['M']:.3f} {rate['R']:.3f} | "
                  f"{flip['P']:.3f} {flip['M']:.3f} {flip['R']:.3f} | {(pw < A).mean():.3f} {(pb < A).mean():.3f} | "
                  f"{two['P']:.3f} {two['M']:.3f} {two['R']:.3f} | {cw:.3f} {cb:.3f}")
