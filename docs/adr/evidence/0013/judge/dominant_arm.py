"""Judge: deterministic. One arm with moderate skew (G1 ~1.2) and a large spread, k-1 arms symmetric with a tiny spread.
Pooled-moment rules amplify the dominant arm's G1 by about sqrt(k). Also the one-arm identity G1_w == scipy G1."""
import sys, pathlib
import numpy as np
from scipy.stats import skew
sys.path.insert(0, str(pathlib.Path(__file__).parent)); from flags4 import RULES
a = np.array([0, 1, 2, 3, 4, 6, 9, 14], float) * 10           # one skewed arm, n 8
print("dominant arm alone G1 %.3f" % skew(a, bias=False))
for k in (2, 3, 5, 10):
    gs = [a] + [np.linspace(-0.01, 0.01, 8) for _ in range(k - 1)]
    print(k, "  ".join(f"{n}={fn(gs)[0]}({fn(gs)[1]:.3f})" for n, fn in RULES.items()))
x = np.random.default_rng(1).lognormal(0, 1, 13)
print("one-arm identity", RULES["P2_G1w"]([x])[1], skew(x, bias=False))
