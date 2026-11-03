"""Hermetic: the bake-off criteria against the real reconciler kernel, on MemStore with in-process workers.

Shared criteria 1-5 run unchanged from harness.criteria; 6 (the shared c6 plus the lease-kill scenario), 7, 8, 9 and 11
run from proto_reconciler.criteria with their wall-clock seconds shortened. c7 runs at time_scale 1.0 with the database
clock jumped to each unattended deadline, so its real 86400 s leg is exercised in database time. 10 is n/a. Each seeded
fault fails its criterion for its own reason. No Postgres, no signals, no network.
"""
import re
import threading
import time

import pytest
from harness.criteria import SHARED
from proto_reconciler import criteria
from proto_reconciler.tests.rc_fakes import MemWorld

FAST = {"gate_call": 0.02, "dead_approve": 0.2, "dead_timeout": 0.3, "fork_call": 0.02, "recovery_call": 0.05,
        "dag_slow": 0.6, "dag_fast": 0.1, "lease_call": 0.4, "cut_call": 1.5, "exit": 10.0}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria, "REAL_S", FAST)
    monkeypatch.delenv("RECONCILER_PROBE_S", raising=False)
    w = MemWorld(tmp_path)
    yield w
    w.close()


@pytest.mark.parametrize("cid", [1, 2, 3, 4, 5])
def test_shared_criterion_passes(world, cid):
    r = SHARED[cid](world.ctx(f"run{cid}"))
    assert (r.id, r.status) == (cid, "pass"), r.evidence


def test_c6_shared_plus_both_lease_kill_legs_pass(world):
    r = criteria.EXTRA[6](world.ctx("run6"))
    assert (r.id, r.status) == (6, "pass"), r.evidence
    assert "shared c6 pass" in r.evidence and "lease-kill fence" in r.evidence and "lease-kill probe" in r.evidence
    assert r.measurements["fence_overlaps"] == 0 and r.measurements["probe_overlaps"] == 0


def _warp(world, stop):
    """Nobody decides the timeout legs' gates: jump the database clock to the earliest announced deadline."""
    while not stop.is_set():
        with world.store.lock:
            due = [g["deadline_at"] for (rid, _, _), g in world.store.gates.items()
                   if g["status"] == "waiting" and g["announced"] and not rid.endswith("-approve")]
        if due and (gap := (min(due) - world.clock.now()).total_seconds()) > 0:
            world.clock.advance(gap + 0.01)
        time.sleep(0.02)


def test_c7_passes_with_the_real_24h_leg_in_database_time(world):
    stop = threading.Event()
    threading.Thread(target=_warp, args=(world, stop), daemon=True).start()
    try:
        r = criteria.EXTRA[7](world.ctx("run7", scale=1.0))
    finally:
        stop.set()
    assert (r.id, r.status) == (7, "pass"), r.evidence
    assert r.measurements["timer"] == "real 86400" and 86400 <= r.measurements["real_elapsed_s"] <= 86410
    assert 29 <= r.measurements["short_elapsed_s"] <= 40 and r.measurements["approve_effects"] == 1


def test_c7_cannot_pass_with_a_scaled_overnight_timer(world):
    stop = threading.Event()
    threading.Thread(target=_warp, args=(world, stop), daemon=True).start()
    try:
        r = criteria.EXTRA[7](world.ctx("run7s", scale=0.5))
    finally:
        stop.set()
    assert r.status == "fail" and r.measurements["timer"] == "shortened 86400→30", r.evidence
    assert r.measurements["timer_scaled"] == "scaled 86400x0.5=43200"


@pytest.mark.parametrize("cid", [8, 9, 11])
def test_ported_criterion_passes(world, cid):
    r = criteria.EXTRA[cid](world.ctx(f"run{cid}"))
    assert (r.id, r.status) == (cid, "pass"), r.evidence


def test_all_criteria_pass_in_sequence_on_one_store(world):
    """As in harness.run: one database, one criterion after the other, no leftovers driven by a later criterion."""
    results = [SHARED[c](world.ctx(f"seq{c}")) for c in (1, 2, 3, 4, 5)]
    results += [criteria.EXTRA[c](world.ctx(f"seq{c}")) for c in (6, 8, 9, 11)]
    assert [(r.id, r.status) for r in results] == [(c, "pass") for c in (1, 2, 3, 4, 5, 6, 8, 9, 11)], \
        [r.evidence for r in results if r.status != "pass"]


# each seeded fault must fail its criterion for its own reason, never by a timeout (review M0 #17): every pattern
# matches only when the fault shows (a non-empty list, a failed leg), not the label every evidence carries
CAUSES = [
    (3, "redo", r"double charges \['"),             # a committed call is issued and charged again after the restart
    (4, "small_steps", r"missing from revision 2 \['"),   # the replan under-reports its changed steps
    (6, "no_fence", r"lease-kill fence: run failed;[^|]*run\.fenced by it \[\] \(want one\)"),   # the deposed write commits
]


@pytest.mark.parametrize("cid, flaw, cause", CAUSES)
def test_each_seeded_fault_fails_its_criterion(world, cid, flaw, cause):
    world.store.flaws.add(flaw)
    r = (SHARED.get(cid) if cid != 6 else criteria.EXTRA[6])(world.ctx(f"flaw{cid}"))
    assert (r.id, r.status) == (cid, "fail"), r.evidence
    assert re.search(cause, r.evidence) and "timed out" not in r.evidence, r.evidence
