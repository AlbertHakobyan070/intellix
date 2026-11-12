"""`dsa_kernel`: the in-kernel helpers of the ds-py image (M4a §6.2).

Contract: this module imports nothing beyond the standard library at module level (the setup cell imports `dsa_kernel.show` and
`dsa_kernel.pii` itself), so the host venv can import `dsa_kernel.show` without presidio.

- ``col(df, name)``: ``df[name]`` when ``name`` is a column; otherwise, when ``name`` is ``col_<8 hex>``, the column whose
  ``sha256(name)[:8]`` matches (the `redacted` profile's alias, M4a §6.3), else ``KeyError``. The real name never leaves the
  kernel, so a `redacted` analysis can group by a flagged column it only knows by its alias.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

__all__ = ["col"]

_ALIAS = re.compile(r"^col_([0-9a-f]{8})$")


def col(df: Any, name: str) -> Any:
    if name in df.columns:
        return df[name]
    m = _ALIAS.match(name) if isinstance(name, str) else None
    if m:
        for c in df.columns:
            if isinstance(c, str) and hashlib.sha256(c.encode("utf-8")).hexdigest()[:8] == m.group(1):
                return df[c]
    raise KeyError(name)
