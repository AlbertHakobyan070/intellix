"""Writes paired_median0_20.csv (wide `A,B`): rng = default_rng(9); A = N(50, 10) x 20, then D = LogNormal(0, 1.2) x 20 - 1; B = A + D;
both rounded to 2 dp. The true median difference is 0; differences G1 4.12, pooled 0.06."""
# ruff: noqa: E501
from pathlib import Path

import numpy as np

rng = np.random.default_rng(9)
A = rng.normal(50, 10, 20)
D = rng.lognormal(0, 1.2, 20) - 1
B = A + D
A, B = np.round(A, 2), np.round(B, 2)
Path(__file__).with_name("paired_median0_20.csv").write_text(
    "A,B\n" + "".join(f"{float(a)!r},{float(b)!r}\n" for a, b in zip(A, B, strict=True)), newline="\n")
