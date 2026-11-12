"""Writes paired12.csv (wide `A,B`) and paired12_long.csv (`unit,arm,y`, 24 rows): rng = default_rng(22); A = round(N(50, 10), 2) x 12;
B = round(A + N(1.7, 2), 2). Mean difference B - A 1.6442, differences G1 0.439, pooled G1 0.131."""
# ruff: noqa: E501
from pathlib import Path

import numpy as np

rng = np.random.default_rng(22)
A = np.round(rng.normal(50, 10, 12), 2)
B = np.round(A + rng.normal(1.7, 2, 12), 2)
here = Path(__file__).parent
(here / "paired12.csv").write_text("A,B\n" + "".join(f"{float(a)!r},{float(b)!r}\n" for a, b in zip(A, B, strict=True)), newline="\n")
long = [(f"u{i + 1:02d}", arm, float(v)) for arm, col in (("A", A), ("B", B)) for i, v in enumerate(col)]
(here / "paired12_long.csv").write_text("unit,arm,y\n" + "".join(f"{u},{a},{v!r}\n" for u, a, v in long), newline="\n")
