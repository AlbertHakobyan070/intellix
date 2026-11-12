"""``robust.*`` — specification-curve checks of the ``stats.robustness`` pack (DRAFT, not live).

Pure functions (numpy + hashlib + json only) returning the check-result dict of
``docs/COOKBOOKS.md`` §6.

``spec_list_digest(specs)``
    sha256 of the RFC 8785-style canonical JSON (sorted keys, no whitespace) of the resolved
    specification list; the value locked in the pre-registration.
``specs_preregistered(locked_digest, specs)``
    ``robust.specs_preregistered``: ``fail`` when the specifications that ran differ from the
    locked list (a specification added, dropped or edited after the lock).
``specs_non_redundant(specs)``
    ``robust.specs_non_redundant``: ``fail`` when two specifications resolve to identical
    arguments (they would count one analysis twice in every share).
``all_specs_run(specs, results)``
    ``robust.all_specs_run``: ``fail`` when a specification has no result and no recorded
    failure reason (silent drop).
``curve_summary(estimates, ci_low, ci_high, primary_index)``
    ``robust.sign_share_reported``: the share of specifications with the primary's sign, the
    share whose interval excludes zero, the median estimate, and the primary's rank; ``pass``
    always (it is a report), ``error`` on bad inputs. The wording rule is in SKILL.md.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

CITATION = (
    "Simonsohn, Simmons & Nelson 2020 Nat Hum Behav 4:1208; Steegen, Tuerlinckx, Gelman & Vanpaemel 2016 "
    "Perspect Psychol Sci 11:702; Gelman & Loken 2014 Am Sci 102:460"
)


def _result(check_id: str, status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message, "details": details, "citation": CITATION}


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def spec_list_digest(specs: Sequence[Mapping[str, Any]]) -> str:
    return hashlib.sha256(_canonical([dict(s) for s in specs]).encode("utf-8")).hexdigest()


def specs_preregistered(locked_digest: str, specs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    check_id = "robust.specs_preregistered"
    if not specs:
        return _result(check_id, "error", "no specifications", {})
    digest = spec_list_digest(specs)
    details = {"locked_digest": locked_digest, "run_digest": digest, "n_specs": len(specs)}
    if digest != locked_digest:
        return _result(
            check_id,
            "fail",
            "the specifications that ran differ from the locked list (added, dropped or edited "
            "after the lock); the curve is not pre-registered",
            details,
        )
    return _result(check_id, "pass", f"{len(specs)} specifications match the locked list", details)


def specs_non_redundant(specs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    check_id = "robust.specs_non_redundant"
    if not specs:
        return _result(check_id, "error", "no specifications", {})
    seen: dict[str, int] = {}
    duplicates: list[tuple[int, int]] = []
    for i, s in enumerate(specs):
        key = _canonical({k: v for k, v in dict(s).items() if k != "id"})
        if key in seen:
            duplicates.append((seen[key], i))
        else:
            seen[key] = i
    details = {"n_specs": len(specs), "duplicates": duplicates}
    if duplicates:
        return _result(
            check_id, "fail", f"{len(duplicates)} specification pairs resolve to identical arguments: {duplicates}", details
        )
    return _result(check_id, "pass", f"{len(specs)} distinct specifications", details)


def all_specs_run(specs: Sequence[Mapping[str, Any]], results: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """``results`` maps spec id → {estimate, ci_low, ci_high} or {failed: reason}."""
    check_id = "robust.all_specs_run"
    if not specs:
        return _result(check_id, "error", "no specifications", {})
    ids = [str(s.get("id", i)) for i, s in enumerate(specs)]
    missing = [i for i in ids if i not in results]
    failed = {i: results[i].get("failed") for i in ids if i in results and "failed" in results[i]}
    details = {"n_specs": len(ids), "missing": missing, "failed": failed, "n_estimated": len(ids) - len(missing) - len(failed)}
    if missing:
        return _result(
            check_id,
            "fail",
            f"{len(missing)} specifications have no result and no failure reason (silent drop): {missing}",
            details,
        )
    return _result(
        check_id,
        "pass",
        f"{details['n_estimated']} specifications estimated, {len(failed)} failed with a recorded reason",
        details,
    )


def curve_summary(
    estimates: Sequence[float], ci_low: Sequence[float], ci_high: Sequence[float], primary_index: int
) -> dict[str, Any]:
    check_id = "robust.sign_share_reported"
    e = np.asarray(list(estimates), dtype=float)
    lo = np.asarray(list(ci_low), dtype=float)
    hi = np.asarray(list(ci_high), dtype=float)
    if e.size == 0 or e.size != lo.size or e.size != hi.size:
        return _result(check_id, "error", "estimates and intervals must align and be non-empty", {"n": int(e.size)})
    if not (np.all(np.isfinite(e)) and np.all(np.isfinite(lo)) and np.all(np.isfinite(hi))) or np.any(lo > hi):
        return _result(check_id, "error", "estimates and intervals must be finite with low <= high", {})
    if not 0 <= primary_index < e.size:
        return _result(check_id, "error", "primary_index out of range", {"primary_index": primary_index, "n": int(e.size)})
    primary = float(e[primary_index])
    sign = np.sign(primary)
    same_sign = float(np.mean(np.sign(e) == sign)) if sign != 0 else float("nan")
    excl = float(np.mean((lo > 0) | (hi < 0)))
    order = np.argsort(e)
    rank = int(np.where(order == primary_index)[0][0]) + 1
    details = {
        "n_specs": int(e.size),
        "primary_estimate": primary,
        "primary_rank_ascending": rank,
        "median_estimate": float(np.median(e)),
        "min_estimate": float(e.min()),
        "max_estimate": float(e.max()),
        "same_sign_share": same_sign,
        "ci_excludes_zero_share": excl,
        "primary_is_extreme": bool(rank == 1 or rank == e.size),
    }
    return _result(
        check_id,
        "pass",
        f"{e.size} specifications: {same_sign:.0%} share the primary's sign, {excl:.0%} exclude zero, "
        f"median {details['median_estimate']:.4g}; the primary ranks {rank} of {e.size}",
        details,
    )


__all__ = ["all_specs_run", "curve_summary", "spec_list_digest", "specs_non_redundant", "specs_preregistered"]
