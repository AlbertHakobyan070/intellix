"""LocalStore and S3Store (docs/contracts/M1.md §6.4) against a real PostgreSQL: the blob first, then the registration; lake
registration and reads with their hash check; the `ArtifactStore` protocol. What the store refuses before it touches the database
is in `test_lake_rules.py`.
"""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest
from psycopg.pq import TransactionStatus

from ds_agents.artifacts import cas as cas_module
from ds_agents.artifacts import store as store_module
from ds_agents.artifacts.cas import BlobCorrupt, BlobNotFound, LocalCas, UnsafeSource
from ds_agents.artifacts.registry import AliasConflict, ArtifactNotFound, identity, resolve
from ds_agents.artifacts.store import ArtifactStore, LocalStore, S3Store
from tests.artifacts.db_support import artifact_rows, bind, event_rows, seed_run
from tests.artifacts.support import PARQUET, cas_location, lake_args, make_link, run_alias, sha, step_alias, write_lake


def blobs_in_cas(cas: LocalCas) -> list[Path]:
    return sorted(p for p in cas.root.rglob("*") if p.is_file())


# --- put and put_file: the blob first, then the registration --------------------------------------------------------------------


async def test_put_stores_the_blob_then_registers_it(pg_conn, run, store, cas):
    alias = step_alias(run)
    row = await store.put(pg_conn, data=b"payload", alias=alias, kind="result.json", media_type="application/json",
                          revision=1, attempt=1, contract="ab_result.v1", meta={"rows": 1}, lineage={"step": "x"},
                          actor="agent:analyst")
    digest = sha(b"payload")
    assert (row.alias, row.sha256, row.size_bytes, row.storage, row.location) == (alias, digest, 7, "cas", cas_location(digest))
    assert (row.contract, row.meta, row.lineage) == ("ab_result.v1", {"rows": 1}, {"step": "x"})
    assert cas.path(digest).read_bytes() == b"payload"
    assert cas.root / row.location == cas.path(digest)                          # location is relative to the CAS root
    [event] = await event_rows(pg_conn, run)
    assert (event.kind, event.actor, event.data["sha256"]) == ("artifact.registered", "agent:analyst", digest)


async def test_get_returns_the_bytes_by_alias_and_by_identity(pg_conn, run, store):
    alias = step_alias(run)
    await store.put(pg_conn, data=b"read me", alias=alias, kind="report.md", media_type="text/markdown", revision=1, attempt=1)
    assert await store.get(pg_conn, alias) == b"read me"
    assert await store.get(pg_conn, identity("demo", sha(b"read me"))) == b"read me"


async def test_the_same_bytes_under_two_aliases_are_one_blob(pg_conn, run, store, cas):
    first = await store.put(pg_conn, data=b"shared", alias=step_alias(run, name="one"), kind="result.json",
                            media_type="application/json", revision=1, attempt=1)
    second = await store.put(pg_conn, data=b"shared", alias=step_alias(run, name="two", step="stats.b.two"), kind="spec.json",
                             media_type="application/json", revision=1, attempt=1)
    assert first.sha256 == second.sha256 and first.location == second.location
    assert blobs_in_cas(cas) == [cas.path(sha(b"shared"))]
    assert len(await artifact_rows(pg_conn)) == 2                                # two rows, one blob


async def test_put_file_copies_the_source_and_registers_it(pg_conn, run, store, cas, tmp_path):
    data = b"\x89PNG fake"
    src = tmp_path / "figure.png"
    src.write_bytes(data)
    row = await store.put_file(pg_conn, src=src, alias=step_alias(run, name="fig"), kind="figure.png", media_type="image/png",
                               revision=1, attempt=1)
    assert (row.sha256, row.size_bytes, row.storage, row.location) == (sha(data), len(data), "cas", cas_location(sha(data)))
    assert src.read_bytes() == data                                              # copied, never moved
    assert await store.get(pg_conn, row.alias) == data


async def test_a_run_input_can_be_put_at_zero_zero(pg_conn, run, store):
    row = await store.put(pg_conn, data=b"a,b\n", alias=run_alias(run), kind="dataset.tabular", media_type="text/csv",
                          revision=0, attempt=0)
    assert (row.revision, row.attempt) == (0, 0)


async def test_a_refused_registration_still_leaves_the_blob_stored_first(pg_conn, run, store, cas):
    arguments = {"alias": step_alias(run), "kind": "result.json", "media_type": "application/json"}
    await store.put(pg_conn, data=b"new", revision=2, attempt=1, **arguments)
    with pytest.raises(AliasConflict):
        await store.put(pg_conn, data=b"zombie", revision=1, attempt=1, **arguments)
    assert cas.path(sha(b"zombie")).exists()                                     # harmless: nothing refers to it
    assert (await resolve(pg_conn, arguments["alias"])).sha256 == sha(b"new")


async def test_get_of_a_registered_blob_that_is_gone_is_not_found(pg_conn, run, store):
    alias = step_alias(run)
    await bind(pg_conn, alias, data=b"registered only")                          # registered without a blob in the CAS
    with pytest.raises(BlobNotFound):
        await store.get(pg_conn, alias)


async def test_get_of_an_unknown_reference_is_artifact_not_found(pg_conn, run, store):
    with pytest.raises(ArtifactNotFound):
        await store.get(pg_conn, step_alias(run, name="nothing"))
    with pytest.raises(ValueError):
        await store.get(pg_conn, "art://demo/nothing")


async def test_resolve_is_the_registrys(pg_conn, run, store):
    alias = step_alias(run)
    row = await store.put(pg_conn, data=b"resolve me", alias=alias, kind="result.json", media_type="application/json",
                          revision=1, attempt=1)
    assert await store.resolve(pg_conn, alias) == row
    assert await store.resolve(pg_conn, identity("demo", row.sha256)) == row


# --- lake registration --------------------------------------------------------------------------------------------------------


async def test_lake_registration_hashes_the_file_in_place_and_never_copies_it(pg_conn, run, store, cas, lake_root):
    path, location, digest = write_lake(lake_root, "demo", b"parquet bytes")
    row = await store.register_lake(pg_conn, **lake_args(run, location, contract="events.v1"), meta={"rows": 2},
                                    actor="service:lake")
    assert (row.storage, row.location, row.sha256, row.size_bytes, row.kind, row.media_type) == (
        "lake", location, digest, 13, "table.parquet", PARQUET)
    assert (row.contract, row.meta) == ("events.v1", {"rows": 2})
    assert blobs_in_cas(cas) == []                                               # never copied
    assert path.read_bytes() == b"parquet bytes"                                 # and never rewritten
    [event] = await event_rows(pg_conn, run)
    assert (event.actor, event.data["sha256"], event.data["size"]) == ("service:lake", digest, 13)


async def test_get_of_a_lake_artifact_reads_the_file_and_verifies_its_hash(pg_conn, run, store, lake_root):
    path, location, digest = write_lake(lake_root, "demo", b"lake payload")
    row = await store.register_lake(pg_conn, **lake_args(run, location))
    assert await store.get(pg_conn, row.alias) == b"lake payload"
    assert await store.get(pg_conn, identity("demo", digest)) == b"lake payload"
    path.chmod(0o644)
    path.write_bytes(b"lake payload, edited")                                     # the file changes under the registry
    with pytest.raises(BlobCorrupt) as error:
        await store.get(pg_conn, row.alias)
    assert error.value.sha256 == digest


async def test_get_of_a_lake_artifact_whose_file_is_gone_is_not_found(pg_conn, run, store, lake_root):
    path, location, digest = write_lake(lake_root, "demo", b"lake payload")
    row = await store.register_lake(pg_conn, **lake_args(run, location))
    path.chmod(0o644)
    path.unlink()
    with pytest.raises(BlobNotFound) as error:
        await store.get(pg_conn, row.alias)
    assert error.value.sha256 == digest


async def test_get_of_a_lake_artifact_whose_directory_became_a_link_is_refused(pg_conn, run, store, lake_root):
    path, location, digest = write_lake(lake_root, "demo", b"lake payload")
    row = await store.register_lake(pg_conn, **lake_args(run, location))
    elsewhere = lake_root / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / f"{digest}.parquet").write_bytes(b"lake payload")               # the very same bytes, behind a link
    path.chmod(0o644)
    path.unlink()
    path.parent.rmdir()
    make_link(path.parent, elsewhere)                                           # the table directory becomes a link
    with pytest.raises(UnsafeSource):
        await store.get(pg_conn, row.alias)


async def test_lake_registration_follows_the_alias_rules(pg_conn, run, store, lake_root):
    _, first, _ = write_lake(lake_root, "demo", b"v1 bytes")
    _, newer, _ = write_lake(lake_root, "demo", b"v2 bytes")
    _, stale, _ = write_lake(lake_root, "demo", b"v0 bytes")
    await store.register_lake(pg_conn, **lake_args(run, first))
    await store.register_lake(pg_conn, **lake_args(run, newer, attempt=2))       # forward: rebinds
    with pytest.raises(AliasConflict):
        await store.register_lake(pg_conn, **lake_args(run, stale, attempt=1))   # a stale attempt: refused


async def test_a_second_project_has_its_own_lake_directory(pg_conn, run, store, lake_root):
    other_run = await seed_run(pg_conn, 2, "other-project")
    _, location, _ = write_lake(lake_root, "other-project", b"theirs")
    alias = step_alias(other_run, project="other-project")
    row = await store.register_lake(pg_conn, **lake_args(other_run, location, alias=alias))
    assert row.project_id == "other-project"


async def test_a_refused_lake_registration_sends_nothing_to_the_database(pg_conn, run, store, lake_root):
    digest = sha(b"not written")
    with pytest.raises(BlobNotFound):
        await store.register_lake(pg_conn, **lake_args(run, f"demo/silver/events/{digest}.parquet"))
    assert pg_conn.info.transaction_status == TransactionStatus.IDLE


# --- S3Store, the protocol, the module --------------------------------------------------------------------------------------

STORE_METHODS = ("put", "put_file", "register_lake", "get", "resolve")


@pytest.mark.parametrize("method", STORE_METHODS)
async def test_s3_store_is_an_interface_only(method):
    bound = getattr(S3Store(), method)
    required = {name: None for name, parameter in inspect.signature(bound).parameters.items()
                if name != "conn" and parameter.default is inspect.Parameter.empty}
    with pytest.raises(NotImplementedError, match=r"S3Store: Stage 2 \(D19\)"):
        await bound(None, **required)


def shape(function) -> list[tuple]:
    """Names, kinds and defaults of a function's parameters: what a caller can rely on."""
    return [(p.name, p.kind, p.default) for p in inspect.signature(function).parameters.values()]


@pytest.mark.parametrize("implementation", [LocalStore, S3Store])
def test_the_stores_match_the_artifact_store_protocol(implementation):
    for name in STORE_METHODS:
        method = getattr(implementation, name)
        assert inspect.iscoroutinefunction(method)
        assert shape(method) == shape(getattr(ArtifactStore, name))


def test_synced_folder_lives_where_the_contract_says():
    assert store_module.synced_folder is cas_module.synced_folder
