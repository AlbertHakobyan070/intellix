# Do D18 invariance sentences hold for other fields? Uses the shipped design.py read-only.
import importlib.util
import pandas as pd
spec = importlib.util.spec_from_file_location("design", "A:/DS_Agents/app/images/ds-py/dsa_kernel/design.py")
d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d)
args = {"outcome_column": "y", "arm_column": "arm"}
cnt = pd.DataFrame({"arm": ["a"] * 6 + ["b"] * 6, "y": [0, 1, 1, 2, 3, 9, 0, 1, 2, 2, 4, 8]})
sh = cnt.astype({"y": float}); sh.loc[sh.arm == "b", "y"] = sh.loc[sh.arm == "b", "y"] + 0.5
print("integer arms      :", d.outcome_and_arms(cnt, args)[0])
print("arm b + 0.5       :", d.outcome_and_arms(sh, args)[0])
def binf(xa, xb, n=20):
    return pd.DataFrame({"arm": ["a"] * n + ["b"] * n, "y": [1] * xa + [0] * (n - xa) + [1] * xb + [0] * (n - xb)})
print("binary 1/20 vs 1/20:", d.outcome_and_arms(binf(1, 1), args)[0]["min_expected_count"])
print("binary 1/20 vs 9/20:", d.outcome_and_arms(binf(1, 9), args)[0]["min_expected_count"])
