"""The agent's self-protection and process hygiene (docs/contracts/M4a.md §4.1; M4a-D10; M4-2).

Contract:
- The agent is PID 1 of its container. ``startup`` (before the server binds) sets every catchable signal except ``SIGCHLD``
  to ``SIG_IGN`` (a namespace member can deliver to PID 1 only the signals it handles; CPython handles ``SIGINT`` from
  start-up), installs a ``SIGCHLD`` handler that only wakes a reaper thread (through ``signal.set_wakeup_fd``; the Python
  handler takes no lock, L-94), calls ``prctl(PR_SET_DUMPABLE, 0)`` and starts
  the reaper (``waitpid(-1, WNOHANG)``).
- ``purge`` runs before a session starts and after one ends: ``kill(-1, SIGKILL)`` (every process the agent may signal but
  itself), reap until ``/proc`` lists no process but the agent's own, then remove every entry under ``/tmp`` and recreate
  ``JUPYTER_RUNTIME_DIR`` and ``MPLCONFIGDIR``. A cell's ``setsid`` process or a file it left in ``/tmp`` never reaches the
  next session. It raises ``PurgeError`` rather than go on with a process alive.
- Every call to the operating system goes through ``HostOps`` (and ``signal_mod``, ``prctl``), so the default tests inject
  them: a real ``kill(-1)`` outside a container would end the developer's session, and the Windows host has no ``/proc``.
"""
from __future__ import annotations

import contextlib
import errno
import os
import select
import shutil
import signal
import socket
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

PR_SET_DUMPABLE = 4
_NEVER_HANDLED = ("SIGKILL", "SIGSTOP", "SIGCHLD")


class PurgeError(RuntimeError):
    """A process in the container would not go away, or ``/tmp`` could not be emptied."""


class HostOps:
    """The agent's operating-system layer. Tests subclass it and record the calls."""

    def __init__(self, *, tmp: str = "/tmp", proc: str = "/proc", environ: Mapping[str, str] | None = None) -> None:
        self.tmp, self.proc = tmp, proc
        self.environ = os.environ if environ is None else environ
        self.pid = os.getpid()

    def kill_all(self) -> None:
        try:
            os.kill(-1, signal.SIGKILL)
        except ProcessLookupError:          # ESRCH: nothing but the agent in a fresh container; the /proc check is the proof
            pass

    def reap(self) -> None:
        while True:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                return

    def pids(self) -> list[int]:
        return sorted(int(name) for name in os.listdir(self.proc) if name.isdigit())

    def wipe_tmp(self) -> None:
        for name in os.listdir(self.tmp):
            _remove(os.path.join(self.tmp, name))

    def recreate_runtime_dirs(self) -> None:
        for var, default in (("JUPYTER_RUNTIME_DIR", "/tmp/jupyter"), ("MPLCONFIGDIR", "/tmp/mpl")):
            os.makedirs(self.environ.get(var, default), mode=0o700, exist_ok=True)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def monotonic(self) -> float:
        return time.monotonic()


def _remove(path: str) -> None:
    if os.path.islink(path) or not os.path.isdir(path):
        os.unlink(path)
        return

    def retry(func: Callable[[str], Any], target: str, exc: BaseException) -> None:
        if not isinstance(exc, PermissionError):
            raise exc
        for victim in (os.path.dirname(target), target):          # a cell may have chmod'ed a directory it left
            try:
                os.chmod(victim, 0o700)
            except OSError:
                pass
        if func in (os.open, os.scandir):       # rmtree could not enter it: open it up and remove it as a tree
            shutil.rmtree(target, onexc=retry)
            return
        func(target)

    shutil.rmtree(path, onexc=retry)


def purge(ops: HostOps, *, timeout_s: float = 10.0) -> None:
    ops.kill_all()
    deadline = ops.monotonic() + timeout_s
    while True:
        ops.reap()
        if ops.pids() == [ops.pid]:
            break
        if ops.monotonic() > deadline:
            raise PurgeError("a process survived kill(-1, SIGKILL)")
        ops.sleep(0.01)
    try:
        ops.wipe_tmp()
        ops.recreate_runtime_dirs()
    except OSError as error:
        raise PurgeError(f"/tmp could not be emptied: {errno.errorcode.get(error.errno or 0, 'OSError')}") from None


def _set_all(signal_mod: Any, handler: Any, never: set[int]) -> list[int]:
    done = []
    for number in sorted(signal_mod.valid_signals()):
        if number in never:
            continue
        try:
            signal_mod.signal(number, handler)
        except OSError as error:
            if error.errno != errno.EINVAL or number < 32:
                raise
            continue
        done.append(int(number))
    return done


def ignore_signals(signal_mod: Any = signal) -> list[int]:
    """Set every catchable signal but ``SIGCHLD`` to ``SIG_IGN``; return the numbers set.

    A real-time number that libc reserves (``EINVAL``) cannot be handled by anyone, so it is skipped; any other failure raises.
    """
    return _set_all(signal_mod, signal_mod.SIG_IGN, {getattr(signal_mod, name) for name in _NEVER_HANDLED})


def reset_signals(signal_mod: Any = signal) -> list[int]:
    """Restore ``SIG_DFL`` for every signal but ``SIGKILL`` and ``SIGSTOP``: the kernel's ``preexec_fn`` (runs in the forked
    child before exec). ``SIG_IGN`` survives exec, so without this a kernel and every process a cell starts would ignore
    ``SIGTERM`` and a ``multiprocessing.Pool`` could never be torn down (M4a §4.1). After a fork the calling thread is the
    child's main thread, so ``signal.signal`` is allowed there."""
    return _set_all(signal_mod, signal_mod.SIG_DFL, {signal_mod.SIGKILL, signal_mod.SIGSTOP})


def _no_op(signum: int, frame: Any) -> None:
    """The Python-level ``SIGCHLD`` handler. It must take no lock: a second signal can land inside it (L-94)."""


class Reaper:
    """``SIGCHLD`` wakes one thread through ``signal.set_wakeup_fd``: the C-level handler writes a byte to a non-blocking socket,
    with no Python lock, and the Python handler does nothing. That thread does the ``waitpid(-1, WNOHANG)`` loop, so a flood of
    signals costs nothing. (An ``Event.set`` in the handler deadlocked PID 1's main thread under a ``SIGCHLD`` flood, L-94.) A
    socket pair, not a pipe, because ``select`` and ``set_wakeup_fd`` take only sockets on the Windows host the tests run on."""

    def __init__(self, ops: HostOps, *, signal_mod: Any = signal, poll_s: float = 1.0) -> None:
        self.ops, self.signal_mod, self.poll_s = ops, signal_mod, poll_s
        self._r, self._w = socket.socketpair()
        self._r.setblocking(False)
        self._w.setblocking(False)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def install(self) -> None:
        self.signal_mod.signal(self.signal_mod.SIGCHLD, _no_op)
        self.signal_mod.set_wakeup_fd(self._w.fileno(), warn_on_full_buffer=False)   # a full buffer drops the byte, not the wake

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="reaper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with contextlib.suppress(BlockingIOError):
            self._w.send(b"\0")
        if self._thread is not None:
            self._thread.join(5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            select.select([self._r], [], [], self.poll_s)   # the timeout also covers a child that exited before install
            with contextlib.suppress(BlockingIOError):
                while self._r.recv(4096):
                    pass
            self.ops.reap()


def startup(*, ops: HostOps, signal_mod: Any, prctl: Callable[[int, int], Any], reaper: Reaper, bind: Callable[[], Any]) -> Any:
    """Harden the process, then call ``bind`` (which creates the listening server). Nothing is served before this returns."""
    ignore_signals(signal_mod)
    reaper.install()
    prctl(PR_SET_DUMPABLE, 0)
    reaper.start()
    return bind()


def libc_prctl() -> Callable[[int, int], None]:
    """``prctl(option, value)`` through ctypes; a non-zero result raises."""
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)

    def call(option: int, value: int) -> None:
        if libc.prctl(option, value, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "prctl failed")

    return call
