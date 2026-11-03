"""LocalCas (docs/contracts/M1.md §6.2, M1-D30): write-once and atomic, verified on read, strict about the files it copies.

Hermetic: files under tmp_path only. A test that needs a link skips where the platform cannot make one (a file symlink on
Windows without the privilege); the same rules run on Linux in CI and in the image.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import os
import sys
import threading
from pathlib import Path

import pytest

from ds_agents.artifacts import cas as cas_module
from ds_agents.artifacts.cas import BlobCorrupt, BlobNotFound, BlobStore, LocalCas, SyncedFolderError, UnsafeSource
from tests.artifacts.support import make_link, sha, swap_for_link_during_lstat


def stored_files(cas: LocalCas) -> list[Path]:
    """Every file under the CAS root: blobs and any temporary file."""
    return sorted(p for p in cas.root.rglob("*") if p.is_file())


# --- layout, write-once, idempotence ------------------------------------------------------------------------------------------


async def test_put_bytes_stores_the_blob_under_its_hash(cas):
    data = b"hello content-addressed world"
    digest = await cas.put_bytes(data)
    assert digest == sha(data)
    path = cas.path(digest)
    assert path == cas.root / "sha256" / digest[0:2] / digest[2:4] / digest
    assert path.read_bytes() == data
    assert not path.stat().st_mode & 0o222                      # read-only
    assert stored_files(cas) == [path]                          # and no temporary file left behind
    assert await cas.has(digest) is True
    assert await cas.get_bytes(digest) == data


async def test_the_empty_blob_is_a_blob(cas):
    digest = await cas.put_bytes(b"")
    assert digest == sha(b"")
    assert await cas.get_bytes(digest) == b""


async def test_storing_the_same_bytes_again_does_not_touch_the_blob(cas):
    data = b"x" * 1000
    digest = await cas.put_bytes(data)
    first = cas.path(digest).stat()
    assert await cas.put_bytes(data) == digest
    second = cas.path(digest).stat()
    assert (second.st_ino, second.st_mtime_ns) == (first.st_ino, first.st_mtime_ns)
    assert len(stored_files(cas)) == 1


async def test_put_file_copies_and_never_moves(cas, tmp_path, monkeypatch):
    monkeypatch.setattr(cas_module, "_CHUNK", 7)                # several reads per file
    src = tmp_path / "out.bin"
    data = bytes(range(256)) * 3
    src.write_bytes(data)
    digest, size = await cas.put_file(src)
    assert (digest, size) == (sha(data), len(data))
    assert src.read_bytes() == data                             # the source stays
    assert await cas.get_bytes(digest) == data
    assert cas.path(digest).stat().st_ino != src.stat().st_ino  # a copy, not the source's inode
    assert stored_files(cas) == [cas.path(digest)]


async def test_put_file_of_a_stored_blob_copies_nothing(cas, tmp_path):
    data = b"already here"
    digest = await cas.put_bytes(data)
    inode = cas.path(digest).stat().st_ino
    src = tmp_path / "again.bin"
    src.write_bytes(data)
    assert await cas.put_file(src) == (digest, len(data))
    assert cas.path(digest).stat().st_ino == inode
    assert len(stored_files(cas)) == 1


async def test_the_same_bytes_from_a_file_and_from_memory_are_one_blob(cas, tmp_path):
    data = b"one blob"
    src = tmp_path / "same.bin"
    src.write_bytes(data)
    from_file, _ = await cas.put_file(src)
    from_memory = await cas.put_bytes(data)
    assert from_file == from_memory
    assert len(stored_files(cas)) == 1


# --- reading ------------------------------------------------------------------------------------------------------------------


async def test_a_missing_blob_is_not_found(cas):
    missing = sha(b"never stored")
    assert await cas.has(missing) is False
    with pytest.raises(BlobNotFound) as error:
        await cas.get_bytes(missing)
    assert error.value.sha256 == missing


async def test_a_blob_that_no_longer_hashes_to_its_name_is_corrupt(cas):
    digest = await cas.put_bytes(b"original")
    path = cas.path(digest)
    path.chmod(0o644)
    path.write_bytes(b"tampered")
    with pytest.raises(BlobCorrupt) as error:
        await cas.get_bytes(digest)
    assert error.value.sha256 == digest


@pytest.mark.parametrize("bad", [
    "", "abc", "0" * 63, "0" * 65, "A" * 64, "../" + "0" * 61, "0" * 63 + "/", "0" * 64 + "\n", "z" * 64])
async def test_a_malformed_sha256_never_becomes_a_path(cas, bad):
    with pytest.raises(ValueError):
        cas.path(bad)
    with pytest.raises(ValueError):
        await cas.has(bad)
    with pytest.raises(ValueError):
        await cas.get_bytes(bad)


# --- atomic: temporary file, fsync, link --------------------------------------------------------------------------------------


@pytest.mark.parametrize("failing", ["fsync", "link"])
async def test_a_failure_before_the_link_leaves_no_blob_and_no_temporary_file(cas, monkeypatch, failing):
    def boom(*args, **kwargs):
        raise OSError(f"injected {failing} failure")

    data = b"never finished"
    with monkeypatch.context() as patched:
        patched.setattr(os, failing, boom)
        with pytest.raises(OSError, match=f"injected {failing} failure"):
            await cas.put_bytes(data)
    assert not await cas.has(sha(data))
    assert stored_files(cas) == []
    assert await cas.put_bytes(data) == sha(data)               # and a retry works
    assert await cas.get_bytes(sha(data)) == data


async def test_a_crash_leaves_at_most_a_temporary_file_never_a_partial_blob(cas, monkeypatch):
    """The process dies between the write and the link: nothing runs after os.link, not even the cleanup."""
    data = b"x" * 5000
    digest = sha(data)

    def die(*args, **kwargs):
        raise OSError("killed")

    with monkeypatch.context() as crash:
        crash.setattr(os, "link", die)
        crash.setattr(Path, "unlink", lambda self, missing_ok=False: None)
        with pytest.raises(OSError, match="killed"):
            await cas.put_bytes(data)
    leftovers = stored_files(cas)
    assert len(leftovers) == 1 and leftovers[0].name.startswith(f"{digest}.tmp-")
    assert leftovers[0].parent == cas.path(digest).parent        # in the blob's own directory
    assert not await cas.has(digest)
    with pytest.raises(BlobNotFound):
        await cas.get_bytes(digest)
    assert await cas.put_bytes(data) == digest                  # the next writer is not confused by it
    assert await cas.get_bytes(digest) == data


POSIX_CHMOD = pytest.mark.skipif(os.name != "posix", reason="on NTFS only the writer that linked may chmod")


@POSIX_CHMOD
async def test_a_blob_left_writable_by_a_crash_between_link_and_chmod_is_made_read_only_by_the_next_put(cas, monkeypatch):
    data = b"write-once bytes"
    digest = sha(data)

    def killed(*args, **kwargs):
        raise OSError("killed between os.link and os.chmod")

    with monkeypatch.context() as crash:
        crash.setattr(os, "chmod", killed)
        with pytest.raises(OSError, match="killed"):
            await cas.put_bytes(data)
    assert cas.path(digest).stat().st_mode & 0o222              # the blob is stored, and writable: the retry will not rewrite it
    assert await cas.put_bytes(data) == digest                  # but the retry finds it and finishes the job
    assert not cas.path(digest).stat().st_mode & 0o222
    assert stored_files(cas) == [cas.path(digest)]


@POSIX_CHMOD
async def test_a_writer_that_loses_the_link_to_a_writer_that_died_makes_the_blob_read_only(cas, monkeypatch):
    data = b"x" * 300
    digest = sha(data)
    real_link = os.link

    def rival_got_there_first(src, dst):
        Path(dst).write_bytes(data)                             # the rival linked the same bytes and died before its chmod
        return real_link(src, dst)                              # FileExistsError for this writer

    monkeypatch.setattr(os, "link", rival_got_there_first)
    assert await cas.put_bytes(data) == digest
    assert not cas.path(digest).stat().st_mode & 0o222          # nobody else will come back for it
    assert stored_files(cas) == [cas.path(digest)]              # and this writer's temporary file is gone


async def test_the_same_bytes_from_two_threads_make_one_blob(cas, monkeypatch):
    barrier = threading.Barrier(2, timeout=30)
    real_link = os.link

    def meet_then_link(src, dst):
        barrier.wait()          # both writers hold a complete temporary file; both now race for the final name
        return real_link(src, dst)

    monkeypatch.setattr(os, "link", meet_then_link)
    data = os.urandom(70_000)
    digests = await asyncio.gather(cas.put_bytes(data), cas.put_bytes(data))
    assert digests == [sha(data), sha(data)]
    assert [p.name for p in stored_files(cas)] == [sha(data)]   # one blob; the loser removed its temporary file
    assert await cas.get_bytes(sha(data)) == data


async def test_many_writers_of_a_few_payloads_leave_one_blob_each(cas):
    payloads = [os.urandom(2000 + i) for i in range(4)]
    digests = await asyncio.gather(*(cas.put_bytes(payloads[i % 4]) for i in range(24)))
    assert digests == [sha(payloads[i % 4]) for i in range(24)]
    assert sorted(p.name for p in stored_files(cas)) == sorted(sha(p) for p in payloads)


# --- sources: regular files, never links --------------------------------------------------------------------------------------


async def test_put_file_refuses_a_symbolic_link(cas, tmp_path):
    target = tmp_path / "target.txt"
    target.write_bytes(b"secret")
    link = tmp_path / "link.txt"
    make_link(link, target)
    with pytest.raises(UnsafeSource) as error:
        await cas.put_file(link)
    assert error.value.path == link
    assert stored_files(cas) == []


async def test_put_file_refuses_a_path_under_a_link(cas, tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "out.bin").write_bytes(b"data")
    linked = tmp_path / "linked"
    make_link(linked, real)
    with pytest.raises(UnsafeSource):
        await cas.put_file(linked / "out.bin")
    assert stored_files(cas) == []
    digest, _ = await cas.put_file(real / "out.bin")            # the real path is fine
    assert digest == sha(b"data")


async def test_put_file_refuses_a_directory(cas, tmp_path):
    with pytest.raises(UnsafeSource):
        await cas.put_file(tmp_path)
    assert stored_files(cas) == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
async def test_put_file_refuses_a_fifo_without_blocking(cas, tmp_path):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    with pytest.raises(UnsafeSource):
        await asyncio.wait_for(cas.put_file(fifo), timeout=20)


@pytest.mark.skipif(not Path("/dev/null").exists(), reason="needs /dev/null")
async def test_put_file_refuses_a_device(cas):
    with pytest.raises(UnsafeSource):
        await cas.put_file(Path("/dev/null"))


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs /proc/self/environ")
async def test_a_link_to_the_orchestrators_environment_is_not_stored(cas, tmp_path):
    link = tmp_path / "environ"
    os.symlink("/proc/self/environ", link)
    with pytest.raises(UnsafeSource):
        await cas.put_file(link)
    assert stored_files(cas) == []


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="needs O_NOFOLLOW")
async def test_the_open_itself_refuses_a_link_swapped_in_after_the_checks(cas, tmp_path, monkeypatch):
    target = tmp_path / "target.txt"
    target.write_bytes(b"secret")
    link = tmp_path / "late.txt"
    os.symlink(target, link)
    real_lstat = os.lstat
    monkeypatch.setattr(os.path, "realpath", os.path.abspath)                    # the path looked clean when it was checked...
    monkeypatch.setattr(os, "lstat", lambda p, **kw: real_lstat(target) if os.fspath(p) == str(link) else real_lstat(p, **kw))
    with pytest.raises(UnsafeSource, match="link"):                              # ...so only O_NOFOLLOW stands in the way
        await cas.put_file(link)
    assert stored_files(cas) == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
async def test_the_open_does_not_block_on_a_fifo_swapped_in_after_the_checks(cas, tmp_path, monkeypatch):
    plain = tmp_path / "plain.bin"
    plain.write_bytes(b"x")
    fifo = tmp_path / "late.bin"
    os.mkfifo(fifo)
    real_lstat = os.lstat
    monkeypatch.setattr(os, "lstat", lambda p, **kw: real_lstat(plain) if os.fspath(p) == str(fifo) else real_lstat(p, **kw))
    with pytest.raises(UnsafeSource, match="regular"):                           # the final fstat catches what lstat missed
        await asyncio.wait_for(cas.put_file(fifo), timeout=20)
    assert stored_files(cas) == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs /proc/self/fd")
async def test_a_parent_directory_swapped_for_a_link_after_the_checks_is_refused(cas, tmp_path, monkeypatch):
    """O_NOFOLLOW covers only the last component: a step's sandbox that swaps a directory above the file for a link between the
    checks and the open would otherwise get the orchestrator to copy a file of its choosing (/proc/self/environ) into the CAS."""
    step = tmp_path / "work" / "s1"
    step.mkdir(parents=True)
    src = step / "environ"                                                       # an output named like /proc/self/environ
    src.write_bytes(b"what the step wrote")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "environ").write_bytes(b"PROVIDER_KEY=sk-not-a-real-key")
    swapped = swap_for_link_during_lstat(monkeypatch, src, step, elsewhere)
    with pytest.raises(UnsafeSource, match="link"):
        await cas.put_file(src)
    assert swapped and step.is_symlink()                                         # the race did happen
    assert stored_files(cas) == []                                               # and nothing from behind the link was stored
    assert not await cas.has(sha(b"PROVIDER_KEY=sk-not-a-real-key"))


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs /proc/self/fd")
async def test_an_unreadable_proc_refuses_the_source_instead_of_trusting_the_checks(cas, tmp_path, monkeypatch):
    src = tmp_path / "out.bin"
    src.write_bytes(b"data")

    def no_proc(path, *args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", path)

    monkeypatch.setattr(os, "readlink", no_proc)
    with pytest.raises(UnsafeSource, match="cannot tell"):                       # not a FileNotFoundError (a missing source)
        await cas.put_file(src)
    assert stored_files(cas) == []


async def test_a_missing_source_is_a_file_not_found_error(cas, tmp_path):
    with pytest.raises(FileNotFoundError):
        await cas.put_file(tmp_path / "nothing.bin")


async def test_a_source_that_changes_between_hashing_and_copying_is_refused(cas, tmp_path, monkeypatch):
    src = tmp_path / "growing.bin"
    src.write_bytes(b"A" * 64)
    real_digest = hashlib.file_digest

    def digest_then_change(fileobj, algorithm):
        result = real_digest(fileobj, algorithm)
        with open(src, "r+b") as other:                         # the writer is still at it
            other.write(b"B")
        return result

    monkeypatch.setattr(hashlib, "file_digest", digest_then_change)
    with pytest.raises(UnsafeSource, match="changed"):
        await cas.put_file(src)
    assert stored_files(cas) == []
    assert not await cas.has(sha(b"A" * 64))


# --- the root, and the protocol -----------------------------------------------------------------------------------------------


def test_a_root_inside_a_synced_folder_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("OneDrive", str(tmp_path / "sync"))
    root = tmp_path / "sync" / "cas"
    with pytest.raises(SyncedFolderError) as error:
        LocalCas(root)
    assert error.value.provider == "OneDrive" and error.value.path == root
    assert not root.exists()


def test_a_root_under_a_provider_named_folder_is_refused(tmp_path):
    with pytest.raises(SyncedFolderError) as error:
        LocalCas(tmp_path / "Dropbox" / "cas")
    assert error.value.provider == "Dropbox"


def test_local_cas_has_the_methods_of_the_blob_store_protocol():
    for name in ("put_bytes", "put_file", "get_bytes", "has"):
        implemented = getattr(LocalCas, name)
        assert inspect.iscoroutinefunction(implemented)
        assert list(inspect.signature(implemented).parameters) == list(inspect.signature(getattr(BlobStore, name)).parameters)
