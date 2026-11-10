"""Writes headers_free.csv: the free-text headers `Group,Revenue (USD)`, long form, two arms of six rows (seed 5, LogNormal(4, 0.5), 2 dp)."""
# ruff: noqa: E501
from pathlib import Path

import numpy as np

v = np.round(np.random.default_rng(5).lognormal(4, 0.5, 12), 2)
Path(__file__).with_name("headers_free.csv").write_text(
    "Group,Revenue (USD)\n" + "".join(f"{'control' if i < 6 else 'variant'},{float(x)!r}\n" for i, x in enumerate(v)), newline="\n")
