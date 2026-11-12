"""Writes paired_skewlevel20.csv (wide `A,B`): default_rng(3); A = LogNormal(3, 1); B = A + N(1, 1); n 20; 2 dp.
Differences G1 -0.78, pooled G1 3.87."""
# ruff: noqa: E501
from pathlib import Path

import numpy as np

rng = np.random.default_rng(3)
A = rng.lognormal(3, 1, 20)
B = A + rng.normal(1, 1, 20)
A, B = np.round(A, 2), np.round(B, 2)
Path(__file__).with_name("paired_skewlevel20.csv").write_text(
    "A,B\n" + "".join(f"{float(a)!r},{float(b)!r}\n" for a, b in zip(A, B, strict=True)), newline="\n")
