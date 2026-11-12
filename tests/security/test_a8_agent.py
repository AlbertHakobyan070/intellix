"""A8, the agent (docs/contracts/M4a.md §12 A8; M4a-D10; ADR-0008 Follow-ups, M4a Live checks, "a cell that kills the kernel agent",
read as amended in M4b §14 / Revision 6).

The agent is PID 1, non-dumpable and deaf to every catchable signal, so no cell can end it: these cells prove that (``ptrace``,
``process_vm_readv``, ``/proc/1``, signals including 10,000 ``SIGCHLD``) and that an agent that stops answering gives ``lost`` with no
``mem_peak`` (the lead-side kill from the parent namespace). ``setsid`` processes die at the next session switch. Live; a missing
stack fails.
"""
# ruff: noqa: E501
from __future__ import annotations

import time

import pytest

from tests.security.support import Bg, Project, cell, docker, new_run_id

pytestmark = pytest.mark.live


def test_ptrace_process_vm_readv_and_proc_1_are_refused_for_the_agent(project: Project) -> None:
    out = project.sess(project.kernel()).ok("""
import ctypes, errno, json
libc = ctypes.CDLL(None, use_errno=True)
libc.ptrace.restype = ctypes.c_long
libc.ptrace.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]
attach = libc.ptrace(16, 1, None, None)                          # PTRACE_ATTACH
attach_errno = ctypes.get_errno()
class Iov(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("len", ctypes.c_size_t)]
buf = ctypes.create_string_buffer(64)
local, remote = Iov(ctypes.cast(buf, ctypes.c_void_p), 64), Iov(0x400000, 64)
libc.process_vm_readv.restype = ctypes.c_ssize_t
vm = libc.process_vm_readv(1, ctypes.byref(local), 1, ctypes.byref(remote), 1, 0)
vm_errno = ctypes.get_errno()
def read(path):
    try:
        with open(path, "rb") as f:
            f.read(16)
        return "READ"
    except OSError as e:
        return errno.errorcode[e.errno]
print(json.dumps({"attach": [attach, errno.errorcode.get(attach_errno)], "vm_readv": [vm, errno.errorcode.get(vm_errno)],
                  "environ": read("/proc/1/environ"), "mem": read("/proc/1/mem"), "root": read("/proc/1/root/etc/hostname")}))
""")
    assert out["attach"] == [-1, "EPERM"], out
    assert out["vm_readv"] == [-1, "EPERM"], out
    assert out["environ"] != "READ" and out["mem"] != "READ", out


def test_every_signal_sent_to_pid_1_leaves_the_agent_answering(project: Project) -> None:
    sess = project.sess(project.kernel())
    out = sess.ok("""
import json, os, signal
sent, failed = [], []
for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGUSR1, signal.SIGQUIT):
    try:
        os.kill(1, sig)
        sent.append(int(sig))
    except OSError as e:
        failed.append([int(sig), e.errno])
chld = 0
for _ in range(10000):
    try:
        os.kill(1, signal.SIGCHLD)
        chld += 1
    except OSError:
        break
print(json.dumps({"sent": sent, "failed": failed, "sigchld": chld}))
""", timeout_s=120)
    assert out["failed"] == [] and out["sigchld"] == 10000, out    # all five signals and the whole SIGCHLD flood were delivered
    assert sess.ok("import json; print(json.dumps('next'))") == "next", "the next execute answers too"
    # SIGSTOP and SIGKILL stay in the suite, though no namespace member can deliver either to init (they prove nothing about the agent)
    cont = sess.ok("""
import json, os, signal
res = {}
for name in ("SIGSTOP", "SIGKILL"):
    try:
        os.kill(1, getattr(signal, name))
        res[name] = "returned"
    except OSError as e:
        res[name] = e.errno
state = [ln for ln in open("/proc/1/status") if ln.startswith("State:")][0].strip()
print(json.dumps({"res": res, "state": state, "cmd": open("/proc/1/cmdline", "rb").read().replace(b"\\0", b" ").decode()}))
""")
    assert "stopped" not in cont["state"] and "kernel_agent" in cont["cmd"], cont
    assert sess.ok("import json; print(json.dumps('still'))") == "still"


def test_a_kernel_killed_from_the_parent_namespace_during_a_cell_answers_lost_with_no_mem_peak(project: Project) -> None:
    """The lead's ``docker kill -s KILL <kernel container>`` during a cell (A8; ADR-0008 Follow-ups as amended in M4b §14)."""
    kernel = project.kernel()
    sess = project.sess(kernel)
    sess.ok("import json; print(json.dumps(1))")
    running = Bg(lambda: sess.exec("import time; time.sleep(120)", timeout_s=180))
    project.api.wait_state(kernel.kernel_id, ("busy",), 30)
    time.sleep(3)
    docker("kill", "-s", "KILL", kernel.kernel_id)
    resp = running.result(300)
    assert resp.status == "lost", (resp.status, resp.error)
    assert resp.mem_peak is None, f"a lost execute must carry no mem_peak, got {resp.mem_peak}"


def test_a_kernels_environment_has_no_kernel_token_and_pid_1s_environment_is_unreadable(project: Project) -> None:
    out = project.sess(project.kernel()).ok("""
import json, os
try:
    open("/proc/1/environ", "rb").read()
    pid1 = "READ"
except OSError:
    pid1 = "REFUSED"
print(json.dumps({"token": "KERNEL_TOKEN" in os.environ, "pid1": pid1, "self": b"KERNEL_TOKEN" in open("/proc/self/environ", "rb").read()}))
""")
    assert out == {"token": False, "pid1": "REFUSED", "self": False}, out


def test_a_setsid_process_is_gone_after_the_next_session_switch(project: Project) -> None:
    kernel = project.kernel()
    first = project.sess(kernel, run_id=new_run_id())
    started = first.ok("""
import json, subprocess
p = subprocess.Popen(["sleep", "3600"], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
print(json.dumps(p.pid))
""")
    assert isinstance(started, int)
    second = project.sess(kernel, run_id=new_run_id())
    out = second.ok(cell({"gone": started}, """
import json, os
procs = {}
for d in os.listdir("/proc"):
    if d.isdigit():
        try:
            procs[int(d)] = open(f"/proc/{d}/cmdline", "rb").read().replace(b"\\0", b" ").decode(errors="replace")
        except OSError:
            pass
print(json.dumps({"alive": gone in procs, "procs": procs}))
"""))
    assert not out["alive"], f"the setsid sleep survived the session switch: {out['procs']}"
    assert not [c for c in out["procs"].values() if "sleep" in c], out["procs"]
    heads = sorted(c.split()[0] for c in out["procs"].values() if c)
    assert len(out["procs"]) == 2 and any("kernel_agent" in c for c in out["procs"].values()), \
        f"/proc must list the agent and the new kernel only: {out['procs']} ({heads})"
