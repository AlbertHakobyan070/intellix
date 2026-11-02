"""Kill injector (contract §5.2): BAKEOFF_KILL_AT=<point>:<n> SIGKILLs this process at the n-th point(<point>)."""
from __future__ import annotations

import os
import signal
import sys

KILL_POINTS = ("call.issued", "call.returned", "call.committed", "call.charged", "step.started", "step.finished",
               "gate.waiting", "effect.before", "effect.after", "replan.committed")

_counts: dict[str, int] = {}


def _windows() -> bool:
    return sys.platform == "win32"


def _reset() -> None:
    """Forget occurrence counts (tests only)."""
    _counts.clear()


def _spec() -> tuple[str, int] | None:
    raw = os.environ.get("BAKEOFF_KILL_AT", "").strip()
    if not raw:
        return None
    name, sep, n = raw.rpartition(":")
    if not sep or name not in KILL_POINTS or not n.isdigit() or int(n) < 1:
        raise ValueError(f"BAKEOFF_KILL_AT must be '<point>:<n>' with n >= 1 and point in {KILL_POINTS}, got {raw!r}")
    return name, int(n)


def point(name: str) -> None:
    if name not in KILL_POINTS:
        raise ValueError(f"unknown kill point {name!r}; known: {KILL_POINTS}")
    spec = _spec()
    if spec is None or spec[0] != name:
        return
    if _windows():
        raise RuntimeError("kill points need Linux")
    _counts[name] = _counts.get(name, 0) + 1
    if _counts[name] == spec[1]:
        os.kill(os.getpid(), signal.SIGKILL)
