"""Hermetic: the adapter satisfies the harness protocol, imports nothing heavy, and wires the reconciler's criteria;
the worker uses the harness kill points and os._exit; LOC is counted as for DBOS (criteria.py is test code)."""
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from harness.adapter import Adapter
from harness.criteria import SHARED
from proto_reconciler import criteria, kernel
from proto_reconciler.adapter import ADAPTER, ReconcilerAdapter

ROOT = Path(__file__).resolve().parents[4]


def test_adapter_has_every_protocol_member_with_the_protocol_signature():
    assert ADAPTER.name == "reconciler" and isinstance(ADAPTER, ReconcilerAdapter)
    for member, fn in inspect.getmembers(Adapter, inspect.isfunction):
        if not member.startswith("_"):
            mine = inspect.signature(getattr(ADAPTER, member))
            assert list(mine.parameters) == [p for p in inspect.signature(fn).parameters if p != "self"], member


def test_worker_argv_is_a_python_module_invocation():
    assert ADAPTER.worker_argv() == [sys.executable, "-m", "proto_reconciler.worker"]


def test_importing_the_adapter_imports_neither_psycopg_nor_the_worker():
    """A fresh interpreter, so no other test can have imported them."""
    code = ("import sys; sys.path[:0] = sys.argv[1:]; import proto_reconciler.adapter; "
            "bad = {'psycopg', 'proto_reconciler.worker', 'proto_reconciler.store'} & set(sys.modules); "
            "sys.exit('imported: ' + ', '.join(sorted(bad)) if bad else 0)")
    r = subprocess.run([sys.executable, "-I", "-c", code, *[p for p in sys.path if p]], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_extra_criteria_override_6_with_the_shared_c6_plus_lease_kill_and_add_7_8_9_11():
    assert sorted(ADAPTER.extra_criteria()) == [6, 7, 8, 9, 11] and sorted(SHARED) == [1, 2, 3, 4, 5, 6]
    src = inspect.getsource(criteria.c6_single_driver)
    assert "SHARED[6](ctx)" in src and '_lease_kill(ctx, "fence")' in src and '_lease_kill(ctx, "probe")' in src
    assert "shared.status == \"pass\"" in src   # the shared c6 must pass on its own


def test_ported_criteria_read_no_substrate_tables():
    src = inspect.getsource(criteria)
    assert "reconciler." not in src.replace("proto_reconciler.", "") and ".sql(" not in src and "store" not in src


def test_the_worker_process_wires_the_harness_kill_points_and_a_hard_exit():
    params = inspect.signature(kernel.Worker).parameters
    assert params["point"].default is kernel.kill.point and params["die"].default is os._exit
    assert params["probe_s"].default == 5.0 and kernel.EXIT_LEASE_LOST == 70 == criteria.LEASE_LOST


def test_loc_is_counted_without_the_criteria_file_like_dbos():
    from harness import run

    assert run.LOC_SKIP["prototypes/bakeoff/proto_reconciler"] == ("criteria.py",)
    counted = run._load_loc("prototypes/bakeoff/proto_reconciler")
    spec = __import__("importlib.util").util.spec_from_file_location("loc_script", ROOT / "scripts" / "loc.py")
    loc = __import__("importlib.util").util.module_from_spec(spec)
    spec.loader.exec_module(loc)
    files, total = loc.count(ROOT / "prototypes/bakeoff/proto_reconciler")
    crit = sum(1 for line in (ROOT / "prototypes/bakeoff/proto_reconciler/criteria.py").read_text(encoding="utf-8")
               .splitlines() if line.strip() and not line.lstrip().startswith("#"))
    assert (counted.files, counted.loc) == (files - 1, total - crit)
    result = ROOT / "prototypes/bakeoff/results/reconciler.json"
    if not result.exists():
        pytest.skip("results/reconciler.json is written by the live run (ADR-0001 Follow-up 2)")
    # the confirming run counted the code before commits B and C (DECISIONS L-22, L-47), so its count is not today's
    recorded = json.loads(result.read_text(encoding="utf-8"))["loc"]
    assert recorded["path"] == "prototypes/bakeoff/proto_reconciler" and 0 < recorded["loc"] <= counted.loc
