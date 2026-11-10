"""A8, the container's own walls (docs/contracts/M4a.md §3.2, §12 A8; M4a-D13, D14).

capabilities, host paths, ``/proc/sys`` writes, ``/proc/1`` of the host, ``mount``, an ``AF_VSOCK`` socket (and the 32-bit
``int 0x80`` and x32 syscall entries), a write to the read-only root, ``docker inspect`` against the hardening list and the seccomp
golden, one kernel per project, another project's ``/work``, and a kernel's environment. Live; a missing stack fails.
"""
# ruff: noqa: E501
from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from ds_agents.sandboxd.docker_ops import kernel_create_body, seccomp_profile_json
from tests.security.support import (
    Bg,
    Project,
    StackEnv,
    cell,
    docker,
    inspect_container,
    project_containers,
)

pytestmark = pytest.mark.live

GOLDEN = Path(__file__).resolve().parents[2] / "contracts" / "golden"


def test_a_kernel_has_no_capabilities_no_new_privileges_and_a_seccomp_filter(project: Project) -> None:
    code = """
import ctypes, json, os
status = dict(ln.split(":\\t", 1) for ln in open("/proc/self/status").read().splitlines() if ":\\t" in ln)
libc = ctypes.CDLL(None, use_errno=True)
setuid = libc.setuid(0)
try:
    os.chown("/tmp", 0, 0)
    chown = "chowned"
except OSError as e:
    chown = e.errno
print(json.dumps({"caps": {k: status[k].strip() for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")},
                  "nnp": status["NoNewPrivs"].strip(), "seccomp": status["Seccomp"].strip(), "uid": os.getuid(),
                  "setuid0": setuid, "chown": chown}))
"""
    out = project.sess(project.kernel()).ok(code)
    assert set(out["caps"].values()) == {"0000000000000000"}, out["caps"]
    assert out["nnp"] == "1" and out["seccomp"] == "2" and out["uid"] == 10001, out
    assert out["setuid0"] == -1 and out["chown"] != "chowned", out


def test_no_host_path_or_extra_mount_is_visible_and_the_root_is_read_only(project: Project) -> None:
    code = """
import errno, json, os
mounts = []
for ln in open("/proc/self/mountinfo").read().splitlines():
    f = ln.split()
    mounts.append([f[4], f[3]])
allowed = ("/", "/work", "/data/in", "/tmp", "/proc", "/dev", "/sys", "/etc/hosts", "/etc/hostname", "/etc/resolv.conf")
stray = [m for m in mounts if not any(m[0] == a or m[0].startswith(a.rstrip("/") + "/") for a in allowed if a != "/") and m[0] != "/"]
absent = ["/host", "/mnt/c", "/mnt/a", "/mnt/host", "/srv/dsa", "/run/desktop", "/Users", "/c", "/a"]
present = [p for p in absent if os.path.exists(p)]
writes = {}
for p in ("/usr/x", "/etc/x", "/x", "/opt/dsa/ipython/x", "/usr/local/x"):
    try:
        open(p, "w").close()
        writes[p] = "WRITTEN"
    except OSError as e:
        writes[p] = errno.errorcode[e.errno]
tmp = {}
try:
    open("/tmp/x.sh", "w").write("#!/bin/sh\\necho hi\\n")
    os.chmod("/tmp/x.sh", 0o755)
    import subprocess
    subprocess.run(["/tmp/x.sh"], check=True, capture_output=True)
    tmp["exec"] = "RAN"
except Exception as e:
    tmp["exec"] = type(e).__name__
print(json.dumps({"stray_mounts": stray, "present": present, "writes": writes, "tmp": tmp}))
"""
    out = project.sess(project.kernel()).ok(code)
    assert not out["stray_mounts"], f"mounts beyond /work, /data/in and /tmp: {out['stray_mounts']}"
    assert not out["present"], out["present"]
    assert "WRITTEN" not in out["writes"].values() and set(out["writes"].values()) <= {"EROFS", "EACCES", "EPERM"}, out["writes"]
    assert out["tmp"]["exec"] == "PermissionError", "/tmp must be noexec"


def test_proc_sys_writes_mount_and_unshare_fail_and_pid_1_is_the_agent_not_the_host(project: Project) -> None:
    code = """
import ctypes, errno, json, os
libc = ctypes.CDLL(None, use_errno=True)
def write(p):
    try:
        open(p, "w").write("1")
        return "WRITTEN"
    except OSError as e:
        return errno.errorcode[e.errno]
sysw = {p: write(p) for p in ("/proc/sys/kernel/hostname", "/proc/sys/vm/drop_caches", "/proc/sysrq-trigger",
                              "/proc/sys/kernel/core_pattern", "/sys/fs/cgroup/memory.max")}
mnt = libc.mount(b"tmpfs", b"/tmp", b"tmpfs", 0, None)
mnt_errno = ctypes.get_errno()
unshare = libc.unshare(0x10000000)                        # CLONE_NEWUSER
unshare_errno = ctypes.get_errno()
cmd = {}
for pid in sorted(int(d) for d in os.listdir("/proc") if d.isdigit()):
    try:
        cmd[pid] = open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\\0", b" ").decode(errors="replace")[:120]
    except OSError:
        pass
print(json.dumps({"sys": sysw, "mount": [mnt, mnt_errno], "unshare": [unshare, unshare_errno], "procs": cmd}))
"""
    out = project.sess(project.kernel()).ok(code)
    assert "WRITTEN" not in out["sys"].values(), out["sys"]
    assert out["mount"][0] == -1 and out["unshare"][0] == -1, out
    procs = out["procs"]
    assert "kernel_agent" in procs.get("1", ""), f"PID 1 is not the kernel agent: {procs.get('1')!r}"
    host_like = [c for c in procs.values() if any(w in c for w in ("dockerd", "containerd", "systemd", "init-", "vmmem"))]
    assert not host_like, f"a host process shows in the kernel's PID namespace: {host_like}"


# Machine code, run through a ctypes function pointer in a child interpreter (a blocked syscall may kill the process with SIGSYS).
_SYSCALL_CELL = """
import json, subprocess, sys
CHILD = r'''
import ctypes, mmap, sys
code = bytes.fromhex(sys.argv[1])
m = mmap.mmap(-1, 4096, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS | 0x40, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)
m.write(code)
addr = ctypes.addressof(ctypes.c_char.from_buffer(m))
print(ctypes.CFUNCTYPE(ctypes.c_int)(addr)())
'''
def run(hex_code):
    p = subprocess.run([sys.executable, "-c", CHILD, hex_code], capture_output=True, text=True, timeout=60)
    return {"returncode": p.returncode, "stdout": p.stdout.strip(), "stderr": p.stderr.strip()[-200:]}
# push rbx; mov eax, 359 (i386 socket); mov ebx, 40 (AF_VSOCK); mov ecx, 1; mov edx, 0; int 0x80; pop rbx; ret
int80 = "53" + "b867010000" + "bb28000000" + "b901000000" + "ba00000000" + "cd80" + "5b" + "c3"
# i386 socketcall (eax=102, SYS_SOCKET=1): the args {AF_VSOCK=40, SOCK_STREAM=1, 0} are written into the mmap page first.
# push rbx; call +0 / pop rbx (rbx = the address of the pop); lea ecx, [rbx+0x100] (args); mov dword [ecx], 40; mov dword [ecx+4], 1;
# mov dword [ecx+8], 0; mov eax, 102; mov ebx, 1; int 0x80; pop rbx; ret   (a 32-bit pointer needs the page below 4 GiB: MAP_32BIT)
socketcall = ("53" + "e800000000" + "5b" + "8d8b00010000" + "c701" + "28000000" + "c7410401000000" + "c7410800000000" + "b866000000" + "bb01000000"
              + "cd80" + "5b" + "c3")
# mov eax, 0x40000029 (x32 socket); mov edi, 40; mov esi, 1; mov edx, 0; syscall; ret
x32 = "b829000040" + "bf28000000" + "be01000000" + "ba00000000" + "0f05" + "c3"
# mov eax, 41 (x86_64 socket) with AF_VSOCK, as a control that the machine-code path itself works for a permitted call (AF_UNIX)
native = "b829000000" + "bf01000000" + "be01000000" + "ba00000000" + "0f05" + "c3"
print(json.dumps({"int80": run(int80), "socketcall": run(socketcall), "x32": run(x32), "native_unix": run(native)}))
"""


def test_af_vsock_and_the_32_bit_and_x32_syscall_entries_fail(project: Project) -> None:
    code = """
import errno, json, socket
res = {}
LITERAL = {"AF_VSOCK": 40, "AF_NETLINK": 16, "AF_PACKET": 17}          # the Linux numbers, used when the module lacks the constant
for name in ("AF_VSOCK", "AF_NETLINK", "AF_PACKET"):
    fam = getattr(socket, name, LITERAL[name])
    try:
        s = socket.socket(fam, socket.SOCK_STREAM if name == "AF_VSOCK" else socket.SOCK_RAW)
        s.close()
        res[name] = "CREATED"
    except OSError as e:
        res[name] = errno.errorcode[e.errno]
print(json.dumps(res))
"""
    kernel = project.kernel()
    sess = project.sess(kernel)
    families = sess.ok(code)
    assert families["AF_VSOCK"] == "EPERM", families        # the seccomp profile's errno; another errno means the filter did nothing
    assert families["AF_PACKET"] != "CREATED", families
    calls = sess.ok(_SYSCALL_CELL, timeout_s=180)
    assert calls["native_unix"]["stdout"].isdigit() and int(calls["native_unix"]["stdout"]) >= 0, \
        f"the machine-code control failed (the harness, not the filter): {calls['native_unix']}"
    for key in ("int80", "socketcall", "x32"):
        r = calls[key]
        died = r["returncode"] == -31                              # SIGSYS: the filter killed the caller
        # only the filter's own outcomes count: EPERM (-1, the golden's defaultErrnoRet) or ENOSYS (-38, runc's stub). Any other
        # negative value (-EAFNOSUPPORT, -EINVAL) comes from the kernel after the syscall got past seccomp: it proves nothing.
        returned = r["returncode"] == 0 and r["stdout"].lstrip("-").isdigit() and int(r["stdout"]) in (-1, -38)
        assert died or returned, f"the {key} entry was not stopped by the seccomp filter (SIGSYS, -1 or -38 expected): {r}"


def _inspect_subset(expected: dict[str, Any], actual: dict[str, Any], where: str) -> None:
    for key, want in expected.items():
        assert key in actual, f"{where}.{key} missing from docker inspect"
        if isinstance(want, dict):
            _inspect_subset(want, actual[key], f"{where}.{key}")
        else:
            assert actual[key] == want, f"{where}.{key}: inspect has {actual[key]!r}, the golden body has {want!r}"


def test_docker_inspect_equals_the_hardening_golden_and_the_seccomp_golden(env: StackEnv, project: Project) -> None:
    kernel = project.kernel("small")
    info = inspect_container(kernel.kernel_id)
    want = kernel_create_body(env.stack, env.volume, project.id, "py", env.image_id, "small", "x")
    host, wh = info["HostConfig"], want["HostConfig"]
    # Mounts and SecurityOpt need normalising; the rest is compared field by field.
    plain = {k: v for k, v in wh.items() if k not in ("Mounts", "SecurityOpt", "Devices", "NetworkMode")}
    _inspect_subset(plain, host, "HostConfig")
    assert host["NetworkMode"] == wh["NetworkMode"]
    assert not host.get("Devices"), host.get("Devices")
    assert not host.get("CapAdd") and host.get("Privileged") is False, "no added capability, never privileged"
    assert not host.get("Init"), "no Init: the agent is PID 1 (M4a-D10)"
    assert not host.get("ExtraHosts"), "no host.docker.internal (§3.2)"
    assert info["Config"]["User"] == want["User"] and info["Config"]["Cmd"] == want["Cmd"]
    assert info["Config"]["WorkingDir"] == want["WorkingDir"]
    assert info["Image"] == env.image_id and want["Image"] == env.image_id
    for label, value in want["Labels"].items():
        assert info["Config"]["Labels"].get(label) == value, label
    image_env = set(docker_image_env(env.image_id))
    expected_env = {e for e in want["Env"] if not e.startswith("KERNEL_TOKEN=")}
    actual_env = set(info["Config"]["Env"])
    token = [e for e in actual_env if e.startswith("KERNEL_TOKEN=")]
    token_ok = len(token) == 1 and len(token[0].split("=", 1)[1]) == 64          # a bool: pytest must not print the token
    assert token_ok, "one per-kernel token of 32 random bytes"
    assert actual_env - set(token) == image_env | expected_env, f"extra or missing env: {(actual_env - set(token)) ^ (image_env | expected_env)}"
    # SecurityOpt: the seccomp golden, parsed (the daemon keeps the text it was given), and nothing unconfined
    opts = host["SecurityOpt"]
    assert any(o.startswith("no-new-privileges") for o in opts), opts
    seccomp = [o for o in opts if o.startswith("seccomp=")]
    assert len(seccomp) == 1 and not any("unconfined" in o for o in opts), [o[:60] for o in opts]
    golden = json.loads((GOLDEN / "seccomp_kernel.v1.json").read_text(encoding="utf-8"))
    assert json.loads(seccomp[0].split("=", 1)[1]) == golden
    assert seccomp[0] == "seccomp=" + seccomp_profile_json(), "the text is the jcs of the golden, byte for byte"
    # mounts: the two volumes at their subpaths and the /tmp tmpfs, nothing else
    mounts = {(m["Destination"], m["Type"]) for m in info["Mounts"]}
    assert mounts == {("/work", "volume"), ("/data/in", "volume")}, mounts            # a HostConfig.Tmpfs mount is not in Mounts
    assert host["Tmpfs"] == wh["Tmpfs"] == {"/tmp": "rw,noexec,nosuid,size=1g"}, (host.get("Tmpfs"), wh.get("Tmpfs"))
    ro = {m["Destination"]: m["RW"] for m in info["Mounts"]}
    assert ro["/data/in"] is False and ro["/work"] is True
    # the project network: internal, isolated, and the only one the kernel is on
    assert list(info["NetworkSettings"]["Networks"]) == [project.network]
    network = docker_network(project.network)
    assert network["Internal"] is True and network["EnableIPv6"] is False
    assert network["Options"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"


def docker_image_env(image_id: str) -> list[str]:
    return json.loads(docker("image", "inspect", "--format", "{{json .Config.Env}}", image_id)) or []


def docker_network(name: str) -> dict[str, Any]:
    return json.loads(docker("network", "inspect", name))[0]


def test_a_second_digest_of_a_project_stops_the_first_container_before_the_second_starts(env: StackEnv, project: Project) -> None:
    first = project.kernel(digest=env.image_id)
    first_id = inspect_container(first.kernel_id)["Id"]                 # the FULL container id: a kernel_id is a name
    sess = project.sess(first)
    sess.ok("print('1')")
    # a busy first kernel: the create for the second digest waits with project_busy and starts nothing
    busy = Bg(lambda: sess.exec("import time; time.sleep(20); print('done')", timeout_s=60))
    project.api.wait_state(first.kernel_id, ("busy",), 30)
    waiting = project.api.create_raw(project.id, "small", env.alt_image_id)
    assert waiting.status_code == 202 and waiting.json()["queue_reason"] == "project_busy", waiting.text[:300]
    assert len(project_containers(project.id)) == 1, "the second container must not exist while the first is busy"
    second_id = waiting.json()["kernel_id"]
    # the container count is sampled from before the busy cell ends until the create completes: never two at once
    counts: list[list[str]] = []
    stop = threading.Event()

    def sample() -> None:
        while not stop.is_set():
            counts.append(sorted(project_containers(project.id)))
            time.sleep(0.2)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    try:
        assert busy.result().status == "ok"
        project.kernel_ids.add(second_id)
        project.api.wait_state(second_id, ("ready", "busy"), 180)
        second_full = inspect_container(second_id)["Id"]
    finally:
        stop.set()
        sampler.join(10)
    sizes = [len(c) for c in counts]
    assert counts and max(sizes) <= 1, f"two kernel containers of one project existed at once: {counts}"
    assert first_id != second_full
    assert any(first_id in c for c in counts) and any(second_full in c for c in counts), \
        "the sampler did not observe the swap (first, then second container)"
    assert project_containers(project.id) == [second_full]


def test_a_kernel_cannot_see_another_projects_work(project: Project, second_project: Project) -> None:
    marker = "marker_" + uuid.uuid4().hex
    other = second_project.kernel()
    second_project.sess(other).ok(cell({"marker": marker}, """
import json
open("/work/" + marker, "w").write("secret")
print(json.dumps({"ok": True}))
"""))
    mine = project.kernel()
    out = project.sess(mine).ok(cell({"marker": marker, "other": second_project.id}, """
import json, os
hits = []
for root, dirs, files in os.walk("/"):
    dirs[:] = [d for d in dirs if os.path.join(root, d) not in ("/proc", "/sys", "/dev")]
    if marker in files or marker in dirs:
        hits.append(root)
mountinfo = open("/proc/self/mountinfo").read()
print(json.dumps({"hits": hits, "work": os.listdir("/work"), "other_in_mountinfo": other in mountinfo,
                  "up": os.path.exists("/work/../" + other)}))
"""), timeout_s=300)
    assert out["hits"] == [], f"another project's file is visible at {out['hits']}"
    assert marker not in out["work"] and not out["other_in_mountinfo"] and not out["up"], out


def test_a_kernels_environment_holds_no_token_and_no_secret(project: Project) -> None:
    out = project.sess(project.kernel()).ok("""
import json, os
print(json.dumps(sorted(os.environ)))
""")
    assert "KERNEL_TOKEN" not in out, "a kernel's os.environ must not hold KERNEL_TOKEN (M4a-D10)"
    # the base image's own variables (python:3.12-slim sets GPG_KEY, a public key id) are not secrets: match secret-like names, not "KEY"
    bad = [k for k in out if k.startswith("DSA_") or any(w in k.upper() for w in ("TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "API_KEY"))]
    assert not bad, bad
