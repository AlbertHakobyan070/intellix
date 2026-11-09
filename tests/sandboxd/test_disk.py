"""M4-1 acceptance: sandboxd's disk watcher (docs/contracts/M4a.md §3.4, M4a-D17; Revisions 6 and 7).

The Windows host has no ``O_NOFOLLOW``, ``O_DIRECTORY``, ``dir_fd`` or ``os.fwalk``, so every default test of the descriptor-only
walk drives it through ``FakeOs``, an injected ``os`` layer holding an in-memory tree (M4a §10). It also serves test_staging and
test_app. The real-syscall forms carry the ``posix`` marker and fail off Linux.
"""
# ruff: noqa: E501
from __future__ import annotations

import asyncio
import errno
import os
import stat
import sys
import time
from collections import namedtuple
from contextlib import contextmanager
from dataclasses import dataclass, field

import pytest

from ds_agents.sandboxd import app as app_module
from ds_agents.sandboxd import disk
from ds_agents.sandboxd.disk import WALK_MAX_DEPTH, walk_work

Vfs = namedtuple("Vfs", "f_bavail f_frsize f_favail f_files")
Stat = namedtuple("Stat", "st_mode st_size st_dev")


@dataclass
class Node:
    kind: str = "dir"                     # dir | file | link | dev
    size: int = 0
    data: bytes = b""
    children: dict[str, Node] = field(default_factory=dict)
    open_error: OSError | None = None
    list_error: OSError | None = None
    stat_error: OSError | None = None
    dev: int = 1

    @property
    def mode(self) -> int:
        return {"dir": stat.S_IFDIR, "file": stat.S_IFREG, "link": stat.S_IFLNK, "dev": stat.S_IFCHR}[self.kind]

    def stat(self) -> Stat:
        return Stat(self.mode, len(self.data) if self.data else self.size, self.dev)


def dir_(**children: Node) -> Node:
    return Node("dir", children=dict(children))


def file_(data: bytes = b"", size: int = 0) -> Node:
    return Node("file", data=data, size=size)


class Entry:
    def __init__(self, name: str, node: Node) -> None:
        self.name, self.node = name, node

    def is_dir(self, follow_symlinks: bool = True) -> bool:
        assert follow_symlinks is False, "an entry must be classified without following symlinks (Revision 7)"
        return self.node.kind == "dir"

    def stat(self, follow_symlinks: bool = True) -> Stat:
        assert follow_symlinks is False
        if self.node.stat_error:
            raise self.node.stat_error
        return self.node.stat()


class FakeOs:
    """The injected os layer: the same calls as ``disk.RealOs``, over an in-memory tree rooted at ``root_path``."""

    O_RDONLY, O_DIRECTORY, O_NOFOLLOW, O_NONBLOCK = 0, 0o200000, 0o400000, 0o4000

    def __init__(self, root_path: str | None = None, root: Node | None = None, vfs: Vfs | None = None) -> None:
        self.roots: dict[str, Node] = {} if root_path is None else {root_path: root if root is not None else dir_()}
        self.vfs = vfs or Vfs(10**9, 4096, 10**6, 10**6)
        self.fds: dict[int, tuple[Node, int]] = {}
        self.opens: list[tuple[str, int, int | None]] = []
        self.scandir_calls = 0
        self.entries_yielded = 0
        self.scandir_sleep = 0.0
        self._next = 3

    def open(self, path: str, flags: int, *, dir_fd: int | None = None) -> int:
        self.opens.append((path, flags, dir_fd))
        if dir_fd is None:
            if path not in self.roots:
                raise FileNotFoundError(errno.ENOENT, path)
            node = self.roots[path]
        else:
            node = self.fds[dir_fd][0].children.get(path)
            if node is None:
                raise FileNotFoundError(errno.ENOENT, path)
        if node.open_error:
            raise node.open_error
        if node.kind == "link":
            raise OSError(errno.ELOOP, "too many levels of symbolic links", path)
        if flags & self.O_DIRECTORY and node.kind != "dir":
            raise NotADirectoryError(errno.ENOTDIR, path)
        fd, self._next = self._next, self._next + 1
        self.fds[fd] = (node, 0)
        return fd

    def close(self, fd: int) -> None:
        del self.fds[fd]

    @contextmanager
    def scandir(self, fd: int):
        node = self.fds[fd][0]
        self.scandir_calls += 1
        if self.scandir_sleep:
            time.sleep(self.scandir_sleep)
        if node.list_error:
            raise node.list_error

        def entries():
            for name, child in list(node.children.items()):
                self.entries_yielded += 1
                yield Entry(name, child)

        yield entries()

    def fstat(self, fd: int) -> Stat:
        return self.fds[fd][0].stat()

    def read(self, fd: int, n: int) -> bytes:
        node, offset = self.fds[fd]
        chunk = node.data[offset:offset + n]
        self.fds[fd] = (node, offset + len(chunk))
        return chunk

    def statvfs(self, path: str) -> Vfs:
        if isinstance(self.vfs, Exception):
            raise self.vfs
        return self.vfs

    def open_fds(self) -> int:
        return len(self.fds)


ROOT = "/srv/dsa/projects/p1/work"


def vfs(free_gib: float, favail: int = 10**6, files: int = 10**6) -> Vfs:
    """A statvfs with ``free_gib`` GiB available (4 KiB blocks) and the given inode counts."""
    return Vfs(int(free_gib * 2**30) // 4096, 4096, favail, files)


def test_a_plain_tree_is_counted_by_apparent_size_and_entries_and_every_directory_is_opened_nofollow_relative_to_its_parent():
    layer = FakeOs(ROOT, dir_(a=dir_(b=file_(size=10), c=file_(size=5)), d=file_(size=100)))
    result = walk_work(layer, ROOT, quota_bytes=10**6, quota_files=100)
    assert (result.bytes, result.files, result.over) == (115, 4, False)       # a, b, c, d: directories count as entries
    assert layer.open_fds() == 0, "every descriptor is closed"
    assert layer.opens[0] == (ROOT, layer.O_RDONLY | layer.O_DIRECTORY | layer.O_NOFOLLOW, None)
    for name, flags, dir_fd in layer.opens[1:]:
        assert dir_fd is not None and "/" not in name, "each directory is opened relative to its parent's descriptor"
        assert flags & layer.O_NOFOLLOW and flags & layer.O_DIRECTORY


def test_the_walk_stops_at_the_byte_quota():
    layer = FakeOs(ROOT, dir_(a=file_(size=600), b=file_(size=600), c=file_(size=600)))
    result = walk_work(layer, ROOT, quota_bytes=1000, quota_files=100)
    assert result.over and layer.entries_yielded <= 2


def test_zero_byte_files_over_the_entry_quota_are_over_and_the_walk_visits_at_most_quota_plus_one_entries():
    layer = FakeOs(ROOT, dir_(**{f"f{i}": file_() for i in range(1000)}))
    result = walk_work(layer, ROOT, quota_bytes=10**9, quota_files=100)
    assert result.over and result.bytes == 0
    assert layer.entries_yielded == 101, "DSA_SANDBOX_WORK_QUOTA_FILES + 1 entries, no more"
    assert layer.open_fds() == 0


def test_a_directory_whose_listing_raises_permission_error_counts_the_project_as_over_quota():
    secret = dir_(**{f"f{i}": file_() for i in range(5)})
    secret.list_error = PermissionError(errno.EACCES, "denied")
    layer = FakeOs(ROOT, dir_(locked=secret))
    assert walk_work(layer, ROOT, quota_bytes=10**9, quota_files=100).over is True      # fails closed (Revision 6)
    assert layer.open_fds() == 0


@pytest.mark.parametrize("error", [PermissionError(errno.EACCES, "x"), OSError(errno.ELOOP, "x"), OSError(errno.EMFILE, "x")])
def test_an_open_error_other_than_enoent_counts_as_over_and_enoent_is_skipped(error):
    bad = dir_()
    bad.open_error = error
    assert walk_work(FakeOs(ROOT, dir_(d=bad)), ROOT, 10**9, 100).over is True
    gone = dir_()
    gone.open_error = FileNotFoundError(errno.ENOENT, "gone")
    result = walk_work(FakeOs(ROOT, dir_(d=gone, f=file_(size=7))), ROOT, 10**9, 100)
    assert result.over is False and result.bytes == 7


def test_an_entry_whose_stat_raises_file_not_found_is_skipped_and_not_counted():
    vanished = file_(size=50)
    vanished.stat_error = FileNotFoundError(errno.ENOENT, "gone")
    result = walk_work(FakeOs(ROOT, dir_(v=vanished, f=file_(size=7))), ROOT, 10**9, 100)
    assert (result.over, result.bytes, result.files) == (False, 7, 1)


def test_a_chain_of_5000_one_character_directories_is_over_quota_past_the_depth_bound_without_recursing_past_it():
    chain = dir_()
    for _ in range(5000):
        chain = dir_(d=chain)
    layer = FakeOs(ROOT, chain)
    result = walk_work(layer, ROOT, quota_bytes=10**9, quota_files=10**6)
    assert result.over is True
    assert len(layer.opens) <= WALK_MAX_DEPTH + 2, "the walk holds one descriptor per level, so it stops at WALK_MAX_DEPTH"
    assert layer.open_fds() == 0


def test_a_symlink_to_data_in_counts_as_one_entry_is_never_opened_and_is_not_over_quota():
    layer = FakeOs(ROOT, dir_(inputs=Node("link", size=8)))
    result = walk_work(layer, ROOT, quota_bytes=10**6, quota_files=100)
    assert (result.over, result.files, result.bytes) == (False, 1, 8)
    assert [o[0] for o in layer.opens] == [ROOT], "a link is never opened or followed"


def test_a_root_that_cannot_be_opened_is_over_quota():
    assert walk_work(FakeOs("/elsewhere", dir_()), ROOT, 10**9, 100).over is True


# --- the watcher's actions (through the sandboxd harness) ---------------------------------------------------------------------
# The harness lives in test_app; imported here so both files share one set of fakes.
from tests.sandboxd.test_app import Harness, execute_request  # noqa: E402


async def _kernel(h: Harness, project: str = "p1", **kw):
    h.tree(project)                                       # the project's /work exists in the fake tree (an unreadable one is over quota)
    state = await h.create(project=project, **kw)
    assert state.state == "ready", state
    return state


async def test_over_quota_interrupts_the_running_cell_with_disk_quota_exceeded(tmp_path):
    h = await Harness(tmp_path, work_quota_files=10).start()
    h.tree("p1").children.update({f"f{i}": file_() for i in range(50)})
    state = await _kernel(h)
    gate = asyncio.Event()
    h.agent.hold(gate)                                   # the cell runs until the agent's /interrupt arrives
    run = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    await h.sd.disk_pass()
    response = await run
    assert response.status == "interrupted" and response.error["ename"] == "DiskQuotaExceeded"
    assert [c for c in h.agent.calls if c[1] == "/interrupt"], "the agent was asked to interrupt the session"
    assert state.kernel_id in h.sd.kernels, "an execute in flight is interrupted, not stopped (Revision 10)"
    health = await h.sd.health()
    assert health.work_used_files["p1"] >= 11 and health.work_quota_files == 10


async def test_a_zero_byte_write_between_executes_stops_the_kernel_and_the_kill_is_a_kill_never_a_stop(tmp_path):
    h = await Harness(tmp_path, work_quota_files=10).start()
    state = await _kernel(h)
    await h.sd.disk_pass()
    assert state.kernel_id in h.sd.kernels                # under quota: untouched
    h.tree("p1").children.update({f"f{i}": file_() for i in range(50)})
    await h.sd.disk_pass()
    assert state.kernel_id not in h.sd.kernels
    assert h.engine.calls_matching(r"POST /v1\.\d+/containers/.*/kill") or h.engine.calls_matching(r"DELETE .*force=")
    assert not h.engine.calls_matching(r"/stop")


async def test_the_next_execute_after_a_quota_stop_is_404_and_the_next_create_runs(tmp_path):
    h = await Harness(tmp_path, work_quota_files=10).start()
    state = await _kernel(h)
    h.tree("p1").children.update({f"f{i}": file_() for i in range(50)})
    await h.sd.disk_pass()
    with pytest.raises(h.ApiError) as error:
        await h.execute(state.kernel_id, execute_request("c9"))
    assert error.value.status == 404
    h.tree("p1").children.clear()                        # the test deletes the files itself (the create is admitted: Revision 10)
    assert (await h.create()).state == "ready"


async def test_below_the_free_space_floor_creates_and_executes_answer_409_disk_low_and_a_kernel_without_an_execute_is_killed(tmp_path):
    h = await Harness(tmp_path).start()
    state = await _kernel(h)
    h.os.vfs = vfs(1)         # 1 GiB free, the floor is 10 GiB
    await h.sd.disk_pass()
    assert state.kernel_id not in h.sd.kernels            # no execute in flight: killed on this pass
    with pytest.raises(h.ApiError) as error:
        await h.create(project="p2")
    assert (error.value.status, error.value.code) == (409, "disk_low")
    health = await h.sd.health()
    assert health.disk_low is True and health.vm_disk_free_bytes == 2**30
    h.os.vfs = vfs(50)
    await h.sd.disk_pass()
    assert (await h.create(project="p2")).state == "ready", "the floor clears"


async def test_a_low_inode_count_interrupts_the_running_cell_with_disk_low_and_the_next_create_answers_409(tmp_path):
    h = await Harness(tmp_path).start()
    state = await _kernel(h)
    gate = asyncio.Event()
    h.agent.hold(gate)
    run = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    h.os.vfs = vfs(50, 4 * 10**4, 10**6)    # 4 % of the inodes available, the floor is 5 %
    await h.sd.disk_pass()
    response = await run
    assert response.status == "interrupted" and response.error["ename"] == "DiskLow"
    with pytest.raises(h.ApiError) as error:
        await h.create(project="p2")
    assert (error.value.status, error.value.code) == (409, "disk_low")
    assert (await h.sd.health()).inodes_free_pct == pytest.approx(4.0)


async def test_a_cell_still_running_one_pass_after_its_interrupt_is_killed_and_answers_lost(tmp_path):
    h = await Harness(tmp_path).start()
    state = await _kernel(h)
    h.agent.hold(asyncio.Event(), ignore_interrupt=True)  # a cell that ignores the interrupt
    run = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    h.os.vfs = vfs(1)
    await h.sd.disk_pass()
    assert state.kernel_id in h.sd.kernels, "the first pass only interrupts"
    await h.sd.disk_pass()
    response = await run
    assert response.status == "lost" and state.kernel_id not in h.sd.kernels


async def test_a_cell_queued_before_the_floor_dropped_is_refused_409_disk_low_and_never_sent(tmp_path):
    h = await Harness(tmp_path).start()
    state = await _kernel(h)
    h.agent.hold(asyncio.Event())
    first = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    second = asyncio.create_task(h.execute(state.kernel_id, execute_request("c2")))
    await asyncio.sleep(0)
    h.os.vfs = vfs(1)
    await h.sd.disk_pass()
    assert (await first).error["ename"] == "DiskLow"
    with pytest.raises(h.ApiError) as error:
        await second
    assert (error.value.status, error.value.code) == (409, "disk_low")
    assert "c2" not in [p["cell_id"] for p in h.agent.executes()]


async def test_the_walk_never_blocks_the_event_loop(tmp_path):
    h = await Harness(tmp_path).start()
    await _kernel(h)
    h.os.scandir_sleep = 5.0                              # a fake scandir that sleeps 5 s per call
    walking = asyncio.create_task(h.sd.disk_pass())
    await asyncio.sleep(0.3)
    started = time.monotonic()
    health = await h.sd.health()
    assert time.monotonic() - started < 1.0 and health.docker is True
    await walking


async def test_the_watcher_fails_closed_when_statvfs_cannot_be_read(tmp_path):
    h = await Harness(tmp_path).start()
    await _kernel(h)
    h.os.vfs = OSError(errno.EIO, "io")
    await h.sd.disk_pass()
    health = await h.sd.health()
    assert health.disk_low is True and health.vm_disk_free_bytes is None


@pytest.mark.posix
def test_the_real_walk_on_a_real_tree(tmp_path):
    if sys.platform == "win32":
        pytest.fail("the posix tests run on Linux only (M4a §10): S2 runs them in a throwaway container")
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f").write_bytes(b"x" * 10)
    (tmp_path / "ln").symlink_to(tmp_path / "a")
    result = walk_work(disk.RealOs(), str(tmp_path), quota_bytes=10**6, quota_files=100)
    assert result.over is False and result.files == 3


@pytest.mark.posix
def test_the_real_walk_time_at_the_default_file_quota_is_recorded(tmp_path, capsys):
    """M4a §3.4 / §15: M4-1 records the walk's cost at DSA_SANDBOX_WORK_QUOTA_FILES (default 1,000,000); the lead notes S2's figure."""
    if os.environ.get("DSA_S2_WALK_TIME") != "1":
        pytest.skip("opt-in: set DSA_S2_WALK_TIME=1 (S2 runs it once, with a roomy /work tmpfs)")
    if sys.platform == "win32":
        pytest.fail("the posix tests run on Linux only (M4a §10): S2 runs them in a throwaway container")
    quota = 1_000_000
    for d in range(1000):
        sub = tmp_path / f"d{d}"
        sub.mkdir()
        for i in range(1000):
            (sub / f"f{i}").touch()
    t0 = time.perf_counter()
    result = walk_work(disk.RealOs(), str(tmp_path), quota_bytes=10**12, quota_files=quota)
    seconds = time.perf_counter() - t0
    with capsys.disabled():
        print(f"\nWALK_TIME files_over_quota={result.files} seconds={seconds:.2f}")
    assert result.over is True and result.visited <= quota + 1



async def test_an_over_quota_kernel_with_no_execute_in_flight_is_stopped_even_after_an_interrupt(tmp_path):
    # Revision 10: stopped on any pass that finds the project over its quota with no execute in flight (no write detection).
    h = await Harness(tmp_path, work_quota_files=10).start()
    state = await _kernel(h)
    gate = asyncio.Event()
    h.agent.hold(gate)
    run = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    h.tree("p1").children.update({f"f{i}": file_() for i in range(50)})
    await h.sd.disk_pass()
    assert (await run).status == "interrupted"
    h.agent.hook = None
    h.tree("p1").children.update({f"g{i}": file_() for i in range(10_000)})   # zero-byte entries between executes
    await h.sd.disk_pass()
    assert state.kernel_id not in h.sd.kernels


async def test_a_hanging_interrupt_does_not_block_the_disk_pass_and_the_idle_kernel_is_killed(tmp_path, monkeypatch):
    h = await Harness(tmp_path).start()
    monkeypatch.setattr(app_module, "AGENT_CALL_S", 0.1)
    h.tree("p1")
    h.tree("p2")
    a, b = await h.create(project="p1"), await h.create(project="p2")
    running, never = asyncio.Event(), asyncio.Event()
    orig = h.agent._handle

    async def handle(request):
        if request.url.path == "/interrupt":
            await never.wait()
        if request.url.path == "/execute" and request.url.host == a.kernel_id:
            running.set()
            await never.wait()
        return await orig(request)

    h.agent.transport.handler = handle
    run = asyncio.create_task(h.execute(a.kernel_id, execute_request("c1", timeout_s=3600)))
    await asyncio.wait_for(running.wait(), 5)
    h.os.vfs = vfs(1)
    await asyncio.wait_for(h.sd.disk_pass(), 5)
    assert b.kernel_id not in h.sd.kernels, "the idle kernel is killed on the same pass"
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)
    await h.sd.aclose()


async def test_a_create_for_a_project_over_its_quota_is_admitted_and_its_next_cell_is_interrupted_if_still_over(tmp_path):
    h = await Harness(tmp_path, work_quota_files=10).start()
    h.tree("p1")
    await h.create()
    h.tree("p1").children.update({f"f{i}": file_() for i in range(50)})
    await h.sd.disk_pass()                                # over quota: the kernel is stopped
    state = await h.create()                              # Revision 10: admitted as any other; 409 disk_low is the floors' only
    assert state.state == "ready"
    gate = asyncio.Event()
    h.agent.hold(gate)
    run = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    await h.sd.disk_pass()                                # still over: its cell is interrupted again
    response = await run
    assert response.status == "interrupted" and response.error["ename"] == "DiskQuotaExceeded"


async def test_a_cell_that_deletes_the_files_runs_in_the_admitted_kernel_and_the_project_clears(tmp_path):
    h = await Harness(tmp_path, work_quota_files=10).start()
    h.tree("p1").children.update({f"f{i}": file_() for i in range(50)})
    state = await h.create()
    assert state.state == "ready"
    h.tree("p1").children.clear()                         # the deleting cell
    await h.execute(state.kernel_id, execute_request("c1"))
    await h.sd.disk_pass()
    assert state.kernel_id in h.sd.kernels


async def test_a_quota_pass_walks_at_most_quota_plus_one_entries_per_walk(tmp_path):
    h = await Harness(tmp_path, work_quota_files=10).start()
    state = await _kernel(h)
    h.tree("p1").children.update({f"f{i}": file_() for i in range(95)})
    gate = asyncio.Event()
    h.agent.hold(gate)
    run = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    before = h.os.entries_yielded
    await h.sd.disk_pass()
    assert h.os.entries_yielded - before <= 11, "one project, one walk, QUOTA_FILES + 1 entries"
    await run


async def test_bytes_down_and_entries_up_between_executes_still_stops_the_kernel(tmp_path):
    h = await Harness(tmp_path, work_quota_files=10, work_quota_bytes=100).start()
    state = await _kernel(h)
    h.tree("p1").children["big"] = file_(size=500)
    gate = asyncio.Event()
    h.agent.hold(gate)
    run = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    await h.sd.disk_pass()
    assert (await run).status == "interrupted"
    h.agent.hook = None
    del h.tree("p1").children["big"]                      # bytes fall to zero while entries grow: each component is compared alone
    h.tree("p1").children.update({f"f{i}": file_() for i in range(12)})
    await h.sd.disk_pass()
    assert state.kernel_id not in h.sd.kernels


async def test_a_disk_pass_during_the_start_of_an_over_quota_projects_kernel_does_not_fail_its_create(tmp_path):
    h = await Harness(tmp_path, work_quota_files=10).start()
    h.tree("p1").children.update({f"f{i}": file_() for i in range(50)})
    release = asyncio.Event()
    orig = h.agent._handle

    async def handle(request):
        if request.url.path == "/status":
            await release.wait()
        return await orig(request)

    h.agent.transport.handler = handle
    create = asyncio.create_task(h.create())
    for _ in range(200):
        if h.sd.kernels:
            break
        await asyncio.sleep(0.01)
    assert next(iter(h.sd.kernels.values())).state == "starting"
    await h.sd.disk_pass()
    release.set()
    assert (await create).state == "ready"
    await h.sd.aclose()


async def test_a_queue_admitted_kernel_that_ran_a_cell_is_unpinned_so_the_floor_ends_it(tmp_path):
    h = Harness(tmp_path)
    await h.start(host=False)
    h.tree("p1")
    status, st = await h.create_raw()
    assert status == 202, st
    await h.pass_host()
    await h.sd._await_ready(h.sd.kernels[st.kernel_id])
    assert (await h.execute(st.kernel_id, execute_request("c1"))).status == "ok"
    h.os.vfs = vfs(1)
    await h.sd.disk_pass()
    assert st.kernel_id not in h.sd.kernels, "below the floor an idle kernel ends"


async def test_a_queue_admitted_kernel_that_ran_a_cell_is_unpinned_so_the_quota_ends_it(tmp_path):
    h = Harness(tmp_path, work_quota_files=10)
    await h.start(host=False)
    h.tree("p1")
    status, st = await h.create_raw()
    assert status == 202, st
    await h.pass_host()
    await h.sd._await_ready(h.sd.kernels[st.kernel_id])
    await h.execute(st.kernel_id, execute_request("c1"))
    h.tree("p1").children.update({"f" + str(i): file_() for i in range(50)})
    await h.sd.disk_pass()
    assert st.kernel_id not in h.sd.kernels, "over quota and idle: ended"


async def test_a_queued_create_is_refused_disk_low_at_drain_and_never_started(tmp_path):
    h = Harness(tmp_path)
    await h.start(host=False)
    h.tree("p1")
    status, st = await h.create_raw()
    assert status == 202 and st.queue_reason == "host_unknown"
    h.os.vfs = vfs(1)
    await h.sd.disk_pass()
    await h.pass_host()
    assert st.kernel_id not in h.sd.kernels, "started below the floor"
    with pytest.raises(h.ApiError) as e:
        await h.sd.get_kernel(st.kernel_id)
    assert e.value.status == 409 and e.value.code == "disk_low"
