"""Hermetic regressions for the M0-3 review findings (2: c7 needs the real leg; 4: status() prefix)."""

from types import SimpleNamespace

from proto_dbos import criteria
from proto_dbos.adapter import DbosAdapter


def _c7(monkeypatch, scale):
    monkeypatch.setattr(criteria, "_gate_leg", lambda *a: (True, "ok", {}))
    monkeypatch.setattr(criteria, "_api", lambda: "x")
    ctx = SimpleNamespace(plan=SimpleNamespace(gate_timeout_s=86400), time_scale=scale)
    fn = getattr(criteria.c7_gate_durable, "__wrapped__", criteria.c7_gate_durable)
    return fn(ctx)


def test_c7_cannot_pass_when_scaled(monkeypatch):
    assert _c7(monkeypatch, 0.05)[0] is False
    ok, _, meas = _c7(monkeypatch, 1.0)
    assert ok is True and meas["timer"] == "real 86400" and meas["timer_shortened"] == "shortened 86400→30"
    _, _, m = _c7(monkeypatch, 0.05)
    assert m["timer"] == "shortened 86400→30" and m["timer_scaled"].startswith("scaled 86400")


def test_status_prefix_excludes_sibling_run_ids(monkeypatch):
    seen = {}

    class C:
        def execute(self, *a):
            return SimpleNamespace(fetchall=lambda: [], fetchone=lambda: None)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    ad = DbosAdapter()
    ad.env = {"BAKEOFF_DB_URL": "x"}
    ad._client = SimpleNamespace(list_workflows=lambda **kw: seen.update(kw) or [])
    monkeypatch.setattr("proto_dbos.adapter.connect", lambda url: C())
    assert ad.status("r1") == "running" and seen["workflow_id_prefix"] == "r1:"


def _status_adapter(monkeypatch, steps, plan):
    class C:
        def execute(self, sql, *a):
            if "SELECT step_id, outcome" in sql:
                return SimpleNamespace(fetchall=lambda: steps)
            if "SELECT plan" in sql:
                return SimpleNamespace(fetchone=lambda: (plan.model_dump(),))
            return SimpleNamespace(fetchall=lambda: [], fetchone=lambda: None)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    ad = DbosAdapter()
    ad.env = {"BAKEOFF_DB_URL": "x"}
    ad._client = SimpleNamespace(list_workflows=lambda **kw: [])
    monkeypatch.setattr("proto_dbos.adapter.connect", lambda url: C())
    return ad


def _plan():
    from harness.plan import CallSpec, GateSpec, Plan, StepSpec

    call = [CallSpec(kind="tool", latency_s=0)]
    g = GateSpec(kind="approve_l3", branch="A", default_on_timeout="reject")
    return Plan(
        plan_id="p",
        gate_timeout_s=1,
        steps=[
            StepSpec(id="s4", name="s4", needs=[], gate=g),
            StepSpec(id="s6", name="s6", needs=["s4", "s5"], calls=call),
            StepSpec(id="s5", name="s5", needs=[], calls=call),
        ],
    )


def test_a_rejected_gate_is_cancelled_only_when_the_other_branch_is_done(monkeypatch):
    busy = _status_adapter(monkeypatch, [("s4", "rejected"), ("s5", None), ("s6", None)], _plan())
    assert busy.status("r1") == "running"  # branch B still spends
    done = _status_adapter(monkeypatch, [("s4", "rejected"), ("s5", "ok"), ("s6", None)], _plan())
    assert done.status("r1") == "cancelled"


def test_replay_takes_a_gates_digest_from_the_steps_table(monkeypatch, tmp_path):
    from harness.fakes import artifact_bytes

    plan = _plan().model_copy(update={"steps": _plan().steps[:2]})
    plan.steps[1].needs = ["s4"]
    rows = {"s4": (1, "gatesha"), "s6": (1, "x")}
    seen = {}

    class C:
        def execute(self, sql, *a):
            if "FOR UPDATE" in sql:
                return SimpleNamespace(fetchone=lambda: (1, plan.model_dump(), "reconcile"))
            return SimpleNamespace(fetchall=lambda: [(k, *v) for k, v in rows.items()])

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    ad = DbosAdapter()
    ad._client = SimpleNamespace(
        list_workflow_steps=lambda wid: [{"function_id": 1, "function_name": "call", "output": {"r": 1}}]
    )
    ad.env = {"BAKEOFF_DB_URL": "x"}
    monkeypatch.setattr("proto_dbos.adapter.connect", lambda url: C())
    ad.replay_offline("r1", tmp_path)
    seen["data"] = (tmp_path / "r1" / "s6.json").read_bytes()
    assert seen["data"] == artifact_bytes("s6", {"s4": "gatesha"}, [{"r": 1}])
