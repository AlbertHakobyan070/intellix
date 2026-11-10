"""Writes trap15.csv: long form `arm,y`, n 40 (a: mean 0, sd 1) and n 15 (b: mean 0.5, sd 4), seed 15, 2 dp. Run once; the CSV is committed."""
# ruff: noqa: E501
from pathlib import Path

import numpy as np

SEED = 15
rng = np.random.default_rng(SEED)
rows = [("a", v) for v in np.round(rng.normal(0, 1, 40), 2)] + [("b", v) for v in np.round(rng.normal(0.5, 4, 15), 2)]
Path(__file__).with_name("trap15.csv").write_text("arm,y\n" + "".join(f"{a},{float(v)!r}\n" for a, v in rows), newline="\n")
