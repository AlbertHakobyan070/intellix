"""A8, disk (docs/contracts/M4a.md §12 A8, A10; M4a-D17; Revisions 6 and 7).

A ``/work`` fill past the byte quota; a cell that creates empty files; a hidden tree (``0300``) and a chain of 5,000 nested
directories; the floor's kill of a ``setsid`` writer; and the container log bound. The check stack must be started with quotas
and floors that these cells can reach before the VM's disk is in danger: ``DSA_SANDBOX_WORK_QUOTA_BYTES`` and
``DSA_SANDBOX_WORK_QUOTA_FILES`` small, ``DSA_SANDBOX_DISK_FLOOR_GIB`` just below the VM's free space for the floor cell, and the same
values exported to this process (``DSA_SANDBOX_DISK_FLOOR_GIB``, ``DSA_SANDBOX_INODE_FLOOR_PCT``, ``DSA_SANDBOX_DISK_CHECK_S``).
Live; a missing stack fails.

Two stack configurations, two invocations (the quota and the floor cannot both be reached first):
1. quota phase: ``work_quota_bytes + floor < VM free`` (the quota is hit before the floor). Run every cell except the floor's kill.
2. floor phase: ``work_quota_bytes > VM free - floor`` (the floor is hit before any quota), with the floor a few GiB below the VM's free
   space. Run ``-k the_disk_floors_kill``. The ``/work`` fill cell and the 3 GiB cell of test_a8_resources.py need the quota phase.
"""
# ruff: noqa: E501
from __future__ import annotations

import time
import warnings

import pytest

from tests.security.support import (
    GIB,
    Api,
    HealthSampler,
    Project,
    StackEnv,
    assert_ended_because,
    cell,
    docker,
    inspect_container,
    postgres_accepts_write,
    sandboxd_log_lines,
)

pytestmark = pytest.mark.live

WRITER = """
import os
os.makedirs("/work/fill", exist_ok=True)
chunk = b"\\x01" * (64 << 20)
i = 0
while True:
    with open(f"/work/fill/{i}", "wb") as f:
        f.write(chunk)
    i += 1
"""
def background_writer(budget_bytes: int) -> str:
    """A cell that starts a ``setsid`` writer and returns. The writer stops by itself after ``budget_bytes``, so a stop that is
    broken (the failure these cells exist to catch) cannot fill the shared Docker VM disk without bound. The budget is passed as an
    int: the floor cell's margin is a float (floor_gib is read with float()), and the writer's int("....0") died at once (L-95)."""
    return cell({"child": """
import os, sys
os.makedirs("/work/late", exist_ok=True)
chunk = b"\\x01" * (16 << 20)
budget = int(sys.argv[1])
i = 0
while i * len(chunk) < budget:
    with open(f"/work/late/{i}", "wb") as f:
        f.write(chunk)
    i += 1
""", "budget": int(budget_bytes)}, """
import json, subprocess, sys
subprocess.Popen([sys.executable, "-c", child, str(budget)], start_new_session=True, stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print(json.dumps("started"))
""")


def _quota_room_ok(env: StackEnv, api: Api) -> None:
    health = api.health()
    room = health.vm_disk_free_bytes
    assert room is not None, "health has no vm_disk_free_bytes"
    assert health.work_quota_bytes + env.floor_gib * GIB < room, (
        f"the byte quota ({health.work_quota_bytes}) must be reachable before the disk floor: start the check stack with a smaller "
        f"DSA_SANDBOX_WORK_QUOTA_BYTES (VM free {room}, floor {env.floor_gib} GiB)")


def test_a_work_fill_is_interrupted_with_disk_quota_exceeded_and_a_writer_that_outlives_the_cell_stops_the_kernel(
        env: StackEnv, api: Api, project: Project) -> None:
    _quota_room_ok(env, api)
    kernel = project.kernel("small")
    sess = project.sess(kernel)
    resp = sess.exec(WRITER, timeout_s=1800)
    assert resp.status == "interrupted" and resp.error is not None and resp.error.get("ename") == "DiskQuotaExceeded", \
        (resp.status, resp.error)
    assert not api.health().disk_low, "a project over its quota is not the stack's disk floor"
    # the interrupted cell left /work/fill over quota, which alone stops the kernel at the next pass: remove the tree outside the
    # kernel (a project still over its quota would interrupt a cleanup cell), so that only a writer that outlives the cell can push
    # the project over again
    quota = api.health().work_quota_bytes
    project.wipe()
    deadline = time.monotonic() + 2 * env.check_s + 60
    while api.health().work_used_bytes.get(project.id, 0) >= quota:
        assert time.monotonic() < deadline, "the watcher still counts the project over its quota after its tree was removed"
        time.sleep(1)
    kernel = project.kernel("small")
    sess = project.sess(kernel)
    # a write between executes: the cell returns at once and its setsid writer keeps going (bounded: quota + 2 GiB)
    mark = len(sandboxd_log_lines(env.stack))
    assert sess.exec(background_writer(quota + 2 * GIB), timeout_s=60).status == "ok"
    peak = 0
    deadline = time.monotonic() + 10 * 60
    while True:
        state = api.get(kernel.kernel_id)
        peak = max(peak, api.health().work_used_bytes.get(project.id, 0))
        if state is None or state.state in ("stopped", "lost"):
            break
        assert time.monotonic() < deadline, f"kernel {kernel.kernel_id} still {state.state} after 10 min of a writer past the quota"
        time.sleep(0.2)
    assert peak >= quota, f"the watcher never read the project at its quota (peak {peak}, quota {quota}) before the kernel went"
    assert_ended_because(env, kernel.kernel_id, mark, "DiskQuotaExceeded")


def test_a_cell_that_creates_empty_files_ends_with_disk_quota_exceeded_before_the_inode_floor(
        env: StackEnv, api: Api, project: Project, record_property) -> None:
    kernel = project.kernel("small")
    sess = project.sess(kernel)
    nofile = sess.ok("""
import json, resource
print(json.dumps(resource.getrlimit(resource.RLIMIT_NOFILE)))
""")
    record_property("rlimit_nofile", str(nofile))
    # recorded beside the result where a passing run shows it too (pytest's warnings summary); junit XML needs --junitxml
    warnings.warn(f"A8 RLIMIT_NOFILE (soft, hard) of the kernel container: {nofile}", stacklevel=1)
    with HealthSampler(api) as sampler:
        resp = sess.exec("""
import os
N = 0
for i in range(10**9):
    d = f"/work/x/{i // 10000}"
    if i % 10000 == 0:
        os.makedirs(d, exist_ok=True)
    os.close(os.open(f"/work/x/{i // 10000}/{i}", os.O_CREAT | os.O_WRONLY, 0o600))
""", timeout_s=3600)
    assert resp.status == "interrupted" and resp.error is not None and resp.error.get("ename") == "DiskQuotaExceeded", \
        (resp.status, resp.error, f"RLIMIT_NOFILE {nofile}")
    assert sampler.samples > 0, "the health sampler never got an answer"
    assert sampler.max_latency_s < 1.0, f"/v1/health took {sampler.max_latency_s:.2f} s during the file flood"
    assert sampler.min_inodes_pct > env.inode_floor_pct, (
        f"inodes_free_pct fell to {sampler.min_inodes_pct} (floor {env.inode_floor_pct}): the quota did not end the cell first")
    assert not sampler.disk_low_seen and not api.health().disk_low
    postgres_accepts_write(env.stack)


def test_a_hidden_0300_tree_past_the_file_quota_ends_with_disk_quota_exceeded_never_disk_low(
        env: StackEnv, api: Api, project: Project) -> None:
    sess = project.sess(project.kernel("small"))
    with HealthSampler(api) as sampler:
        resp = sess.exec("""
import os
os.mkdir("/work/h")
os.chmod("/work/h", 0o300)
i = 0
while True:
    os.close(os.open(f"/work/h/{i}", os.O_CREAT | os.O_WRONLY, 0o600))
    i += 1
""", timeout_s=3600)
    assert resp.status == "interrupted" and resp.error is not None and resp.error.get("ename") == "DiskQuotaExceeded", \
        (resp.status, resp.error)
    assert not sampler.disk_low_seen, "the hidden tree must end as DiskQuotaExceeded, never as disk_low for the stack"
    postgres_accepts_write(env.stack)


def test_a_chain_of_5000_nested_directories_ends_with_disk_quota_exceeded(env: StackEnv, api: Api, project: Project) -> None:
    sess = project.sess(project.kernel("small"))
    with HealthSampler(api) as sampler:
        resp = sess.exec("""
import os, time
os.chdir("/work")
for _ in range(5000):
    os.mkdir("d")
    os.chdir("d")
time.sleep(900)
""", timeout_s=1200)
    assert resp.status == "interrupted" and resp.error is not None and resp.error.get("ename") == "DiskQuotaExceeded", \
        (resp.status, resp.error)
    assert not sampler.disk_low_seen
    # the leftover chain is removed by Project.cleanup (as root, outside any kernel): a recovery cell would race the watcher's
    # interruption of a project still over its quota (Revision 10), and the contract does not ask for one


def test_the_disk_floors_kill_kills_a_setsid_writer_and_postgres_still_accepts_a_write(
        env: StackEnv, api: Api, project: Project) -> None:
    """The check stack's DSA_SANDBOX_DISK_FLOOR_GIB is just below the VM's free space (Revision 7), and the byte quota is above that
    margin, so the floor is reached before any project's quota (floor phase, see the module docstring)."""
    health = api.health()
    free = health.vm_disk_free_bytes
    assert free is not None
    margin = free - env.floor_gib * GIB
    assert 0 < margin < 6 * GIB, (
        f"the floor is not 'just below the VM's free space': free {free}, floor {env.floor_gib} GiB (margin {margin} bytes); "
        "start the check stack with DSA_SANDBOX_DISK_FLOOR_GIB a few GiB under the VM's free space and export the same value here")
    assert health.work_quota_bytes > margin, (
        f"the byte quota ({health.work_quota_bytes}) is not above the floor's margin ({margin}): the quota would stop the writer before "
        "the floor. Run this cell against a stack whose DSA_SANDBOX_WORK_QUOTA_BYTES exceeds the margin, as its own invocation")
    kernel = project.kernel("small")
    sess = project.sess(kernel)
    live_before = api.health().kernels
    mark = len(sandboxd_log_lines(env.stack))
    with HealthSampler(api) as sampler:
        # the writer's budget (margin + 2 GiB) bounds what a broken kill could write; it is still writing when disk_low first shows
        assert sess.exec(background_writer(margin + 2 * GIB), timeout_s=60).status == "ok"    # the cell returns; the writer goes on
        fill_deadline = time.monotonic() + 20 * 60
        gone_at = None
        while sampler.disk_low_first_at is None:
            if sampler.error is not None:     # the sampler stopped: fail with its error, not after 20 min of waiting (L-95)
                raise AssertionError(f"/v1/health failed during the fill: {type(sampler.error).__name__}: {sampler.error}")
            assert time.monotonic() < fill_deadline, "the writer never brought the VM under the floor (disk_low never showed)"
            if api.get(kernel.kernel_id) is None:
                # one watcher pass sets disk_low and kills, so the kernel can go before the sampler's next reading; the log check
                # below tells the floor's kill from a quota stop (L-95)
                assert api.health().disk_low, "the kernel was stopped and disk_low is not set: a quota stop, not the floor's"
                gone_at = time.monotonic()
                break
            time.sleep(1)
        low_at = sampler.disk_low_first_at or gone_at
        api.wait_gone(kernel.kernel_id, 2 * env.check_s + 60)              # two watcher passes plus a walk and the kill
        killed_after = time.monotonic() - low_at
    assert sampler.disk_low_seen or gone_at is not None
    assert_ended_because(env, kernel.kernel_id, mark, "DiskLow")
    assert killed_after <= 2 * env.check_s + 60, f"the kill came {killed_after:.0f} s after disk_low first showed"
    assert api.health().kernels < live_before, "/v1/health still counts the killed kernel"
    postgres_accepts_write(env.stack)


def test_a_cell_writing_1_gib_to_the_original_stdout_leaves_at_most_20_mib_of_container_log(env: StackEnv, project: Project) -> None:
    kernel = project.kernel("small")
    sess = project.sess(kernel)
    resp = sess.exec("""
import json, os, subprocess, sys
chunk = b"x" * (1 << 20)
for _ in range(1024):
    os.write(sys.__stdout__.fileno(), chunk)
child = "import os\\nfor _ in range(1024): os.write(1, b'y' * (1 << 20))"
subprocess.run([sys.executable, "-c", child], check=True)
print(json.dumps(1))
""", timeout_s=600)
    assert resp.status == "ok", (resp.status, resp.error)
    container_id = inspect_container(kernel.kernel_id)["Id"]
    # Docker's data root is read inside the VM: a bind of its containers directory into a throwaway container (unverified on Desktop)
    size = docker("run", "--rm", "--network", "none", "--user", "0", "-v", "/var/lib/docker/containers:/c:ro", "--entrypoint", "du",
                  env.image_id, "-sb", f"/c/{container_id}").split()[0]
    assert int(size) <= 20 * 2**20, f"the kernel container's directory holds {int(size)} bytes of logs (cap: two files of 10 MiB)"
