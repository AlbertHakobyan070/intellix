"""What `LocalStore` refuses before it touches the database (docs/contracts/M1.md §6.4): lake locations that do not fit, lake
files and `put_file` sources that break the source rules of §6.2, and files that do not hash to their name.

Every call passes `None` for the connection. The refusal comes first, so these tests need no database to prove it (a call that
reached the database would fail on `None`), and the link cases also run on Linux with only the drivers installed.
"""
from __future__ import annotations

import sys

import pytest

from ds_agents.artifacts.cas import BlobCorrupt, BlobNotFound, UnsafeSource
from ds_agents.artifacts.store import LocalStore
from tests.artifacts.support import lake_args, make_link, run_id, sha, step_alias, swap_for_link_during_lstat, write_lake

RUN = run_id()


@pytest.mark.parametrize("make_location", [
    pytest.param(lambda d: f"other-project/silver/events/{d}.parquet", id="project-differs-from-the-alias"),
    pytest.param(lambda d: f"demo/platinum/events/{d}.parquet", id="unknown-layer"),
    pytest.param(lambda d: f"demo/silver/Events/{d}.parquet", id="table-not-a-name"),
    pytest.param(lambda d: f"demo/silver/ev.ents/{d}.parquet", id="table-with-a-dot"),
    pytest.param(lambda d: f"demo/silver/events/{d}.csv", id="not-parquet"),
    pytest.param(lambda d: f"demo/silver/events/{d[:-1]}.parquet", id="short-hash"),
    pytest.param(lambda d: f"demo/silver/events/{d.upper()}.parquet", id="upper-case-hash"),
    pytest.param(lambda d: f"/demo/silver/events/{d}.parquet", id="absolute"),
    pytest.param(lambda d: f"demo/silver/../silver/events/{d}.parquet", id="dot-dot"),
    pytest.param(lambda d: f"demo/silver/events/extra/{d}.parquet", id="extra-segment"),
    pytest.param(lambda d: f"demo\\silver\\events\\{d}.parquet", id="backslashes"),
    pytest.param(lambda d: f"demo/silver/events/{d}.parquet\n", id="trailing-newline"),
    pytest.param(lambda d: "", id="empty")])
async def test_a_malformed_lake_location_is_refused(store, lake_root, make_location):
    _, _, digest = write_lake(lake_root, "demo", b"parquet bytes")
    with pytest.raises(ValueError):
        await store.register_lake(None, **lake_args(RUN, make_location(digest)))


async def test_a_lake_file_of_another_project_cannot_be_registered_under_this_one(store, lake_root):
    _, location, _ = write_lake(lake_root, "other-project", b"theirs")
    with pytest.raises(ValueError, match="project"):
        await store.register_lake(None, **lake_args(RUN, location))


async def test_an_identity_cannot_be_the_alias_of_a_lake_artifact(store, lake_root):
    _, location, digest = write_lake(lake_root, "demo", b"parquet bytes")
    with pytest.raises(ValueError, match="identity"):
        await store.register_lake(None, **lake_args(RUN, location, alias=f"art://demo/sha256/{digest}"))


async def test_a_lake_file_that_does_not_hash_to_its_name_is_corrupt(store, lake_root):
    path, location, digest = write_lake(lake_root, "demo", b"honest bytes")
    path.chmod(0o644)
    path.write_bytes(b"other bytes")
    with pytest.raises(BlobCorrupt) as error:
        await store.register_lake(None, **lake_args(RUN, location))
    assert error.value.sha256 == digest


async def test_a_missing_lake_file_is_blob_not_found(store):
    digest = sha(b"not written")
    with pytest.raises(BlobNotFound):
        await store.register_lake(None, **lake_args(RUN, f"demo/silver/events/{digest}.parquet"))


async def test_a_store_without_a_lake_root_has_no_lake(cas, lake_root):
    _, location, _ = write_lake(lake_root, "demo", b"parquet bytes")
    with pytest.raises(RuntimeError, match="lake_root"):
        await LocalStore(cas).register_lake(None, **lake_args(RUN, location))


async def test_a_project_directory_that_is_a_link_cannot_register_the_files_it_points_to(store, lake_root):
    """`demo` is a link to another project's directory: its files must not be registrable under `demo`."""
    _, _, digest = write_lake(lake_root, "other-project", b"theirs")
    make_link(lake_root / "demo", lake_root / "other-project")
    with pytest.raises(UnsafeSource):
        await store.register_lake(None, **lake_args(RUN, f"demo/silver/events/{digest}.parquet"))


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs /proc/self/fd")
async def test_a_lake_directory_swapped_for_a_link_cannot_register_another_projects_file(store, lake_root, monkeypatch):
    """A lake file is named by its hash, so a kernel that knows another project's hash can aim a swapped link at that file."""
    theirs, _, digest = write_lake(lake_root, "other-project", b"theirs")
    mine = lake_root / "demo" / "silver" / "events"
    mine.mkdir(parents=True)                                                  # the table directory a step's sandbox can write to
    location = f"demo/silver/events/{digest}.parquet"
    swapped = swap_for_link_during_lstat(monkeypatch, lake_root / location, mine, theirs.parent)
    with pytest.raises(UnsafeSource):
        await store.register_lake(None, **lake_args(RUN, location))
    assert swapped and mine.is_symlink()                                      # the race did happen


async def test_a_lake_file_that_is_a_link_is_refused(store, lake_root):
    theirs, _, digest = write_lake(lake_root, "other-project", b"theirs")
    mine = lake_root / "demo" / "silver" / "events"
    mine.mkdir(parents=True)
    make_link(mine / f"{digest}.parquet", theirs)
    with pytest.raises(UnsafeSource):
        await store.register_lake(None, **lake_args(RUN, f"demo/silver/events/{digest}.parquet"))


async def test_a_directory_in_place_of_the_lake_file_is_refused(store, lake_root):
    digest = sha(b"anything")
    (lake_root / "demo" / "silver" / "events" / f"{digest}.parquet").mkdir(parents=True)
    with pytest.raises(UnsafeSource):
        await store.register_lake(None, **lake_args(RUN, f"demo/silver/events/{digest}.parquet"))


async def test_put_file_of_a_path_under_a_link_is_refused_and_stores_nothing(store, cas, tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "out.bin").write_bytes(b"data")
    linked = tmp_path / "linked"
    make_link(linked, real)
    with pytest.raises(UnsafeSource):
        await store.put_file(None, src=linked / "out.bin", alias=step_alias(RUN), kind="file.blob",
                             media_type="application/octet-stream", revision=1, attempt=1)
    assert not cas.root.exists() or not any(p.is_file() for p in cas.root.rglob("*"))
