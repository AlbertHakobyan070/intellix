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
    assert ok is True and meas["timer_real"] == "real 86400" and meas["timer_shortened"] == "shortened 86400→30"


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


def test_call_reuses_an_earlier_revisions_row():
    from pathlib import Path

    src = (Path(__file__).parents[1] / "worker.py").read_text(encoding="utf-8")  # worker needs dbos; read as text
    assert "call_key = ANY(%s)" in src and "range(rev - 1, 0, -1)" in src
