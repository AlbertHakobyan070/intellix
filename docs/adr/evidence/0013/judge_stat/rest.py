# Rerun of T5 (exp, normal) and T6 with the permutation step chunked over replicates (memory).
import sys
sys.path.insert(0, "A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad/adr13/judge_stat")
import numpy as np
import verify as V
_orig = V.perm_bm_p
def chunked(a, b, P, rng):
    out = []
    for i in range(0, len(a), 500):
        out.append(_orig(a[i:i + 500], b[i:i + 500], P, rng))
    return np.concatenate(out)
V.perm_bm_p = chunked
def t5(dists, R):
    print(f"== T5 cont. R={R}")
    for dist in dists:
        for ns in ((5, 5), (6, 9), (8, 8), (5, 25), (12, 12)):
            r = np.random.default_rng([11, ns[0], ns[1], len(dist)])
            a, b = V.DIST[dist](r, (R, ns[0])), V.DIST[dist](r, (R, ns[1]))
            fl = V.flags([a, b])
            pw, pb = V.pvals(a, b, np.random.default_rng(99))
            out = [f"welch={np.mean(pw < .05):.4f} bm={np.mean(pb < .05):.4f}"]
            for k in ("A", "B", "C", "W", "D"):
                f = fl[k]
                use = np.where(f, pb, pw)
                cf = np.mean(pb[f] < .05) if f.any() else np.nan
                cn = np.mean(pw[~f] < .05) if (~f).any() else np.nan
                out.append(f"{k}: fl={f.mean():.3f} rej={np.mean(use < .05):.4f} |f={cf:.4f} |nf={cn:.4f}")
            print(f"{dist:8s} {ns}: " + " ; ".join(out), flush=True)
if __name__ == "__main__":
    t5(sys.argv[1].split(","), int(sys.argv[2]))
    if len(sys.argv) > 3:
        V.t6_power(int(sys.argv[3]))
