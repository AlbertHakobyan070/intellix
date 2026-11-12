"""Writes revenue_int30_shifted.csv: revenue_int30.csv (gen_revenue_int30.py) with +1000 on every y of arm b (ADR-0013 golden).
Within-arm G1 3.13 is unchanged by the shift; the pooled G1 fell from 2.96 to 0.11."""
from pathlib import Path

import numpy as np

y = np.round(np.random.default_rng(2).lognormal(4, 1.2, 30)).astype(int)
Path(__file__).with_name("revenue_int30_shifted.csv").write_text(
    "arm,y\n" + "".join(f"{'a' if i < 15 else 'b'},{int(v) + (1000 if i >= 15 else 0)}\n" for i, v in enumerate(y)), newline="\n")
