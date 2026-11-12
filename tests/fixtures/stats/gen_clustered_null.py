"""Writes clustered_null.csv: `unit,arm,y`, default_rng(11), 2 arms x 20 units x 10 rows; unit effect N(0, 0.2) and row effect
N(0, 0.8) in variance (ICC 0.2), no arm effect. 40 units, 400 rows."""
# ruff: noqa: E501
from pathlib import Path

import numpy as np

rng = np.random.default_rng(11)
rows = []
for arm in ("a", "b"):
    for u in range(20):
        effect = rng.normal(0, np.sqrt(0.2))
        for v in effect + rng.normal(0, np.sqrt(0.8), 10):
            rows.append((f"{arm}{u + 1:02d}", arm, round(float(v), 4)))
Path(__file__).with_name("clustered_null.csv").write_text("unit,arm,y\n" + "".join(f"{u},{a},{v!r}\n" for u, a, v in rows), newline="\n")
