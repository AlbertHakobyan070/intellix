"""Self-protection (docs/contracts/M4a.md §4.1; M4a-D10): signals, ``prctl``, the reaper and the process purge (M4-2).

Everything runs through injected layers: the Windows host has neither ``kill(-1)`` nor ``/proc`` nor ``prctl``, and a real
``kill(-1, SIGKILL)`` outside a container would end the developer's session.
"""
from __future__ import annotations

import errno
import threading

import pytest

from ds_agents.kernel_agent import hardening
from ds_agents.kernel_agent.hardening import (
    HostOps,
    PurgeError,
    Reaper,
    ignore_signals,
    purge,
    startup,
)
from tests.kernel_agent.support import RecordingOps, World


class FakeSignal:
    """A Linux-numbered ``signal`` module that records dispositions."""

    SIG_IGN, SIG_DFL = "IGN", "DFL"
    SIGHUP, SIGINT, SIGQUIT, SIGKILL, SIGUSR1, SIGUSR2, SIGTERM, SIGCHLD, SIGSTOP = 1, 2, 3, 9, 10, 12, 15, 17, 19

    def __init__(self, extra=(40, 41)):
        self.table = {}
        self._valid = {1, 2, 3, 4, 6, 9, 10, 11, 12, 13, 14, 15, 17, 18, 19, 20, *extra}
        self.reserved = set()                   # numbers whose signal() raises EINVAL, like glibc's reserved real-time ones

    def valid_signals(self):
        return set(self._valid)

    def signal(self, sig, handler):
        if sig in self.reserved:
            raise OSError(errno.EINVAL, "reserved")
        self.table[sig] = handler

    def getsignal(self, sig):
        return self.table.get(sig, self.SIG_DFL)

    def set_wakeup_fd(self, fd, *, warn_on_full_buffer=True):
        self.wakeup = (fd, warn_on_full_buffer)
        return -1


def test_every_catchable_signal_but_sigchld_is_ignored_and_only_sigchld_has_a_handler():
    sig, world = FakeSignal(), World()
    order = []
    reaper = Reaper(RecordingOps(world), signal_mod=sig)
    startup(ops=RecordingOps(world), signal_mod=sig, prctl=lambda *a: order.append(("prctl", a)), reaper=reaper,
            bind=lambda: order.append(("bind", dict(sig.table))))
    at_bind = dict(order[-1][1])
    for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGUSR1", "SIGUSR2", "SIGQUIT"):
        assert at_bind[getattr(sig, name)] == sig.SIG_IGN, name
    assert callable(at_bind[sig.SIGCHLD])
    handlers = {n for n, h in at_bind.items() if h != sig.SIG_IGN}
    assert handlers == {sig.SIGCHLD}
    assert sig.SIGKILL not in at_bind and sig.SIGSTOP not in at_bind
    assert {40, 41} <= set(at_bind)                  # real-time numbers are in signal.valid_signals() too
    reaper.stop()


def test_prctl_dumpable_zero_is_called_before_the_server_binds():
    sig, world, order = FakeSignal(), World(), []
    reaper = Reaper(RecordingOps(world), signal_mod=sig)
    startup(ops=RecordingOps(world), signal_mod=sig, prctl=lambda option, value: order.append(("prctl", option, value)),
            reaper=reaper, bind=lambda: order.append("bind"))
    assert order == [("prctl", 4, 0), "bind"]        # PR_SET_DUMPABLE is 4
    reaper.stop()


def test_a_reserved_realtime_signal_that_the_libc_refuses_is_tolerated_but_a_normal_one_is_not():
    sig = FakeSignal()
    sig.reserved = {40}
    assert 40 not in ignore_signals(sig) and 41 in ignore_signals(sig)
    sig.reserved = {2}
    with pytest.raises(OSError):
        ignore_signals(sig)


def test_the_sigchld_wake_up_goes_through_set_wakeup_fd_and_the_python_handler_does_nothing():
    # L-94: an Event.set in the handler deadlocked PID 1 under a SIGCHLD flood (a second signal inside the first handler).
    sig, world = FakeSignal(), World()
    reaper = Reaper(RecordingOps(world), signal_mod=sig)
    reaper.install()
    fd, warn = sig.wakeup
    assert fd == reaper._w.fileno() and warn is False and reaper._w.getblocking() is False
    handler = sig.table[sig.SIGCHLD]
    assert handler is hardening._no_op
    before = list(world.events)
    for _ in range(1000):
        assert handler(sig.SIGCHLD, None) is None
    assert world.events == before                    # the handler reaps nothing and takes no lock
    reaper.stop()


def test_the_reaper_thread_reaps_after_a_byte_on_the_wakeup_socket():
    sig, world = FakeSignal(), World()
    reaper = Reaper(RecordingOps(world), signal_mod=sig, poll_s=30.0)    # the poll cannot be what reaps
    reaper.install()
    reaper.start()
    reaper._w.send(b"\x11")                           # what the C-level handler writes for SIGCHLD
    for _ in range(200):
        if "reap" in world.events:
            break
        threading.Event().wait(0.01)
    reaper.stop()
    assert "reap" in world.events


FLOOD = r"""
import os, signal, sys, threading, time
from ds_agents.kernel_agent.hardening import HostOps, Reaper, ignore_signals
ignore_signals(signal)
reaper = Reaper(HostOps(), poll_s=0.05)
reaper.install()
reaper.start()
child = os.fork()
if child == 0:
    for _ in range(10000):
        os.kill(os.getppid(), signal.SIGCHLD)
    os._exit(0)
deadline = time.monotonic() + 20
while time.monotonic() < deadline:             # the main thread keeps working through the flood, as serve_forever does
    threading.Event().set()
    try:
        if os.waitpid(child, os.WNOHANG)[0]:
            break
    except ChildProcessError:                  # the reaper got there first
        break
time.sleep(0.2)
threading.Thread(target=lambda: None).start()  # a new thread still starts: no lock is held by a stuck handler
reaper.stop()
print("alive")
"""


@pytest.mark.posix
def test_a_sigchld_flood_does_not_wedge_the_main_thread():
    """A8 (test_every_signal_sent_to_pid_1_leaves_the_agent_answering) found the main thread deadlocked after 10,000 SIGCHLDs."""
    import subprocess
    import sys

    assert sys.platform == "linux", "posix tests run on Linux only (M4a §10)"
    done = subprocess.run([sys.executable, "-c", FLOOD], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == "alive", (done.returncode, done.stdout, done.stderr[-2000:])


def test_purge_kills_all_then_reaps_until_only_the_agent_remains_then_wipes_tmp():
    world = World()
    purge(RecordingOps(world, strays=2))
    ev = world.events
    assert ev[0] == "kill_all" and ev[-2:] == ["wipe_tmp", "mkdirs"]
    assert ev.count("pids") == 3                     # two listings with a stray, then only the agent
    assert ev.index("reap") < ev.index("pids") < ev.index("wipe_tmp")
    assert "wipe_tmp" not in ev[: ev.index("pids") + 1]


def test_purge_fails_loudly_when_a_process_will_not_go_away():
    with pytest.raises(PurgeError):
        purge(RecordingOps(World(), strays=10**9), timeout_s=0.5)


class RealKillOps(RecordingOps):
    """Everything recorded but ``kill_all``, which is the production call."""

    kill_all = HostOps.kill_all


def _patch_os(monkeypatch, kill):
    from ds_agents.kernel_agent import hardening

    monkeypatch.setattr(hardening.os, "kill", kill)
    monkeypatch.setattr(hardening.signal, "SIGKILL", 9, raising=False)       # absent on the Windows host


def test_the_real_kill_all_signals_pid_minus_one_with_sigkill(monkeypatch):
    calls = []
    _patch_os(monkeypatch, lambda *a: calls.append(a))
    HostOps.kill_all(RecordingOps(World()))
    assert calls == [(-1, 9)]


def test_the_real_reap_polls_waitpid_minus_one_wnohang_until_nothing_is_left(monkeypatch):
    from ds_agents.kernel_agent import hardening

    answers, calls = [(5, 0), (6, 0), (0, 0)], []
    monkeypatch.setattr(hardening.os, "WNOHANG", 1, raising=False)
    monkeypatch.setattr(hardening.os, "waitpid", lambda *a: calls.append(a) or answers.pop(0), raising=False)
    HostOps.reap(RecordingOps(World()))
    assert calls == [(-1, 1)] * 3


def test_the_real_pids_parses_the_proc_listing(tmp_path):
    for name in ("1", "37", "self", "sys", "cpuinfo"):
        (tmp_path / name).mkdir()
    assert HostOps(proc=str(tmp_path)).pids() == [1, 37]


def test_kill_minus_one_with_no_other_process_is_not_an_error_so_the_first_purge_of_a_fresh_container_completes(monkeypatch):
    def esrch(*a):
        raise ProcessLookupError(errno.ESRCH, "no process")

    _patch_os(monkeypatch, esrch)
    world = World()
    purge(RealKillOps(world))
    assert world.events == ["reap", "pids", "wipe_tmp", "mkdirs"]


def test_any_other_error_from_kill_minus_one_still_raises(monkeypatch):
    def eperm(*a):
        raise PermissionError(errno.EPERM, "no")

    _patch_os(monkeypatch, eperm)
    with pytest.raises(PermissionError):
        purge(RealKillOps(World()))


def test_the_kernel_launcher_hook_restores_sig_dfl_for_every_signal_but_sigkill_and_sigstop():
    from ds_agents.kernel_agent.hardening import reset_signals

    sig = FakeSignal()
    ignore_signals(sig)
    done = reset_signals(sig)
    assert all(sig.table[n] == sig.SIG_DFL for n in sig.valid_signals() if n not in (sig.SIGKILL, sig.SIGSTOP))
    assert sig.SIGKILL not in sig.table and sig.SIGKILL not in done and sig.SIGTERM in done and sig.SIGCHLD in done


def test_the_real_tmp_wipe_removes_every_entry_and_recreates_the_runtime_dirs(tmp_path):
    tmp = tmp_path / "tmp"
    (tmp / "jupyter").mkdir(parents=True)
    (tmp / "jupyter" / "kernel-1.json").write_text("{}")
    (tmp / ".ipython" / "profile_default" / "startup").mkdir(parents=True)
    (tmp / ".ipython" / "profile_default" / "startup" / "00.py").write_text("x")
    (tmp / "stray.txt").write_text("x")
    ops = HostOps(tmp=str(tmp), environ={"JUPYTER_RUNTIME_DIR": str(tmp / "jupyter"), "MPLCONFIGDIR": str(tmp / "mpl")})
    ops.wipe_tmp()
    ops.recreate_runtime_dirs()
    assert sorted(p.name for p in tmp.iterdir()) == ["jupyter", "mpl"]
    assert not list((tmp / "jupyter").iterdir())


@pytest.mark.posix
def test_a_directory_a_cell_left_at_mode_000_does_not_stop_the_purge(tmp_path):
    import os
    import sys

    assert sys.platform == "linux", "posix tests run on Linux only (M4a §10)"
    tmp = tmp_path / "tmp"
    inner = tmp / "a" / "b"
    inner.mkdir(parents=True)
    (inner / "f").write_text("x")
    os.chmod(inner, 0)
    os.chmod(tmp / "a", 0o300)
    HostOps(tmp=str(tmp), environ={}).wipe_tmp()
    assert list(tmp.iterdir()) == []
