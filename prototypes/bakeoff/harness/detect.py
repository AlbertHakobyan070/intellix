"""Detectors and comparator: pure functions over recorded rows (contract §5.5)."""
from __future__ import annotations

from collections import Counter
from datetime import datetime

from .rows import CallRow, DriveRow, EffectRow, LedgerRow, RevisionRow, StepEventRow, WriteRow


def _repeated(keys: list[str]) -> list[str]:
    return sorted(k for k, n in Counter(keys).items() if n > 1)


def double_charges(ledger: list[LedgerRow]) -> list[str]:
    return _repeated([r.call_key for r in ledger])


def reissued_calls(calls: list[CallRow], allowed: set[str] | frozenset[str] = frozenset()) -> list[str]:
    return [k for k in _repeated([r.call_key for r in calls]) if k not in allowed]


def stale_writes(writes: list[WriteRow], revisions: list[RevisionRow]) -> list[WriteRow]:
    """A write of revision r by step s at time t is stale when a revision r' > r of the same run, whose changed-step
    set lists s, was committed before t. Writes of steps the replan did not touch are legitimate (contract §5.5)."""
    return [w for w in writes
            if any(r.run_id == w.run_id and r.revision > w.revision and r.committed_at < w.at and w.step_id in r.steps
                   for r in revisions)]


def overlapping_drivers(drives: list[DriveRow]) -> list[tuple[DriveRow, DriveRow]]:
    """Same run, different worker, intervals overlap; an open drive (ended_at None) never ends."""
    def end(d: DriveRow) -> datetime:
        return d.ended_at or datetime.max.replace(tzinfo=d.started_at.tzinfo)

    return [(a, b) for i, a in enumerate(drives) for b in drives[i + 1:]
            if a.run_id == b.run_id and a.worker_id != b.worker_id and a.started_at < end(b) and b.started_at < end(a)]


def duplicate_effects(effects: list[EffectRow]) -> list[str]:
    return _repeated([e.effect_key for e in effects])


def start_lag(events: list[StepEventRow], step: str, after: str) -> float:
    """Seconds from the first `after` finished to the first `step` started (negative if it started earlier)."""
    fin = [e.at for e in events if e.step_id == after and e.event == "finished"]
    sta = [e.at for e in events if e.step_id == step and e.event == "started"]
    if not fin or not sta:
        raise ValueError(f"need '{after}' finished and '{step}' started events (have {len(fin)}, {len(sta)})")
    return (min(sta) - min(fin)).total_seconds()
