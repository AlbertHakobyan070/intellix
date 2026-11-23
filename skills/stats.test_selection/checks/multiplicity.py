"""``stat.multiplicity_applied``: the result's family carries every registered metric with a Holm-adjusted p (Holm 1979).

Contract: `multiplicity_applied(result, *, family, method)` is pure (no I/O; numpy-free so the kernel can load it standalone).
- `family` is the registered metric names, flattened one level (`[primary, [guardrail, ...]]`), the primary first.
- `method` other than `holm` is `error` (`method_unsupported`).
- `result["family"]` must be a list of `{metric, p, p_adjusted}`; absent or malformed is `error` (`family_missing`).
- `fail` when a registered name is missing, an extra name appears, a p is not in [0, 1], or a p_adjusted differs by more than 1e-9
  from the Holm step-down over the reported p: sort p ascending, adj_i = max over j <= i of min(1, (m - j + 1) * p_(j)), mapped
  back to the original order. `details`: {family, method, holm, mismatches}.
- `fail` too when the primary row (`family[0]`) does not repeat the confirmatory test: its `p` or `estimate` is absent or
  differs by more than 1e-9 from `result.p` / `result.estimate`, or its `method_used` (when given) is not `result.method_used`
  (p and estimate are compared only when the result carries a finite one; `stat.effect_ci_present` requires them of a run that
  ran a test).
- A result where no test ran on the primary (`result.method_used == "none"`): `family[0].p` and `p_adjusted` are null (a number
  there is `fail`, "a p for a primary that was not tested"), Holm runs with the primary's p taken as 1 (m unchanged, conservative)
  and only rows 1 onwards are compared; every other row still needs its numbers (else `family_missing`).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["holm_adjust", "multiplicity_applied"]

CHECK_ID = "stat.multiplicity_applied"
CITATION = (
    "Holm, S. (1979). A simple sequentially rejective multiple test procedure. Scandinavian Journal of Statistics, 6, 65-70"
)
TOLERANCE = 1e-9
MAX_MESSAGE = 300


def _result(status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": CHECK_ID, "status": status, "message": message[:MAX_MESSAGE], "details": details, "citation": CITATION}


def holm_adjust(p: Sequence[float]) -> list[float]:
    """Holm step-down adjusted p-values, in the input order."""
    m = len(p)
    order = sorted(range(m), key=lambda i: p[i])
    out = [0.0] * m
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * p[i]))
        out[i] = running
    return out


def _flatten(family: Any) -> list[str] | None:
    names: list[str] = []
    for item in family if isinstance(family, (list, tuple)) else ():
        for name in item if isinstance(item, (list, tuple)) else (item,):
            if not isinstance(name, str):
                return None
            names.append(name)
    return names if isinstance(family, (list, tuple)) else None


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def multiplicity_applied(result: Any, *, family: Any, method: str) -> dict[str, Any]:
    if method != "holm":
        return _result("error", "method_unsupported", {"error": "method_unsupported", "method": str(method)})
    names = _flatten(family)
    if names is None:
        return _result("error", "family_invalid", {"error": "family_invalid"})
    if len(set(names)) != len(names):
        return _result("error", "family_invalid", {"error": "family_invalid"})
    rows = result.get("family") if isinstance(result, Mapping) else None
    untested = isinstance(result, Mapping) and result.get("method_used") == "none"
    numbered = lambda r: _num(r.get("p")) and _num(r.get("p_adjusted"))  # noqa: E731
    if not isinstance(rows, list) or not rows or not all(
        isinstance(r, Mapping) and isinstance(r.get("metric"), str) and (numbered(r) or (untested and i == 0))
        for i, r in enumerate(rows)
    ):
        return _result("error", "family_missing", {"error": "family_missing"})
    reported = [r["metric"] for r in rows]
    missing = [n for n in names if n not in reported]
    extra = [n for n in reported if n not in names]
    ps = [1.0 if untested and i == 0 else float(r["p"]) for i, r in enumerate(rows)]
    holm = holm_adjust(ps) if all(0.0 <= p <= 1.0 for p in ps) else []
    mismatches = [
        {"metric": r["metric"], "p_adjusted": r["p_adjusted"], "holm": h}
        for i, (r, h) in enumerate(zip(rows, holm, strict=False))
        if not (untested and i == 0) and abs(float(r["p_adjusted"]) - h) > TOLERANCE
    ]
    details = {"family": reported, "method": method, "holm": holm, "mismatches": mismatches}
    problems = []
    prim = rows[0]
    if untested and (prim.get("p") is not None or prim.get("p_adjusted") is not None):
        problems.append("a p for a primary that was not tested")
    if _num(result.get("p")) and abs(float(prim["p"]) - float(result["p"])) > TOLERANCE:
        problems.append("the primary's p is not result.p")
    if _num(result.get("estimate")) and not (
        _num(prim.get("estimate")) and abs(float(prim["estimate"]) - float(result["estimate"])) <= TOLERANCE
    ):
        problems.append("the primary's estimate is not result.estimate")
    if prim.get("method_used") not in (None, result.get("method_used")):
        problems.append("the primary's method is not result.method_used")
    if missing:
        problems.append(f"{len(missing)} registered metric(s) missing")
    if extra:
        problems.append(f"{len(extra)} unregistered metric(s) reported")
    if reported and names and reported[0] != names[0]:
        problems.append("the primary metric is not first")
    if len(set(reported)) != len(reported):
        problems.append("a metric is reported twice")
    if not holm:
        problems.append("a p is outside [0, 1]")
    if mismatches:
        problems.append(f"{len(mismatches)} p_adjusted differ from the Holm step-down")
    if problems:
        return _result("fail", "; ".join(problems), details)
    return _result("pass", f"Holm applied across {len(reported)} metric(s)", details)
