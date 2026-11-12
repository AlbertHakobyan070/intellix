"""Writes paired_const12.csv (wide `A,B`): paired12.csv's A, and B = A + 1.0, 2 dp, so every paired difference is the same."""
# ruff: noqa: E501
from pathlib import Path

import numpy as np

rng = np.random.default_rng(22)
A = np.round(rng.normal(50, 10, 12), 2)
B = np.round(A + 1.0, 2)
Path(__file__).with_name("paired_const12.csv").write_text(
    "A,B\n" + "".join(f"{float(a)!r},{float(b)!r}\n" for a, b in zip(A, B, strict=True)), newline="\n")
