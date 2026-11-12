"""FakeDriver determinism/latency/ordering, plus the recorders it writes to."""
import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from harness import fakes
from harness.fakes import FakeDriver, artifact_bytes, call_key
from harness.plan import load_plan
from harness.recorder import MemoryRecorder

PLAN = load_plan()
DIGESTS = {"s1": "ab" * 32}


def _driver(worker="w1", scale=0.0, rec=None):
    rec = rec or MemoryRecorder()
    return FakeDriver(PLAN, rec, worker_id=worker, time_scale=scale), rec


def test_response_shape_and_formula():
    d, _ = _driver()
    r = d.call("run-x", "s3", 2, input_digests=DIGESTS)
    canon = json.dumps(DIGESTS, sort_keys=True, separators=(",", ":"))
    assert r == {"step": "s3", "seq": 2, "kind": "tool", "text": hashlib.sha256(f"s3:2:{canon}".encode()).hexdigest()}


def test_responses_are_byte_identical_across_workers_attempts_runs_and_scales():
    outs = set()
    for run, worker, scale in [("r1", "w1", 0.0), ("r1", "w1", 0.0), ("r2", "w2", 0.001), ("r3", "w9", 0.0)]:
        d, _ = _driver(worker, scale)
        outs.add(json.dumps(d.call(run, "s5", 3, input_digests=DIGESTS), sort_keys=True))
    assert len(outs) == 1


def test_response_depends_on_step_seq_and_inputs():
    d, _ = _driver()
    texts = {d.call("r", s, q, input_digests=i)["text"] for s, q, i in
             [("s5", 1, {}), ("s5", 2, {}), ("s3", 1, {}), ("s5", 1, DIGESTS)]}
    assert len(texts) == 4


def test_call_key_and_seq_range():
    assert call_key("r", "s5", 2) == "r:s5:2"
    d, rec = _driver()
    for seq in (0, 6):
        with pytest.raises(ValueError, match="out of range"):
            d.call("r", "s5", seq, input_digests={})
    assert rec.snapshot("r").calls == []


def test_the_call_is_recorded_before_the_sleep_and_latency_scales(monkeypatch):
    rec = MemoryRecorder()
    seen = []
    monkeypatch.setattr(fakes.time, "sleep", lambda s: seen.append((s, [c.call_key for c in rec.snapshot("r").calls])))
    d, _ = _driver(worker="w7", scale=0.5, rec=rec)
    d.call("r", "s5", 1, input_digests={})
    d.call("r", "s2", 1, input_digests={})
    assert seen == [(5.0, ["r:s5:1"]), (450.0, ["r:s5:1", "r:s2:1"])]
    assert {c.worker_id for c in rec.snapshot("r").calls} == {"w7"}


async def test_acall_matches_call_and_records_before_sleeping(monkeypatch):
    rec = MemoryRecorder()
    seen = []

    async def fake_sleep(s):
        seen.append((s, len(rec.snapshot("r").calls)))

    monkeypatch.setattr(fakes.asyncio, "sleep", fake_sleep)
    d, _ = _driver(scale=0.1, rec=rec)
    r = await d.acall("r", "s3", 1, input_digests=DIGESTS)
    assert seen == [(0.5, 1)]
    assert r == _driver()[0].call("other", "s3", 1, input_digests=DIGESTS)


def test_artifact_bytes_are_canonical_ascii():
    b = artifact_bytes("s3", {"s1": "x"}, [{"text": "é", "seq": 1}])
    assert b == b'{"inputs":{"s1":"x"},"responses":[{"seq":1,"text":"\\u00e9"}],"step":"s3"}'


# ---- MemoryRecorder behaviour the criteria rely on ----

def test_memory_recorder_adds_no_uniqueness():
    rec = MemoryRecorder()
    for _ in range(2):
        rec.charge("r", "r:s1:1", Decimal("0.01"), "w1")
        rec.effect("r", "publish:r", "w1")
        rec.record_call("r", "r:s1:1", "s1", 1, "w1")
    rows = rec.snapshot("r")
    assert (len(rows.ledger), len(rows.effects), len(rows.calls)) == (2, 2, 2)


def test_write_artifact_returns_sha_and_writes_atomically(tmp_path):
    rec = MemoryRecorder(art_dir=tmp_path)
    sha = rec.write_artifact("r", 1, "s1", 1, "s1.json", b"{}", "w1")
    assert sha == hashlib.sha256(b"{}").hexdigest()
    assert (tmp_path / "r" / "s1.json").read_bytes() == b"{}"
    assert not list((tmp_path / "r").glob("*.tmp"))
    assert rec.snapshot("r").writes[0].sha256 == sha


def test_snapshot_is_per_run_and_revisions_and_events_are_kept():
    rec = MemoryRecorder()
    rec.commit_revision("a", 1, ["s1", "s2"])
    rec.step_event("a", "s1", 1, "started", "w1")
    rec.step_event("b", "s1", 1, "started", "w1")
    a = rec.snapshot("a")
    assert a.revisions[0].steps == ("s1", "s2") and [e.event for e in a.events] == ["started"]
    assert rec.snapshot("b").revisions == []


def test_drive_context_and_close_drives():
    t = iter(datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=i) for i in range(100))
    rec = MemoryRecorder(clock=lambda: next(t))
    with rec.drive("r", "w1"):
        assert rec.snapshot("r").drives[0].ended_at is None
    done = rec.snapshot("r").drives[0]
    assert done.ended_at > done.started_at
    cm = rec.drive("r", "w2")
    cm.__enter__()                                  # w2 "dies" without leaving the block
    assert [d.ended_at is None for d in rec.snapshot("r").drives] == [False, True]
    rec.close_drives("w2")
    assert all(d.ended_at is not None for d in rec.snapshot("r").drives)
