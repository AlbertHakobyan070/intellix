"""Writes hetero_null55.csv: long `arm,y`, default_rng(6): a = LogNormal(0, 0.5) x 40, b = LogNormal(0, 1.5) x 15 (equal medians), 2 dp."""
# ruff: noqa: E501
from pathlib import Path

import numpy as np

rng = np.random.default_rng(6)
a = np.round(rng.lognormal(0, 0.5, 40), 2)
b = np.round(rng.lognormal(0, 1.5, 15), 2)
rows = [("a", v) for v in a] + [("b", v) for v in b]
Path(__file__).with_name("hetero_null55.csv").write_text("arm,y\n" + "".join(f"{k},{float(v)!r}\n" for k, v in rows), newline="\n")
