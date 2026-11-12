"""Writes contk_spreads.csv (arm,y: 3 lognormal groups of 12, equal medians, log-scale sd 1, 1, 4), seed 7, 2 dp.
Run once; the CSV is committed."""
from pathlib import Path

import numpy as np

here = Path(__file__).parent
rng = np.random.default_rng(7)
rng.normal(size=60)          # drawn and discarded: keeps contk_spreads.csv's committed bytes
rows = ""
for arm, sd in (("a", 1.0), ("b", 1.0), ("c", 4.0)):  # median 1 for each group, log-scale sd as given
    rows += "".join(f"{arm},{v:.2f}\n" for v in np.exp(rng.normal(0, sd, 12)))
(here / "contk_spreads.csv").write_text("arm,y\n" + rows, newline="\n")
