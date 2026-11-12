"""Fakes for the kernel agent's hermetic tests (docs/contracts/M4a.md §10; M4-2).

``FakeManager`` / ``FakeClient`` stand in for ``jupyter_client``'s ``KernelManager`` and ``BlockingKernelClient``: a cell is run
with ``exec`` in a thread, with a few helpers in its namespace (``_print``, ``display``, ``_wait``, ``_stuck``, ``_die``).
``RecordingOps`` replaces the agent's ``os`` layer (``kill(-1)``, ``/proc``, the ``/tmp`` wipe) and writes every call to one
shared ``events`` list, so a test can assert the order of process, kernel and file events. ``real_masking`` loads the real
``dsa_kernel.pii`` and ``dsa_kernel.show.aggregate_ok`` with the fake presidio engine of ``tests/policy/fake_pii.py``.
"""
from __future__ import annotations

import queue
import threading
import traceback
from dataclasses import dataclass, field
from typing import Any

from ds_agents.kernel_agent.hardening import HostOps
from ds_agents.kernel_agent.outputs import load_dsa_kernel
from ds_agents.kernel_agent.session import AgentExecute
from tests.policy.fake_pii import PLANTED_EMAIL

RUN = "run_01JC000000000000000000000G"
SETUP_FIRST_LINE = "import os as _dsa_os"


class KernelIsolationError(Exception):
    """The test double of the setup cell's own exception class (its name is what the agent reports)."""


@dataclass
class World:
    events: list[Any] = field(default_factory=list)
    managers: list[FakeManager] = field(default_factory=list)
    setup_hook: Any = None                     # called with the manager when the setup cell runs; may raise
    executed: list[str] = field(default_factory=list)   # caller code that reached a kernel, in order


class RecordingOps(HostOps):
    def __init__(self, world: World, *, strays: int = 0) -> None:
        self.world = world
        self.pid = 1
        self.strays = strays
        self._t = 0.0

    def kill_all(self) -> None:
        self.world.events.append("kill_all")

    def reap(self) -> None:
        self.world.events.append("reap")

    def pids(self) -> list[int]:
        self.world.events.append("pids")
        if self.strays > 0:
            self.strays -= 1
            return [self.pid, 99]
        return [self.pid]

    def wipe_tmp(self) -> None:
        self.world.events.append("wipe_tmp")

    def recreate_runtime_dirs(self) -> None:
        self.world.events.append("mkdirs")

    def sleep(self, seconds: float) -> None:
        self._t += seconds

    def monotonic(self) -> float:
        self._t += 0.001
        return self._t


class FakeClient:
    def __init__(self, manager: FakeManager) -> None:
        self.m = manager
        self.iopub: queue.Queue = queue.Queue()
        self.shell: queue.Queue = queue.Queue()
        self.count = 0

    def start_channels(self) -> None:
        self.m.world.events.append("start_channels")

    def stop_channels(self) -> None:
        self.m.world.events.append("stop_channels")

    def wait_for_ready(self, timeout: float | None = None) -> None:
        return None

    def get_iopub_msg(self, timeout: float | None = None) -> dict:
        return self.iopub.get(timeout=timeout)

    def get_shell_msg(self, timeout: float | None = None) -> dict:
        return self.shell.get(timeout=timeout)

    def execute(self, code: str, **kw: Any) -> str:
        msg_id = f"m{len(self.m.world.events)}-{id(code) % 9973}"
        self.count += 1
        threading.Thread(target=self._run, args=(code, msg_id, self.count), daemon=True).start()
        return msg_id

    def _emit(self, msg_id: str, msg_type: str, content: dict) -> None:
        self.iopub.put({"msg_type": msg_type, "parent_header": {"msg_id": msg_id}, "content": content})

    def _run(self, code: str, msg_id: str, count: int) -> None:
        m, world = self.m, self.m.world
        reply: dict = {"status": "ok", "execution_count": count}
        if code.startswith(SETUP_FIRST_LINE):
            world.events.append("setup_cell")
        else:
            world.executed.append(code)
            world.events.append(("cell", code))
        ns = {
            "_print": lambda *a: self._emit(msg_id, "stream", {"name": "stdout", "text": " ".join(map(str, a)) + "\n"}),
            "_stderr": lambda text: self._emit(msg_id, "stream", {"name": "stderr", "text": text}),
            "display": lambda data: self._emit(msg_id, "display_data", {"data": data, "metadata": {"k": "v"}}),
            "_result": lambda data: self._emit(msg_id, "execute_result",
                                               {"data": data, "metadata": {}, "execution_count": count}),
            "_wait": m.wait_for_interrupt,
            "_stuck": m.wait_for_death,
            "_die": m.die,
            "_session_no": len(world.managers),
        }
        try:
            if code.startswith(SETUP_FIRST_LINE):
                if world.setup_hook is not None:
                    world.setup_hook(m)
            else:
                exec(compile(code.replace("print(", "_print("), "<cell>", "exec"), ns)
        except _Died:
            return
        except BaseException as exc:    # a cell raising anything, KeyboardInterrupt included, is an error reply
            tb = traceback.format_exc()
            self._emit(msg_id, "error", {"ename": type(exc).__name__, "evalue": str(exc), "traceback": [tb]})
            reply = {"status": "error", "ename": type(exc).__name__, "evalue": str(exc), "traceback": [tb],
                     "execution_count": count}
        self._emit(msg_id, "status", {"execution_state": "idle"})
        self.shell.put({"msg_type": "execute_reply", "parent_header": {"msg_id": msg_id}, "content": reply})


class _Died(BaseException):
    pass


class FakeManager:
    def __init__(self, world: World) -> None:
        self.world = world
        world.managers.append(self)
        self.start_kw: dict | None = None
        self.alive = False
        self.interrupted = threading.Event()
        self.dead = threading.Event()

    def start_kernel(self, **kw: Any) -> None:
        self.world.events.append("start_kernel")
        self.start_kw = kw
        self.alive = True

    def client(self) -> FakeClient:
        return FakeClient(self)

    def interrupt_kernel(self) -> None:
        self.world.events.append("interrupt")
        self.interrupted.set()

    def shutdown_kernel(self, now: bool = False) -> None:
        self.world.events.append("shutdown")
        self.alive = False
        self.dead.set()

    def is_alive(self) -> bool:
        return self.alive

    def wait_for_interrupt(self) -> None:
        while not self.interrupted.wait(0.01):
            if self.dead.is_set():
                raise _Died
        raise KeyboardInterrupt

    def wait_for_death(self) -> None:           # a cell that ignores the interrupt
        self.dead.wait()
        raise _Died

    def die(self) -> None:                      # the kernel process is gone (an OOM kill, say)
        self.alive = False
        raise _Died


def manager_factory(world: World):
    return lambda: FakeManager(world)


def execute_body(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "session": f"{RUN}:analysis.fit:1", "cell_id": "c" * 64, "code": "print('hi')", "timeout_s": 30, "seed": 7,
        "inputs": [["table", "d" * 64]], "out_root": f"/work/out/0123456789abcdef/{RUN}/analysis.fit/1", "mask_pii": False,
        "show": {"small_cell_n": 10, "cell_chars": 64, "max_rows": 50, "max_n": 1000}, "run_id": RUN, "step_id": "analysis.fit",
        "attempt": 1,
        "image_digest": "sha256:" + "a" * 64, "session_idle_s": 900, "output_bytes": 65536, "image_bytes": 2_097_152,
        "result_bytes": 8_388_608, "timeout_grace_s": 30,
    }
    base.update(over)
    return base


def execute_request(**over: Any) -> AgentExecute:
    from ds_agents.kernel_agent.session import parse_execute
    return parse_execute(execute_body(**over))


def real_masking(monkeypatch):
    """The real ``dsa_kernel.pii`` and ``show.aggregate_ok`` (M4-6) with presidio replaced by ``tests/policy/fake_pii.py``."""
    from tests.policy import fake_pii

    fake_pii.install(monkeypatch)
    return load_dsa_kernel


EMAIL = PLANTED_EMAIL
