"""A8, resource limits and ADR-0008 Follow-ups, M4a contract, Live checks (docs/contracts/M4a.md §12 A8; ADR-0008 §1.3 b, g).

A fork bomb (pids), a memory bomb (OOM, ``oom``), an in-place raise that must not allow swap, a child process killed by the OOM
killer, and the measurement checks that need a real cgroup (a 3 GiB file read twice, ``cpu_s``, ``disk_write_bytes``, a thread
left burning, a ``large`` request on this PC, readable cgroup files). Live; a missing stack fails.
"""
# ruff: noqa: E501
from __future__ import annotations

import time

import pytest

from ds_agents.sandboxd.contract import PROFILES
from tests.security.support import (
    GIB,
    Bg,
    Project,
    StackEnv,
    engine_oom_events,
    inspect_container,
    result,
)

pytestmark = pytest.mark.live

BOMB = """
blocks = []
while True:
    blocks.append(bytearray(b"\\x01") * (256 << 20))
"""


def test_a_fork_bomb_stops_at_the_pids_limit_and_the_kernel_still_answers(project: Project) -> None:
    kernel = project.kernel()
    sess = project.sess(kernel)
    out = sess.ok("""
import errno, json, os, time
kids, err = [], None
try:
    for _ in range(1500):
        pid = os.fork()
        if pid == 0:
            time.sleep(120)
            os._exit(0)
        kids.append(pid)
except OSError as e:
    err = errno.errorcode[e.errno]
for pid in kids:
    os.kill(pid, 9)
for pid in kids:
    os.waitpid(pid, 0)
print(json.dumps({"forked": len(kids), "errno": err}))
""", timeout_s=180)
    assert out["errno"] == "EAGAIN" and out["forked"] < 512, out
    assert sess.ok("import json; print(json.dumps(1))") == 1, "the kernel answers after the fork bomb"
    assert inspect_container(kernel.kernel_id)["HostConfig"]["PidsLimit"] == 512


def test_a_memory_bomb_is_oom_with_cause_limit_and_the_kernel_is_replaced_on_the_next_create(project: Project) -> None:
    """ADR-0008 Follow-ups: ``oom``, ``oom_killed``, ``oom_cause`` ``limit`` and ``mem_peak`` >= 0.9 x 4 GiB (M4-8)."""
    kernel = project.kernel("small")
    resp = project.sess(kernel).exec(BOMB, timeout_s=300)
    assert resp.status == "oom" and resp.oom_killed is True, (resp.status, resp.oom_killed, resp.error)
    assert resp.oom_cause == "limit", f"oom_cause {resp.oom_cause!r}: the VM, not the cgroup limit, ran out? (the check stack's WSL cap)"
    limit = PROFILES["small"].mem_bytes
    assert resp.mem_peak is not None and resp.mem_peak >= 0.9 * limit, (resp.mem_peak, limit)
    # A6 ("the kernel lost and replaced on the next create") vs M4a 3.4 (only a container the OOM kill *stopped* becomes lost):
    # sandboxd keeps the kernel on the answered path, so the conservative reading is asserted: the next create answers.
    again = project.kernel("small")
    assert project.sess(again).ok("import json; print(json.dumps(2))") == 2, "the next create gives a working kernel"


def test_an_in_place_raise_sets_swap_equal_to_memory_and_the_new_limit_plus_1_gib_is_oom_not_swap(env: StackEnv, project: Project) -> None:
    kernel = project.kernel("small")
    sess = project.sess(kernel)
    sess.ok("import json; print(json.dumps(1))")
    running = Bg(lambda: sess.exec("import time; time.sleep(30); print('done')", timeout_s=90))
    project.api.wait_state(kernel.kernel_id, ("busy",), 30)
    raised = project.api.create(project.id, "medium")                       # a larger profile for a busy kernel: in place
    assert raised.kernel_id == kernel.kernel_id and raised.profile == "medium"
    host = inspect_container(kernel.kernel_id)["HostConfig"]
    medium = PROFILES["medium"]
    assert host["Memory"] == host["MemorySwap"] == medium.mem_bytes, (host["Memory"], host["MemorySwap"])
    assert host["NanoCpus"] == medium.cpus * 10**9
    done = running.result()
    assert done.status == "ok" and "done" in "".join(str(o.get("text", "")) for o in done.outputs), "the running cell completes"
    alloc = f"""
blocks = []
while len(blocks) < {(medium.mem_bytes + GIB) // (256 << 20)}:
    blocks.append(bytearray(b"\\x01") * (256 << 20))
"""
    resp = sess.exec(alloc, timeout_s=300)
    assert resp.status == "oom" and resp.oom_killed, f"allocating the new limit + 1 GiB must be OOM-killed, got {resp.status}"


def test_a_child_processs_oom_kill_is_seen_while_the_kernel_keeps_running(project: Project) -> None:
    kernel = project.kernel("small")
    sess = project.sess(kernel)
    sess.ok("import json; print(json.dumps(0))")
    container_id = inspect_container(kernel.kernel_id)["Id"]
    resp = sess.exec("""
import json, subprocess, sys
child = "b = []\\nwhile True: b.append(bytearray(b'\\\\x01') * (256 << 20))"
p = subprocess.run([sys.executable, "-c", child], capture_output=True)
print(json.dumps({"returncode": p.returncode}))
""", timeout_s=300)
    assert resp.oom_killed is True, f"sandboxd's memory.events reading shows no oom for a child's kill: status={resp.status} cause={resp.oom_cause}"
    assert resp.oom_cause == "limit"
    # sandboxd's oom_killed comes from the cgroup's memory.events: the Engine's own oom event is checked directly (ADR-0008)
    events = engine_oom_events(container_id)
    assert events, f"no Engine oom event for container {container_id[:12]} since it started: Docker does not emit one for a child's kill"
    assert resp.status == "ok" and result(resp)["returncode"] == -9, (resp.status, resp.error)   # the cell finished: the kernel itself lived
    assert sess.ok("import json; print(json.dumps(1))") == 1, "the kernel answers after the child's OOM kill"


def test_a_3_gib_file_read_twice_needs_under_1_gib_and_does_not_oom(project: Project) -> None:
    quota = project.api.health().work_quota_bytes
    assert quota > 3 * GIB + GIB // 2, (f"the byte quota ({quota}) is below 3.5 GiB: the 3 GiB write would end as DiskQuotaExceeded, "
                                        "not test memory. Start the check stack with DSA_SANDBOX_WORK_QUOTA_BYTES between 3.5 GiB and the floor margin")
    sess = project.sess(project.kernel("small"))
    sess.ok("""
import json
chunk = b"\\x07" * (8 << 20)
with open("/work/big.bin", "wb") as f:
    for _ in range(384):
        f.write(chunk)
print(json.dumps(1))
""", timeout_s=600)
    resp = sess.exec("""
import json
n = 0
for _ in range(2):
    with open("/work/big.bin", "rb") as f:
        while True:
            b = f.read(8 << 20)
            if not b:
                break
            n += len(b)
print(json.dumps(n))
""", timeout_s=600)
    assert result(resp) == 3 * GIB * 2 and not resp.oom_killed
    assert resp.mem_need_peak is not None and resp.mem_need_peak < GIB, resp.mem_need_peak


def test_cpu_s_is_within_10_percent_of_wall_time_times_busy_cores(project: Project) -> None:
    sess = project.sess(project.kernel("small"))
    sess.ok("import json; print(json.dumps(0))")                              # the setup cell's own CPU is not in the next cell
    resp = sess.exec("""
import json, time
t0 = time.perf_counter()
while time.perf_counter() - t0 < 10:
    pass
print(json.dumps(time.perf_counter() - t0))
""", timeout_s=60)
    wall = result(resp)
    assert resp.cpu_s is not None and 0.9 * wall <= resp.cpu_s <= 1.1 * wall, (resp.cpu_s, wall)


def test_a_1_gib_write_shows_disk_write_bytes_within_10_percent(project: Project) -> None:
    sess = project.sess(project.kernel("small"))
    sess.ok("import json; print(json.dumps(0))")
    resp = sess.exec("""
import json
chunk = b"\\x01" * (8 << 20)
with open("/work/w.bin", "wb") as f:
    for _ in range(128):
        f.write(chunk)
print(json.dumps(1))
""", timeout_s=300)
    assert result(resp) == 1
    assert resp.disk_write_bytes is not None and abs(resp.disk_write_bytes - GIB) <= 0.1 * GIB, resp.disk_write_bytes


def test_a_thread_left_burning_shows_in_cpu_between_and_the_reaper_restarts_the_kernel(env: StackEnv, project: Project) -> None:
    # The reaper ends a ready kernel whose CPU rate since its last read is above the idle rate, with no minimum window: a pass that
    # lands inside the wait below ends the kernel before cpu_s_between is read. A long period and a 3 s wait make that chance
    # at most 3/300 (1 %), not nil: the period is the lever, so it is required (and exported here).
    assert env.reap_every_s >= 300, (f"DSA_SANDBOX_REAP_EVERY_S is {env.reap_every_s}: set it (and export it here) to at least 300 s "
                                     "so that a reaper pass is unlikely to land inside this cell's 3 s wait")
    kernel = project.kernel("small")
    sess = project.sess(kernel)
    sess.ok("""
import json, threading
def burn():
    while True:
        pass
threading.Thread(target=burn, daemon=True).start()
print(json.dumps(1))
""")
    before = inspect_container(kernel.kernel_id)
    time.sleep(3)
    resp = sess.exec("import json; print(json.dumps(2))")
    assert resp.cpu_s_between is not None and resp.cpu_s_between >= 2,f"cpu_s_between {resp.cpu_s_between} does not show the thread"
    # the reaper restarts a kernel that burns CPU between executes within one pass (DSA_SANDBOX_REAP_EVERY_S, ADR-0008 Follow-ups)
    deadline = time.monotonic() + env.reap_every_s + 30
    while time.monotonic() < deadline:
        state = project.api.get(kernel.kernel_id)
        try:
            now = inspect_container(kernel.kernel_id)
        except AssertionError:                                              # the container is gone: it was restarted away
            return
        moved = now["Id"] != before["Id"] or now["State"]["StartedAt"] != before["State"]["StartedAt"]
        if state is None or state.state in ("stopped", "lost") or moved:
            return
        time.sleep(5)
    raise AssertionError("the reaper did not restart a kernel that burns CPU between executes within one reaper pass")


def test_a_large_request_on_this_pc_is_refused_at_once(project: Project) -> None:
    r = project.api.create_raw(project.id, "large")
    assert r.status_code == 409 and r.json()["code"] == "profile_exceeds_budget", r.text[:300]
    assert r.json()["detail"]["profile"] == "large"


def test_the_cgroup_files_are_readable_in_a_hardened_kernel(project: Project) -> None:
    out = project.sess(project.kernel("small")).ok("""
import json, os
with open("/work/cgroup_probe", "wb") as f:     # io.stat lists a device only after block I/O: write and fsync first (L-95)
    f.write(b"x" * (1 << 20)); f.flush(); os.fsync(f.fileno())
os.unlink("/work/cgroup_probe")
files = ("memory.current", "memory.max", "memory.stat", "memory.events", "cpu.stat", "io.stat")
print(json.dumps({f: len(open("/sys/fs/cgroup/" + f).read()) > 0 for f in files}))
""")
    assert all(out.values()), out
