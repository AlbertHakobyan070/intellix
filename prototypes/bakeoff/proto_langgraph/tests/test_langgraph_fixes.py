"""Hermetic regressions for M0 review findings 3, 9, 10, 11, 32 (fake psycopg connection, MemoryRecorder, no network)."""
import asyncio
import json

import pytest
from harness.plan import load_plan
from harness.recorder import MemoryRecorder
from proto_langgraph import adapter as adapter_mod
from proto_langgraph import kernel as kernel_mod
from proto_langgraph.kernel import Fenced, Kernel

RUN = "r"


class Cur:
    def __init__(self, row=None, rowcount=-1):
        self.row, self.rowcount = row, rowcount

    def fetchone(self):
        return self.row

    def fetchall(self):
        return []


class FakeDB:
    def __init__(self, plan, revision=1, epoch=1):
        self.plan, self.revision, self.epoch, self.status, self.wake = plan.model_dump(mode="json"), revision, epoch, "failed", 0
        self.once: dict[str, dict | None] = {}
        self.decisions = {(RUN, "s4"): "approve"}
        self.revisions: list[tuple[int, list[str]]] = []  # (revision, changed steps), as the replan transaction records them

    def __call__(self, url):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def transaction(self):
        return self

    def execute(self, sql, params=()):
        if "SELECT driver_epoch" in sql:
            return Cur((self.epoch, self.revision, self.plan))
        if "INSERT INTO langgraph.revisions" in sql:
            self.revisions.append((params[1], params[2]))
            return Cur()
        if "FROM langgraph.revisions" in sql:
            return Cur((any(r > params[1] and params[2] in steps for r, steps in self.revisions),))
        if "INSERT INTO langgraph.once" in sql:
            if params[0] in self.once:
                return Cur(rowcount=0)
            self.once[params[0]] = None if params[1] is None else json.loads(params[1])
            return Cur(rowcount=1)
        if "SELECT response" in sql:
            return Cur((self.once[params[0]],) if params[0] in self.once else None)
        if "SELECT plan, revision" in sql:
            return Cur((self.plan, self.revision))
        if "UPDATE langgraph.runs SET plan" in sql:
            self.plan, self.revision = json.loads(params[0]), params[1]
        elif "DELETE FROM langgraph.decisions" in sql:
            for sid in params[1]:
                self.decisions.pop((params[0], sid), None)
        elif "SET wake" in sql:
            self.wake += 1
            if "WHEN status = 'cancelled' THEN status ELSE 'running'" in sql:
                self.status = self.status if self.status == "cancelled" else "running"
            elif "WHEN status = 'waiting' THEN 'running' ELSE status" in sql:
                self.status = "running" if self.status == "waiting" else self.status
        return Cur()


def _changed(plan, *ids):
    def bump(s):
        return s.model_copy(update={"calls": [c.model_copy(update={"latency_s": c.latency_s + 1}) for c in s.calls]})

    return plan.model_copy(update={"steps": [bump(s) if s.id in ids else s for s in plan.steps]})


@pytest.fixture
def world(monkeypatch):
    plan = load_plan()
    db = FakeDB(plan)
    monkeypatch.setattr(kernel_mod, "connect", db)
    monkeypatch.setattr(adapter_mod, "connect", db)
    rec = MemoryRecorder()
    k = Kernel("u", rec, "w1", 0.0)
    k.driver.plan = plan
    k.epochs[RUN] = 1
    return plan, db, rec, k


def _send(plan, step, **kw):
    return {"run_id": RUN, "revision": 1, "plan": plan.model_dump(mode="json"), "step": step, "inputs": {}, "seq": 1,
            "last": True, "prior": [], **kw}


def test_finding3_unaffected_step_finishes_across_a_replan(world):
    plan, db, rec, k = world
    db.revision, db.plan, db.revisions = 2, _changed(plan, "s5").model_dump(mode="json"), [(2, ["s5"])]
    out = asyncio.run(k.execute_step(_send(plan, "s2")))
    assert "s2" in out["done"]
    (w,) = rec.snapshot(RUN).writes
    assert (w.step_id, w.revision) == ("s2", 1)  # revision of the attempt that produced it


def test_finding3_affected_step_is_still_fenced(world):
    plan, db, rec, k = world
    db.revision, db.plan, db.revisions = 2, _changed(plan, "s2").model_dump(mode="json"), [(2, ["s2"])]
    out = asyncio.run(k.execute_step(_send(plan, "s2")))
    assert "done" not in out and rec.snapshot(RUN).writes == []


def test_finding3_reverted_replan_does_not_strand_a_fenced_step(world):
    plan, db, rec, k = world
    n = len(next(s for s in plan.steps if s.id == "s2").calls)
    db.revision = 3  # rev2 changed s2 (s2 was fenced, no done), rev3 reverted it: plan equals the attempt plan
    state = {"run_id": RUN, "revision": 1, "plan": plan.model_dump(mode="json"), "done": {}, "gates": {}, "committed": {},
             "results": {"s2": {str(i): {} for i in range(1, n + 1)}}}
    out = asyncio.run(k.schedule(state))
    assert out["results"]["__replace__"].get("s2") is None
    pytest.importorskip("langgraph")  # route() builds langgraph Sends; CI installs only `.[dev]`
    sends = kernel_mod.route({**state, **{kk: (v["__replace__"] if isinstance(v, dict) and "__replace__" in v else v)
                                          for kk, v in out.items()}})
    assert any(s.arg["step"] == "s2" and s.arg["seq"] == 1 for s in sends)


def test_finding3_write_after_a_reverted_replan_is_still_fenced(world):
    plan, db, rec, k = world
    db.revision, db.revisions = 3, [(2, ["s2"]), (3, ["s2"])]  # rev2 changed s2, rev3 reverted it: plan == attempt plan
    out = asyncio.run(k.execute_step(_send(plan, "s2")))
    assert "done" not in out and rec.snapshot(RUN).writes == []


def test_replan_records_the_changed_step_set(world):
    plan, db, rec, _ = world
    adapter = adapter_mod.LangGraphAdapter()
    adapter.rec = rec
    adapter.replan(RUN, _changed(plan, "s5"))
    assert db.revisions == [(2, ["s5", "s6", "s7"])]  # changed step plus downstream


def test_finding9_stale_epoch_aborts_before_any_call_or_charge(world):
    plan, db, rec, k = world
    db.epoch = 2  # another worker claimed the run
    with pytest.raises(Fenced):
        asyncio.run(k.execute_step(_send(plan, "s2")))
    snap = rec.snapshot(RUN)
    assert snap.calls == [] and snap.ledger == [] and db.once == {}


def test_finding9_effect_is_fenced_too(world):
    plan, db, rec, k = world
    db.epoch = 2
    with pytest.raises(Fenced):
        asyncio.run(k.execute_step({"run_id": RUN, "revision": 1, "step": "s7", "inputs": {}, "plan": {},
                                    "effect_key": "publish:r"}))
    assert rec.snapshot(RUN).effects == []


def test_finding10_charged_response_is_returned_without_calling_the_driver(world):
    plan, db, rec, k = world
    paid = {"step": "s2", "seq": 1, "kind": "tool", "text": "the response that was paid for"}
    db.once["charge:1:r:s2:1"] = paid
    out = asyncio.run(k.execute_step(_send(plan, "s2", last=False)))
    assert out["results"]["s2"]["1"] == paid and rec.snapshot(RUN).calls == []


def test_finding10_first_call_stores_the_response_with_the_charge(world):
    plan, db, rec, k = world
    out = asyncio.run(k.execute_step(_send(plan, "s2", last=False)))
    assert db.once["charge:1:r:s2:1"] == out["results"]["s2"]["1"]
    assert len(rec.snapshot(RUN).ledger) == 1


def test_finding11_replan_clears_the_decision_of_an_affected_gate(world):
    plan, db, rec, _ = world
    adapter = adapter_mod.LangGraphAdapter()
    adapter.rec = rec
    adapter.replan(RUN, _changed(plan, "s2"))  # s2 changed -> s4 (gate) is downstream
    assert (RUN, "s4") not in db.decisions


def test_finding11_replan_keeps_the_decision_of_an_unaffected_gate(world):
    plan, db, rec, _ = world
    adapter = adapter_mod.LangGraphAdapter()
    adapter.rec = rec
    adapter.replan(RUN, _changed(plan, "s5"))
    assert db.decisions[(RUN, "s4")] == "approve"


@pytest.mark.parametrize("status,expected", [("failed", "running"), ("succeeded", "running"), ("waiting", "running"),
                                             ("cancelled", "cancelled")])
def test_finding32_wake_redrives_every_non_cancelled_status(world, status, expected):
    plan, db, rec, _ = world
    db.status = status
    adapter_mod.LangGraphAdapter().decide_gate(RUN, "s4", "approve")
    assert db.status == expected
