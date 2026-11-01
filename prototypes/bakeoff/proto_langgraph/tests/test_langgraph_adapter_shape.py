"""Hermetic: the adapter satisfies harness.adapter.Adapter and the kernel's pure parts behave. No Postgres, no network."""
import inspect
import sys

from harness.adapter import Adapter
from harness.plan import load_plan
from proto_langgraph.adapter import ADAPTER
from proto_langgraph.kernel import _merge, affected, recursion_limit, units


def test_adapter_has_every_protocol_member():
    for member in (m for m in vars(Adapter) if not m.startswith("_")):
        assert hasattr(ADAPTER, member), member
    for method in ("setup", "submit", "decide_gate", "replan", "status", "replay_offline"):
        assert list(inspect.signature(getattr(ADAPTER, method)).parameters) == \
            list(inspect.signature(getattr(Adapter, method)).parameters)[1:]


def test_name_argv_and_no_extra_criteria():
    assert ADAPTER.name == "langgraph"
    assert ADAPTER.worker_argv() == [sys.executable, "-m", "proto_langgraph.worker"]
    assert ADAPTER.extra_criteria() == {}


def test_recursion_limit_scales_with_the_plan():
    plan = load_plan()
    assert units(plan) == 1 + 1 + 2 + 1 + 5 + 2 + 1
    assert recursion_limit(plan) == 4 * 13 + 10
    s5_only = plan.model_copy(update={"steps": [plan.step("s5")]})
    assert recursion_limit(s5_only) < recursion_limit(plan)


def test_affected_is_changed_steps_plus_downstream():
    plan = load_plan()
    s5, s6 = plan.step("s5"), plan.step("s6")
    new = plan.model_copy(update={"steps": [s.model_copy(update={"calls": s.calls[:1]}) if s.id in ("s5", "s6") else s
                                            for s in plan.steps]})
    assert s5 != new.step("s5") and s6 != new.step("s6")
    assert affected(plan, new) == ["s5", "s6", "s7"]
    assert affected(plan, plan) == []


def test_merge_adds_deltas_and_replaces_on_request():
    assert _merge({"s1": {"1": {"a": 1}}}, {"s1": {"2": {"a": 2}}, "s2": {"1": 3}}) == \
        {"s1": {"1": {"a": 1}, "2": {"a": 2}}, "s2": {"1": 3}}
    assert _merge({"s1": 1, "s2": 2}, {"__replace__": {"s1": 1}}) == {"s1": 1}
    assert _merge(None, {"__replace__": {}}) == {}


def test_charge_key_is_per_revision():
    from proto_langgraph.kernel import charge_once_key
    assert charge_once_key(1, "r:s5:1") != charge_once_key(2, "r:s5:1")
    assert 'charge_once_key(p["revision"], key)' in inspect.getsource(sys.modules["proto_langgraph.kernel"])


def test_recorded_loc_matches_the_shipped_kernel():
    import json
    import pathlib
    import subprocess
    root = pathlib.Path(__file__).resolve().parents[4]
    out = subprocess.run([sys.executable, str(root / "scripts/loc.py"), str(root / "prototypes/bakeoff/proto_langgraph")],
                         capture_output=True, text=True, check=True).stdout
    rec = json.loads((root / "prototypes/bakeoff/results/langgraph.json").read_text())["loc"]["loc"]
    assert str(rec) in out.split(), f"results record {rec} LOC, loc.py says: {out!r}"
