"""`dsa_kernel.show`: the only way a `redacted` analysis returns numbers (M4a §6.2; M4a-D10).

Contract:
- ``set_limits(*, small_cell_n, cell_chars, max_rows, max_n)`` is called once by the setup cell with the execute's
  ``ShowLimits``. ``show`` before it raises ``RuntimeError``.
- ``show(values, *, title="", n=None)`` displays one ``application/vnd.dsa.aggregate+json`` bundle ``{"title", "values", "n"}``.
  ``values`` is a table (a DataFrame or a list of mappings) whose every row has an integer count column ``n``, or a scalar or
  a flat mapping of scalars given with ``n=``. Table rows with ``n < small_cell_n`` become the string ``"<{small_cell_n}"``;
  a table of more than ``max_rows`` rows, a scalar or mapping with ``n < small_cell_n`` (or no ``n`` while ``small_cell_n >
  0``), a raw frame and anything else raise ``TypeError``: a misuse is a visible error, never a silent leak. Strings are cut
  to ``cell_chars``. When ``small_cell_n > 0`` (M4a Revision 17): an ``n`` above ``max_n`` (a row's included) raises
  ``TypeError("show: n exceeds the data's rows")``, and with ``max_n`` null or below ``small_cell_n`` every call raises
  ``TypeError(BLIND)``: the step is blind. ``show`` is advisory, not a boundary: the kernel agent and the filter check every
  bundle against the step's own limits.
- ``aggregate_ok(payload, limits)`` is the shape rule; ``ds_agents.policy.data_policy`` holds the same rule (the kernel cannot
  import ``ds_agents``, M4a-D9) and a test runs both on one case table. ``limits`` is a mapping or an object with the four
  attributes; an absent ``max_n`` reads as null.
- Standard library only at module level; IPython is imported when a bundle is displayed.
"""
from __future__ import annotations

import math
import sys
import types
from collections.abc import Mapping
from typing import Any

__all__ = ["BLIND", "MIME", "aggregate_ok", "set_limits", "show"]

MIME = "application/vnd.dsa.aggregate+json"
BLIND = "show: under redacted this step's data has fewer than small_cell_n units; nothing is shown"
_ABOVE = "show: n exceeds the data's rows"
_LIMITS: dict[str, int | None] | None = None


def set_limits(*, small_cell_n: int, cell_chars: int, max_rows: int, max_n: int | None) -> None:
    global _LIMITS
    _LIMITS = {"small_cell_n": small_cell_n, "cell_chars": cell_chars, "max_rows": max_rows, "max_n": max_n}


def _lim(limits: Any, key: str) -> int:
    return limits[key] if isinstance(limits, Mapping) else getattr(limits, key)


def _max_n(limits: Any) -> Any:                # absent reads as None: refused below when small_cell_n > 0
    return limits.get("max_n") if isinstance(limits, Mapping) else getattr(limits, "max_n", None)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _scalar_ok(v: Any, chars: int) -> bool:
    if v is None or isinstance(v, bool) or _is_int(v):
        return True
    if isinstance(v, float):
        return math.isfinite(v)
    return isinstance(v, str) and len(v) <= chars


def _flat_ok(m: Any, chars: int) -> bool:
    return isinstance(m, dict) and all(isinstance(k, str) and len(k) <= chars and _scalar_ok(v, chars) for k, v in m.items())


def aggregate_ok(payload: Any, limits: Any) -> bool:
    small, chars, rows, top = _lim(limits, "small_cell_n"), _lim(limits, "cell_chars"), _lim(limits, "max_rows"), _max_n(limits)
    if small > 0 and not (_is_int(top) and top >= small):
        return False                          # blind: no units known, or fewer than small_cell_n (marker-only tables too)

    def n_ok(v: Any) -> bool:                 # small_cell_n 0: any count; else small_cell_n <= n <= max_n
        return _is_int(v) and v >= 0 and (small == 0 or small <= v <= top)
    if not isinstance(payload, dict) or set(payload) != {"title", "values", "n"}:
        return False
    title, values, n = payload["title"], payload["values"], payload["n"]
    if not isinstance(title, str) or len(title) > chars or not (n is None or n_ok(n)):
        return False
    if isinstance(values, list):
        marker = f"<{small}"
        if len(values) > rows:
            return False
        for r in values:
            if r == marker and small > 0:
                continue
            if not (_flat_ok(r, chars) and n_ok(r.get("n"))):
                return False
        return True
    if not (_scalar_ok(values, chars) or _flat_ok(values, chars)):
        return False
    return small == 0 or n is not None


def _cut(s: str, chars: int) -> str:
    return s[:chars]


def _native(v: Any, chars: int) -> Any:
    if hasattr(v, "item") and not isinstance(v, (str, bytes)):      # numpy scalars
        try:
            v = v.item()
        except ValueError as e:
            raise TypeError(f"show: {type(v).__name__} is not a scalar") from e
    if isinstance(v, float) and math.isnan(v):
        return None
    if v is None or isinstance(v, (bool, int)):
        return v
    if isinstance(v, float):
        if not math.isfinite(v):
            raise TypeError("show: non-finite number")
        return v
    if isinstance(v, str):
        return _cut(v, chars)
    raise TypeError(f"show: {type(v).__name__} is not a scalar")


def _flat(m: Mapping, chars: int) -> dict[str, Any]:
    out = {_cut(str(k), chars): _native(v, chars) for k, v in m.items()}
    if len(out) != len(m):
        raise TypeError("show: column names collide after the cell_chars cut")
    return out


def _rows(values: Any) -> list[Mapping] | None:
    if hasattr(values, "columns") and hasattr(values, "to_dict"):
        if not values.columns.is_unique:
            raise TypeError("show: column names collide (duplicate columns)")
        idx = values.index    # only the default positional RangeIndex is dropped; any other index carries labels: keep them
        if not (type(idx).__name__ == "RangeIndex" and idx.names == [None] and idx.start == 0 and idx.step == 1):
            if any(name in values.columns for name in idx.names if name is not None):
                raise TypeError("show: an index name collides with a column")
            try:
                values = values.reset_index()
            except ValueError as e:
                raise TypeError("show: an index name collides with a column") from e
            if not values.columns.is_unique:
                raise TypeError("show: an index name collides with a column")
        return values.to_dict("records")
    if isinstance(values, (list, tuple)) and all(isinstance(r, Mapping) for r in values):
        return list(values)
    return None


def _display(bundle: dict) -> None:
    from IPython.display import display

    display(bundle, raw=True)


def show(values: Any, *, title: str = "", n: int | None = None) -> None:
    if _LIMITS is None:
        raise RuntimeError("show: limits not set (the setup cell calls set_limits)")
    small, chars, max_rows, top = _LIMITS["small_cell_n"], _LIMITS["cell_chars"], _LIMITS["max_rows"], _max_n(_LIMITS)
    if small > 0 and not (_is_int(top) and top >= small):
        raise TypeError(BLIND)
    if not isinstance(title, str):
        raise TypeError("show: title must be a string")
    rows = _rows(values)
    if rows is not None:
        if n is not None:
            raise TypeError("show: a table carries n per row; n= is for a scalar or a mapping")
        if len(rows) > max_rows:
            raise TypeError(f"show: {len(rows)} rows exceed max_rows {max_rows}")
        out: list[Any] = []
        for r in rows:
            row = _flat(r, chars)
            if not _is_int(row.get("n")):
                raise TypeError("show: every row needs an integer count column n (a raw frame is not an aggregate)")
            if small > 0 and row["n"] > top:
                raise TypeError(_ABOVE)
            out.append(f"<{small}" if row["n"] < small else row)
        payload: dict[str, Any] = {"title": _cut(title, chars), "values": out, "n": None}
    else:
        n = _native(n, chars)
        if n is not None and not _is_int(n):
            raise TypeError("show: n must be an integer")
        if small > 0 and (n is None or n < small):
            raise TypeError(f"show: n must be at least {small} for a scalar or a mapping")
        if small > 0 and n > top:
            raise TypeError(_ABOVE)
        v = _flat(values, chars) if isinstance(values, Mapping) else _native(values, chars)
        payload = {"title": _cut(title, chars), "values": v, "n": n}
    if not aggregate_ok(payload, _LIMITS):
        raise TypeError("show: not an aggregate within the limits")
    _display({MIME: payload})


class _CallableModule(types.ModuleType):
    """`import dsa_kernel.show` binds the submodule to `dsa_kernel.show`; calling it must still show (M4a §6.2)."""

    def __call__(self, *args: Any, **kwargs: Any) -> None:
        return show(*args, **kwargs)


sys.modules[__name__].__class__ = _CallableModule
