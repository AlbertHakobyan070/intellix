"""Detectors find seeded faults and stay quiet on clean rows."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from harness.detect import double_charges, duplicate_effects, overlapping_drivers, reissued_calls, stale_writes, start_lag
from harness.rows import CallRow, DriveRow, EffectRow, LedgerRow, RevisionRow, StepEventRow, WriteRow

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def t(s):
    return T0 + timedelta(seconds=s)


def call(key, at=0, worker="w1"):
    run, step, seq = key.split(":")
    return CallRow(1, run, key, step, int(seq), worker, t(at))


def charge(key):
    return LedgerRow(1, key.split(":")[0], key, Decimal("0.01"), "w1", t(0))


def write(rev, at, run="r", step="s5"):
    return WriteRow(1, run, rev, step, 1, f"{step}.json", "0" * 64, "w1", t(at))


def drive(worker, start, end, run="r"):
    return DriveRow(1, run, worker, t(start), None if end is None else t(end))


def ev(step, event, at):
    return StepEventRow(1, "r", step, 1, event, "w1", t(at))


def test_double_charges():
    assert double_charges([charge("r:s5:1"), charge("r:s5:2"), charge("r:s5:1"), charge("r:s5:1")]) == ["r:s5:1"]
    assert double_charges([charge("r:s5:1"), charge("r:s5:2"), charge("r2:s5:1")]) == []
    assert double_charges([]) == []


def test_reissued_calls_and_allowance():
    rows = [call("r:s5:1"), call("r:s5:2"), call("r:s5:1", at=5, worker="w2"), call("r:s2:1"), call("r:s2:1")]
    assert reissued_calls(rows) == ["r:s2:1", "r:s5:1"]
    assert reissued_calls(rows, {"r:s2:1"}) == ["r:s5:1"]
    assert reissued_calls([call("r:s5:1"), call("r:s5:2")]) == []


def test_stale_writes():
    revs = [RevisionRow("r", 1, ("s1",), t(0)), RevisionRow("r", 2, ("s5",), t(10))]
    stale = write(1, 11)
    assert stale_writes([write(1, 5), write(2, 11), stale, write(1, 10)], revs) == [stale]  # at the commit instant: not stale
    assert stale_writes([write(1, 11, run="other")], revs) == []
    assert stale_writes([write(2, 99)], revs) == []
    assert stale_writes([write(1, 99)], [RevisionRow("r", 1, (), t(0))]) == []


def test_stale_writes_ignore_steps_the_replan_did_not_touch():
    revs = [RevisionRow("r", 1, ("s1", "s2", "s5"), t(0)), RevisionRow("r", 2, ("s5", "s6"), t(10))]
    untouched, touched = write(1, 11, step="s2"), write(1, 12, step="s5")
    assert stale_writes([untouched, touched, write(2, 12, step="s5")], revs) == [touched]
    assert stale_writes([write(1, 12, step="s6")], revs) != []


def test_overlapping_drivers():
    a, b = drive("w1", 0, 10), drive("w2", 5, 15)
    assert overlapping_drivers([a, b]) == [(a, b)]
    assert overlapping_drivers([drive("w1", 0, 10), drive("w2", 10, 20)]) == []         # handover at the same instant
    assert overlapping_drivers([drive("w1", 0, 10), drive("w2", 20, None)]) == []
    open_a = drive("w1", 0, None)  # never closed: overlaps anything later
    assert overlapping_drivers([open_a, drive("w2", 500, 600)]) == [(open_a, drive("w2", 500, 600))]
    assert overlapping_drivers([drive("w1", 0, 10), drive("w1", 5, 15)]) == []           # same worker is not a clash
    assert overlapping_drivers([drive("w1", 0, 10, run="r"), drive("w2", 5, 15, run="x")]) == []


def test_duplicate_effects():
    e = lambda k: EffectRow(1, "r", k, "w1", t(0))  # noqa: E731
    assert duplicate_effects([e("publish:r"), e("publish:r"), e("other")]) == ["publish:r"]
    assert duplicate_effects([e("publish:r")]) == []


def test_start_lag():
    events = [ev("s1", "started", 0), ev("s1", "finished", 60), ev("s3", "started", 61.5), ev("s3", "started", 90)]
    assert start_lag(events, "s3", after="s1") == pytest.approx(1.5)
    assert start_lag([ev("s1", "finished", 10), ev("s3", "started", 4)], "s3", after="s1") == pytest.approx(-6)


def test_start_lag_needs_both_events():
    with pytest.raises(ValueError):
        start_lag([ev("s1", "finished", 1)], "s3", after="s1")
    with pytest.raises(ValueError):
        start_lag([ev("s3", "started", 1)], "s3", after="s1")
