"""Writes paired_skewdiff20.csv (wide `A,B`): default_rng(7); A = N(50, 10); D = LogNormal(0, 1.2); B = A + D; n 20; 2 dp.
Differences G1 2.07, pooled G1 -0.04."""
# ruff: noqa: E501
from pathlib import Path

import numpy as np

rng = np.random.default_rng(7)
A = rng.normal(50, 10, 20)
D = rng.lognormal(0, 1.2, 20)
B = A + D
A, B = np.round(A, 2), np.round(B, 2)
Path(__file__).with_name("paired_skewdiff20.csv").write_text(
    "A,B\n" + "".join(f"{float(a)!r},{float(b)!r}\n" for a, b in zip(A, B, strict=True)), newline="\n")
