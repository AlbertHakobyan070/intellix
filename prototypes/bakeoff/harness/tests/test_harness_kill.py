"""Kill injector: spec parsing in-process, the actual SIGKILL in a subprocess (Linux only)."""
import subprocess
import sys
from pathlib import Path

import pytest
from harness import kill

BAKEOFF = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    kill._reset()
    monkeypatch.delenv("BAKEOFF_KILL_AT", raising=False)


def test_unknown_point_is_a_value_error_even_without_a_spec():
    with pytest.raises(ValueError, match="unknown kill point"):
        kill.point("call.commited")


def test_every_known_point_is_a_noop_without_a_spec():
    for p in kill.KILL_POINTS:
        kill.point(p)


@pytest.mark.parametrize("spec", ["call.committed", "call.committed:0", "call.committed:x", "nope:1", ":1"])
def test_malformed_specs_raise(monkeypatch, spec):
    monkeypatch.setenv("BAKEOFF_KILL_AT", spec)
    with pytest.raises(ValueError, match="BAKEOFF_KILL_AT"):
        kill.point("step.started")


def test_other_points_neither_fire_nor_count(monkeypatch):
    monkeypatch.setenv("BAKEOFF_KILL_AT", "call.committed:1")
    for _ in range(5):
        kill.point("step.started")
    assert kill._counts == {}


def test_a_matching_spec_on_windows_raises_runtime_error(monkeypatch):
    monkeypatch.setattr(kill, "_windows", lambda: True)
    monkeypatch.setenv("BAKEOFF_KILL_AT", "call.committed:3")
    kill.point("call.issued")
    with pytest.raises(RuntimeError, match="kill points need Linux"):
        kill.point("call.committed")


SCRIPT = """
import sys
from harness import kill
for i in range(1, 7):
    print(f"before {i}", flush=True)
    kill.point("call.committed")
    kill.point("step.started")
print("survived", flush=True)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL injection runs only on Linux (the runner container, CI)")
@pytest.mark.parametrize("n", [1, 3, 6])
def test_the_process_dies_exactly_at_the_nth_occurrence(n):
    env = {"BAKEOFF_KILL_AT": f"call.committed:{n}", "PYTHONPATH": str(BAKEOFF), "PATH": "/usr/bin:/bin"}
    p = subprocess.run([sys.executable, "-c", SCRIPT], env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode == -9
    assert p.stdout.split() == [x for i in range(1, n + 1) for x in ("before", str(i))]


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL injection runs only on Linux (the runner container, CI)")
def test_no_spec_means_no_kill():
    env = {"PYTHONPATH": str(BAKEOFF), "PATH": "/usr/bin:/bin"}
    p = subprocess.run([sys.executable, "-c", SCRIPT], env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0 and p.stdout.split()[-1] == "survived"
