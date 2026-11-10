"""The verification cell (SKILL.md section 5): one call of the reference engine, `checks/verify.py`, for all 8 claim kinds.

`verify.py` is the pack's module that M5-2k puts in the kernel image (not importable before it; never pasted or
re-implemented); `DSA_SEED` and `DSA_OUT` are bound by the kernel. Set `claims` to the approved claims
(`$params.claims`, unchanged) and `N_POINTS` to `$params.n_points`.
"""
import json

from verify import verify_claims

claims = [{"id": "c1", "kind": "derivative", "var": "x", "expr": "x**2*sin(x)", "claimed": "2*x*sin(x) + x**2*cos(x)",
           "domain": {"x": [-3, 3]}}]
N_POINTS = 12
result = verify_claims(claims, seed=DSA_SEED, n_points=N_POINTS, budget_s=180)  # the 200 s cell less a margin  # noqa: F821  (DSA_SEED is bound by the kernel)
json.dump(result, open(f"{DSA_OUT}/result.json", "w"), indent=1)  # noqa: F821
print(json.dumps({k: v for k, v in result.items() if k != "claims"}))
for r in result["claims"]:
    print(r["id"], r["verdict"], r["symbolic"]["status"], r["numeric"]["status"])
