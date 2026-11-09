"""The agent's cgroup readings (ADR-0008 §1.3 b, "Samples"; docs/contracts/M4a.md §4.2 Measurements; M4-2).

Contract: the agent reads its own cgroup v2 at ``/sys/fs/cgroup`` (``CgroupnsMode=private``). ``mem_peak`` is the maximum over the
samples of ``memory.current - inactive_file`` (the working set); ``mem_need_peak`` the maximum of ``max(0, memory.current -
active_file - inactive_file)``; ``mem_need_start`` the second quantity at the first sample, taken before the cell starts.
A sample is taken every ``PERIOD_S`` (a fixed definition: a different period would make measurements incomparable). A reading
the agent cannot make is ``None``, never ``0``.
"""
from __future__ import annotations

import os
import threading

PERIOD_S = 0.1


def _read_ints(path: str) -> dict[str, int] | None:
    try:
        with open(path, encoding="ascii") as handle:
            text = handle.read()
        pairs = [line.split() for line in text.splitlines() if line.strip()]
        return {key: int(value) for key, value in pairs}
    except (OSError, ValueError):
        return None


class Cgroup:
    def __init__(self, root: str = "/sys/fs/cgroup") -> None:
        self.root = root

    def current(self) -> int | None:
        try:
            with open(os.path.join(self.root, "memory.current"), encoding="ascii") as handle:
                return int(handle.read().strip())
        except (OSError, ValueError):
            return None

    def stat(self) -> dict[str, int] | None:
        return _read_ints(os.path.join(self.root, "memory.stat"))

    def events(self) -> dict[str, int] | None:
        return _read_ints(os.path.join(self.root, "memory.events"))

    def ok(self) -> bool:
        return self.current() is not None and self.stat() is not None and self.events() is not None


class Sampler:
    """Samples ``memory.current`` and ``memory.stat`` while a cell runs. ``start`` takes the first sample before it returns."""

    def __init__(self, cgroup: Cgroup, *, period_s: float = PERIOD_S) -> None:
        self.cgroup, self.period_s = cgroup, period_s
        self._peak: int | None = None
        self._need_peak: int | None = None
        self._need_start: int | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _read_current(self) -> int | None:
        return self.cgroup.current()

    def sample(self) -> None:
        current, stat = self._read_current(), self.cgroup.stat()
        if current is None or stat is None or "active_file" not in stat or "inactive_file" not in stat:
            return
        working = max(0, current - stat["inactive_file"])
        need = max(0, current - stat["active_file"] - stat["inactive_file"])
        self._peak = working if self._peak is None else max(self._peak, working)
        self._need_peak = need if self._need_peak is None else max(self._need_peak, need)
        if self._need_start is None:
            self._need_start = need

    def start(self) -> None:
        self.sample()
        self._thread = threading.Thread(target=self._loop, name="cgroup-sampler", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self.period_s):
            self.sample()

    def stop(self) -> tuple[int | None, int | None, int | None]:
        """Take the closing sample and return ``(mem_peak, mem_need_peak, mem_need_start)``."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(5)
        self.sample()
        return self.result()

    def result(self) -> tuple[int | None, int | None, int | None]:
        return self._peak, self._need_peak, self._need_start
