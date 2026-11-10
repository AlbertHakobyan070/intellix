"""Writes revenue_int30.csv: long `arm,y`, arms a and b of 15 each, y = round(default_rng(2).lognormal(4, 1.2, 30)) as integers.
Pooled G1 2.96; within-arm G1 3.13."""
# ruff: noqa: E501
from pathlib import Path

import numpy as np

y = np.round(np.random.default_rng(2).lognormal(4, 1.2, 30)).astype(int)
Path(__file__).with_name("revenue_int30.csv").write_text(
    "arm,y\n" + "".join(f"{'a' if i < 15 else 'b'},{int(v)}\n" for i, v in enumerate(y)), newline="\n")
