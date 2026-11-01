"""Row types of the bakeoff.* tables (contract §5.4) and the per-run snapshot the detectors and criteria read."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class CallRow:
    id: int
    run_id: str
    call_key: str
    step_id: str
    seq: int
    worker_id: str
    at: datetime


@dataclass(frozen=True)
class LedgerRow:
    id: int
    run_id: str
    call_key: str
    usd: Decimal
    worker_id: str
    at: datetime


@dataclass(frozen=True)
class WriteRow:
    id: int
    run_id: str
    revision: int
    step_id: str
    attempt: int
    name: str
    sha256: str
    worker_id: str
    at: datetime


@dataclass(frozen=True)
class RevisionRow:
    run_id: str
    revision: int
    steps: tuple[str, ...]
    committed_at: datetime


@dataclass(frozen=True)
class StepEventRow:
    id: int
    run_id: str
    step_id: str
    attempt: int
    event: str
    worker_id: str
    at: datetime


@dataclass(frozen=True)
class DriveRow:
    id: int
    run_id: str
    worker_id: str
    started_at: datetime
    ended_at: datetime | None = None


@dataclass(frozen=True)
class EffectRow:
    id: int
    run_id: str
    effect_key: str
    worker_id: str
    at: datetime


@dataclass
class Rows:
    """Everything recorded for one run."""

    calls: list[CallRow] = field(default_factory=list)
    ledger: list[LedgerRow] = field(default_factory=list)
    writes: list[WriteRow] = field(default_factory=list)
    revisions: list[RevisionRow] = field(default_factory=list)
    events: list[StepEventRow] = field(default_factory=list)
    drives: list[DriveRow] = field(default_factory=list)
    effects: list[EffectRow] = field(default_factory=list)
