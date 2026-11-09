"""M4-1 acceptance: staging inputs and collecting outputs (docs/contracts/M4a.md §3.7; Revisions 6 and 7).

Collection is descriptor-only, so the default tests drive it through ``FakeOs`` (test_disk), which has no real symlinks:
a symlink is a node whose ``open`` with ``O_NOFOLLOW`` raises ``ELOOP``, as Linux does. The real-syscall form is ``posix``.
"""
# ruff: noqa: E501
from __future__ import annotations

import asyncio
import errno
import hashlib
import sys
from pathlib import Path

import pytest

from ds_agents.artifacts.cas import LocalCas
from ds_agents.sandboxd import contract as c
from ds_agents.sandboxd import staging
from ds_agents.sandboxd.staging import StageError, collect_all, stage_inputs
from tests.sandboxd.test_disk import FakeOs, Node, dir_, file_

WORK = "/srv/dsa/projects/p1/work"
OUT = ("out", "b00", "run", "s1", "1", "cell1")        # the session's out_dir below /work


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class CountingCas:
    """A fake CAS that counts concurrent ``put_bytes`` calls."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.in_flight = self.max_in_flight = 0
        self.puts = 0
        self.fail: Exception | None = None

    async def put_bytes(self, data: bytes) -> str:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0.01)
            if self.fail:
                raise self.fail
            self.puts += 1
            self.blobs[sha(data)] = data
            return sha(data)
        finally:
            self.in_flight -= 1


def tree(**leaf: Node) -> tuple[FakeOs, Node]:
    out = dir_(**leaf)
    node = out
    for part in reversed(OUT):
        node = dir_(**{part: node})
    return FakeOs(WORK, node), out


async def collect(layer, items, cas=None, lock=None, limit=10**9):
    return await collect_all(layer, WORK, OUT, [c.CollectItem(path=p, max_bytes=m) for p, m in items], cas or CountingCas(),
                             lock or asyncio.Lock(), limit)


async def test_a_regular_file_is_stored_through_the_cas_and_its_sha256_returned():
    layer, _ = tree(**{"profile.json": file_(b"{}")})
    cas = CountingCas()
    [item] = await collect(layer, [("profile.json", 100)], cas)
    assert (item.sha256, item.size_bytes, item.error) == (sha(b"{}"), 2, None) and cas.blobs[sha(b"{}")] == b"{}"
    assert layer.open_fds() == 0
    first = layer.opens[0]
    assert first[0] == WORK and first[1] & layer.O_NOFOLLOW and first[1] & layer.O_DIRECTORY and first[2] is None
    assert all(o[2] is not None for o in layer.opens[1:]), "every later open is relative to a parent descriptor"
    assert layer.opens[-1][1] & layer.O_NONBLOCK and layer.opens[-1][1] & layer.O_NOFOLLOW, "the leaf: O_NOFOLLOW | O_NONBLOCK"


@pytest.mark.parametrize("path", ["../x", "a/../x", "/etc/passwd", "a//b", "./x", "a/./b", "x\0y"])
async def test_a_dotdot_absolute_or_unnormalised_path_is_outside_work_and_opens_nothing(path):
    layer, _ = tree(x=file_(b"1"))
    [item] = await collect(layer, [(path, 100)])
    assert item.error == "outside_work" and layer.opens == []


async def test_a_symlinked_directory_in_the_path_a_symlinked_out_dir_component_and_a_symlinked_leaf_are_outside_work():
    layer, out = tree(sub=Node("link"), leaf=Node("link"))
    assert [i.error for i in await collect(layer, [("sub/x", 10), ("leaf", 10)])] == ["outside_work", "outside_work"]
    planted = dir_()
    planted.children = {}
    bad = FakeOs(WORK, dir_(out=Node("link")))                       # a symlink as a component of the out_dir chain
    assert [i.error for i in await collect(bad, [("x", 10)])] == ["outside_work"]
    assert layer.open_fds() == 0 and bad.open_fds() == 0 and planted is not out


async def test_a_device_a_directory_and_a_leaf_on_another_filesystem():
    dev = Node("dev")
    other = file_(b"zz")
    other.dev = 2
    layer, _ = tree(tty=dev, d=dir_(), other=other)
    got = await collect(layer, [("tty", 10), ("d", 10), ("other", 10)])
    assert [i.error for i in got] == ["not_regular", "not_regular", "outside_work"]


async def test_oversize_is_too_large_by_the_smaller_of_max_bytes_and_the_process_limit():
    layer, _ = tree(big=file_(b"x" * 50))
    assert (await collect(layer, [("big", 49)]))[0].error == "too_large"
    assert (await collect(layer, [("big", 1000)], limit=10))[0].error == "too_large"
    assert (await collect(layer, [("big", 1000)], limit=50))[0].error is None


async def test_the_fixed_errno_mapping_of_revision_7():
    denied = file_(b"1")
    denied.open_error = PermissionError(errno.EACCES, "denied")
    notdir = Node("file", data=b"1")
    layer, _ = tree(denied=denied, plain=notdir)
    got = await collect(layer, [("denied", 10), ("plain/inner", 10), ("missing", 10)])
    assert [i.error for i in got] == ["unreadable", "not_found", "not_found"]       # EACCES, ENOTDIR on a component, ENOENT
    locked_dir = dir_()
    locked_dir.open_error = PermissionError(errno.EACCES, "dir")
    layer2, _ = tree(d=locked_dir)
    assert (await collect(layer2, [("d/x", 10)]))[0].error == "unreadable"


async def test_a_cas_failure_is_unreadable_and_the_other_items_still_answer():
    layer, _ = tree(a=file_(b"1"), b=file_(b"2"))
    cas = CountingCas()
    cas.fail = OSError(errno.ENOSPC, "no space")
    got = await collect(layer, [("a", 10), ("b", 10)], cas)
    assert [i.error for i in got] == ["unreadable", "unreadable"] and len(got) == 2


async def test_a_leaf_swapped_for_a_symlink_between_a_pre_check_and_the_open_answers_outside_work(monkeypatch):
    layer, out = tree(profile=file_(b"safe"))
    real_open = layer.open

    def swapping_open(path, flags, *, dir_fd=None):
        if path == "profile":                                                    # the swap happens right before the leaf open
            out.children["profile"] = Node("link")
        return real_open(path, flags, dir_fd=dir_fd)

    monkeypatch.setattr(layer, "open", swapping_open)
    assert (await collect(layer, [("profile", 100)]))[0].error == "outside_work"


async def test_two_collectors_with_200_mib_items_never_have_two_put_bytes_in_flight():
    layer1, _ = tree(a=file_(size=0, data=b"1" * 8))
    layer2, _ = tree(a=file_(size=0, data=b"2" * 8))
    cas, lock = CountingCas(), asyncio.Lock()
    await asyncio.gather(collect(layer1, [("a", 10)] * 4, cas, lock), collect(layer2, [("a", 10)] * 4, cas, lock))
    assert cas.puts == 8 and cas.max_in_flight == 1


# --- staging -----------------------------------------------------------------------------------------------------------------


def make_cas(tmp_path: Path, data: bytes) -> tuple[Path, str]:
    root = tmp_path / "cas"
    digest = sha(data)
    blob = root / "sha256" / digest[:2] / digest[2:4] / digest
    blob.parent.mkdir(parents=True)
    blob.write_bytes(data)
    return root, digest


async def test_stage_copies_the_blob_to_inputs_by_hash_and_is_idempotent(tmp_path):
    root, digest = make_cas(tmp_path, b"a,b\n1,2\n")
    projects = tmp_path / "projects"
    first = await stage_inputs(LocalCas(root), projects, "p1", [digest])
    assert first == [{"sha256": digest, "path": f"/data/in/{digest}", "size_bytes": 8}]
    assert (projects / "p1" / "inputs" / digest).read_bytes() == b"a,b\n1,2\n"
    again = await stage_inputs(LocalCas(root), projects, "p1", [digest])
    assert again == first and [p.name for p in (projects / "p1" / "inputs").iterdir()] == [digest], "no temporary file is left"


async def test_stage_repairs_a_corrupt_staged_copy_and_refuses_a_corrupt_blob_and_a_missing_one(tmp_path):
    root, digest = make_cas(tmp_path, b"hello")
    projects = tmp_path / "projects"
    staged = projects / "p1" / "inputs" / digest
    staged.parent.mkdir(parents=True)
    staged.write_bytes(b"tampered")                      # a kernel of the same uid could not write it (read-only mount), but check
    await stage_inputs(LocalCas(root), projects, "p1", [digest])
    assert staged.read_bytes() == b"hello"
    blob = root / "sha256" / digest[:2] / digest[2:4] / digest
    blob.chmod(0o666)
    blob.write_bytes(b"bitrot")
    staged.unlink()
    with pytest.raises(StageError) as corrupt:
        await stage_inputs(LocalCas(root), projects, "p1", [digest])
    assert corrupt.value.code == "not_found" and not staged.exists(), "a blob failing its hash is never staged"
    with pytest.raises(StageError) as missing:
        await stage_inputs(LocalCas(root), projects, "p1", ["f" * 64])
    assert missing.value.code == "not_found"


def test_the_module_registers_no_collect_route_by_name():
    assert not hasattr(staging, "collect_route")


@pytest.mark.posix
async def test_the_real_collect_refuses_a_symlinked_leaf(tmp_path):
    if sys.platform == "win32":
        pytest.fail("the posix tests run on Linux only (M4a §10): S2 runs them in a throwaway container")
    out = tmp_path / "work" / "/".join(OUT)
    out.mkdir(parents=True)
    (out / "ok").write_bytes(b"1")
    (out / "ln").symlink_to("/etc/passwd")
    from ds_agents.sandboxd.disk import RealOs
    got = await collect_all(RealOs(), str(tmp_path / "work"), OUT, [c.CollectItem(path="ok", max_bytes=9), c.CollectItem(path="ln", max_bytes=9)],
                            LocalCas(tmp_path / "cas"), asyncio.Lock(), 10**6)
    assert [i.error for i in got] == [None, "outside_work"]
