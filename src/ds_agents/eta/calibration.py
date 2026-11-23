"""Calibration of the estimate (docs/contracts/M8.md section 2.9; stub, W0m-a).

Contract: the four functions below are frozen; `Settled`, `Coverage`, `RunSettled` and `AdrEvidence` are not frozen by
section 2.10 and are placeholders that M8-1 defines. Pure. M8-1 fills the bodies."""
from __future__ import annotations

from collections.abc import Sequence

from ds_agents.eta.models import Prediction


class Settled:
    """fields: M8-1 (§2.9)."""


class Coverage:
    """fields: M8-1 (§2.9)."""


class RunSettled:
    """fields: M8-1 (§2.9)."""


class AdrEvidence:
    """fields: M8-1 (§2.9)."""


def pit(actual_s: float, pred: Prediction) -> float:
    raise NotImplementedError("M8-1: docs/contracts/M8.md §2.9")


def coverage(rows: Sequence[Settled]) -> Coverage:
    raise NotImplementedError("M8-1: docs/contracts/M8.md §2.9")


def next_c(c: float, hits: int, n: int) -> float:
    raise NotImplementedError("M8-1: docs/contracts/M8.md §2.9")


def adr_evidence(runs: Sequence[RunSettled]) -> AdrEvidence:
    raise NotImplementedError("M8-1: docs/contracts/M8.md §2.9")
