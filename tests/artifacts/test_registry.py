"""The registry (docs/contracts/M1.md §6.3, §8.3) against a real PostgreSQL: forward-only binding, idempotent re-registration,
`AliasConflict`, `artifact.registered` in the caller's transaction, and identity resolution.

Every test runs on a database cloned from the migrated template (the `pg` fixtures of §3.3).
"""
from __future__ import annotations

import asyncio
import dataclasses

import pytest
from psycopg.pq import TransactionStatus

from ds_agents.artifacts.registry import AliasConflict, ArtifactNotFound, ArtifactRow, identity, register, resolve
from ds_agents.db.pool import connect
from tests.artifacts.db_support import artifact_rows, bind, event_rows, seed_run
from tests.artifacts.support import cas_location, run_alias, sha, step_alias


async def count(conn, table: str) -> int:
    cur = await conn.execute(f"SELECT count(*) FROM {table}")          # a constant of this module, never user input
    return (await cur.fetchone())[0]


# --- the first binding --------------------------------------------------------------------------------------------------------


async def test_the_first_registration_inserts_the_row_and_appends_one_event(pg_conn, run):
    alias = step_alias(run)
    row = await bind(pg_conn, alias, data=b"first", contract="ab_result.v1", meta={"rows": 3}, lineage={"cells": ["c1"]})
    assert isinstance(row, ArtifactRow)
    assert (row.alias, row.sha256, row.project_id, row.run_id) == (alias, sha(b"first"), "demo", run)
    assert (row.revision, row.attempt, row.kind, row.media_type, row.size_bytes) == (1, 1, "result.json", "application/json", 5)
    assert (row.storage, row.location, row.contract) == ("cas", cas_location(sha(b"first")), "ab_result.v1")
    assert row.meta == {"rows": 3} and row.lineage == {"cells": ["c1"]}
    assert row.checks_passed == () and row.published_path is None
    assert row.created_at == row.bound_at

    [event] = await event_rows(pg_conn, run)
    assert (event.kind, event.level, event.actor, event.step_id, event.attempt) == ("artifact.registered", "info", "system",
                                                                                   "stats.ab_test.profile", 1)
    assert event.data == {"alias": alias, "sha256": sha(b"first"), "kind": "result.json", "size": 5, "revision": 1, "attempt": 1,
                          "previous_sha256": None}
    assert len(event.summary) <= 140 and "result.json" in event.summary


async def test_a_run_input_is_bound_at_zero_zero_and_its_event_has_no_step(pg_conn, run):
    alias = run_alias(run)
    row = await bind(pg_conn, alias, data=b"a,b\n1,2\n", revision=0, attempt=0, kind="dataset.tabular", media_type="text/csv")
    assert (row.revision, row.attempt, row.kind) == (0, 0, "dataset.tabular")
    [event] = await event_rows(pg_conn, run)
    assert (event.step_id, event.attempt) == (None, None)
    assert (event.data["revision"], event.data["attempt"], event.data["alias"]) == (0, 0, alias)


async def test_the_actor_is_recorded(pg_conn, run):
    await bind(pg_conn, step_alias(run), actor="agent:analyst")
    [event] = await event_rows(pg_conn, run)
    assert event.actor == "agent:analyst"


async def test_artifact_row_has_every_column_of_the_table(pg_conn):
    cur = await pg_conn.execute("SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'core' AND table_name = 'artifacts' ORDER BY ordinal_position")
    assert [name for (name,) in await cur.fetchall()] == [field.name for field in dataclasses.fields(ArtifactRow)]


# --- the caller's transaction -------------------------------------------------------------------------------------------------


async def test_register_commits_nothing_the_caller_does(pg_conn, pg_dsn, run):
    other = await connect(pg_dsn)
    try:
        await bind(pg_conn, step_alias(run))
        assert (await count(other, "core.artifacts"), await count(other, "core.events")) == (0, 0)
        await pg_conn.commit()
        assert (await count(other, "core.artifacts"), await count(other, "core.events")) == (1, 1)
    finally:
        await other.close()


async def test_rolling_back_the_callers_transaction_takes_the_row_and_the_event(pg_conn, run):
    await bind(pg_conn, step_alias(run))
    await pg_conn.rollback()
    assert (await count(pg_conn, "core.artifacts"), await count(pg_conn, "core.events")) == (0, 0)
    cur = await pg_conn.execute("SELECT last_seq FROM core.runs WHERE id = %s", (run,))
    assert (await cur.fetchone())[0] == 0                             # the event's sequence number rolled back too


# --- forward-only binding -----------------------------------------------------------------------------------------------------


async def test_a_later_attempt_rebinds_and_so_does_a_new_revision(pg_conn, run):
    alias = step_alias(run)
    first = await bind(pg_conn, alias, data=b"v1", revision=1, attempt=1)
    await pg_conn.commit()
    second = await bind(pg_conn, alias, data=b"v2", revision=1, attempt=2)
    await pg_conn.commit()
    third = await bind(pg_conn, alias, data=b"v3", revision=2, attempt=1)       # a new revision restarts the attempts
    await pg_conn.commit()

    assert [(r.sha256, r.revision, r.attempt) for r in (second, third)] == [(sha(b"v2"), 1, 2), (sha(b"v3"), 2, 1)]
    assert first.created_at == second.created_at == third.created_at          # created_at is the first binding
    assert first.bound_at < second.bound_at < third.bound_at                   # bound_at is the latest
    [stored] = await artifact_rows(pg_conn)
    assert (stored.sha256, stored.revision, stored.attempt) == (sha(b"v3"), 2, 1)
    events = await event_rows(pg_conn, run, "artifact.registered")             # every binding stays visible in the events
    assert [e.data["previous_sha256"] for e in events] == [None, sha(b"v1"), sha(b"v2")]
    assert [e.data["sha256"] for e in events] == [sha(b"v1"), sha(b"v2"), sha(b"v3")]
    assert [(e.data["revision"], e.data["attempt"]) for e in events] == [(1, 1), (1, 2), (2, 1)]


async def test_a_forward_rebind_does_not_inherit_the_checks_and_the_publication_of_the_bytes_it_replaces(pg_conn, run):
    alias = step_alias(run)
    await bind(pg_conn, alias, data=b"attempt 1, checked and published", attempt=1)
    await pg_conn.execute("UPDATE core.artifacts SET checks_passed = '{stat.srm}', "
                          "published_path = 'projects/demo/runs/r/result.json' WHERE alias = %s", (alias,))
    await pg_conn.commit()
    row = await bind(pg_conn, alias, data=b"attempt 2, never checked", attempt=2)
    assert (row.checks_passed, row.published_path) == ((), None)               # the new bytes were neither checked nor published


async def test_a_stale_binding_cannot_overwrite_a_newer_output(pg_conn, run):
    alias = step_alias(run)
    await bind(pg_conn, alias, data=b"new", revision=2, attempt=1)
    await pg_conn.commit()
    with pytest.raises(AliasConflict) as error:                                # a zombie attempt of the old revision
        await bind(pg_conn, alias, data=b"zombie", revision=1, attempt=9)
    conflict = error.value
    assert (conflict.alias, conflict.bound_sha256, conflict.new_sha256) == (alias, sha(b"new"), sha(b"zombie"))
    assert (conflict.bound, conflict.new) == ((2, 1), (1, 9))
    assert (await resolve(pg_conn, alias)).sha256 == sha(b"new")
    assert len(await event_rows(pg_conn, run, "artifact.registered")) == 1     # the refusal appended nothing


async def test_different_bytes_at_the_same_binding_conflict(pg_conn, run):
    alias = step_alias(run)
    await bind(pg_conn, alias, data=b"one", revision=1, attempt=2)
    with pytest.raises(AliasConflict) as error:
        await bind(pg_conn, alias, data=b"two", revision=1, attempt=2)
    assert (error.value.bound, error.value.new) == ((1, 2), (1, 2))
    assert (error.value.bound_sha256, error.value.new_sha256) == (sha(b"one"), sha(b"two"))


async def test_registering_the_same_binding_again_is_idempotent(pg_conn, run):
    alias = step_alias(run)
    first = await bind(pg_conn, alias, data=b"same")
    await pg_conn.commit()
    again = await bind(pg_conn, alias, data=b"same")
    await pg_conn.commit()
    assert again == first                                                      # the stored row, bound_at included
    assert len(await event_rows(pg_conn, run, "artifact.registered")) == 1    # and no second event


async def test_an_idempotent_re_registration_keeps_the_checks_and_the_publication(pg_conn, run):
    alias = step_alias(run)
    first = await bind(pg_conn, alias, data=b"checked and published")
    await pg_conn.execute("UPDATE core.artifacts SET checks_passed = '{stat.srm}', "
                          "published_path = 'projects/demo/runs/r/result.json' WHERE alias = %s", (alias,))
    await pg_conn.commit()
    again = await bind(pg_conn, alias, data=b"checked and published")          # the same bytes at the same binding
    assert (again.checks_passed, again.published_path) == (("stat.srm",), "projects/demo/runs/r/result.json")
    assert again.bound_at == first.bound_at                                    # nothing was rebound, so nothing was reset


async def test_the_same_bytes_at_an_older_binding_return_the_bound_row(pg_conn, run):
    alias = step_alias(run)
    bound = await bind(pg_conn, alias, data=b"same", revision=1, attempt=3)
    await pg_conn.commit()
    returned = await bind(pg_conn, alias, data=b"same", revision=1, attempt=2)   # a retry that lost the race, same output
    assert returned == bound and (returned.revision, returned.attempt) == (1, 3)
    assert len(await event_rows(pg_conn, run, "artifact.registered")) == 1


async def test_an_alias_conflict_leaves_the_transaction_usable(pg_conn, run):
    alias = step_alias(run)
    await bind(pg_conn, alias, data=b"one")
    with pytest.raises(AliasConflict):
        await bind(pg_conn, alias, data=b"two")
    await bind(pg_conn, step_alias(run, name="other"), data=b"three")           # no "transaction is aborted" error
    await pg_conn.commit()
    assert len(await artifact_rows(pg_conn)) == 2


async def test_fenced_registrations_of_one_alias_from_many_connections_keep_a_single_forward_chain(pg_dsn, run):
    """Six workers register attempts 1..6 of one alias at once, each in a fenced transaction (docs/contracts/M1.md §5.6)."""
    alias = step_alias(run)

    async def worker(attempt: int):
        conn = await connect(pg_dsn)
        try:
            await conn.execute("SELECT driver_epoch FROM core.runs WHERE id = %s FOR NO KEY UPDATE", (run,))
            try:
                row = await bind(conn, alias, data=f"attempt {attempt}".encode(), revision=1, attempt=attempt)
            except AliasConflict:
                await conn.rollback()
                return None
            await conn.commit()
            return row
        finally:
            await conn.close()

    outcomes = await asyncio.gather(*(worker(attempt) for attempt in range(1, 7)))
    bound = [row for row in outcomes if row is not None]

    conn = await connect(pg_dsn)
    try:
        [stored] = await artifact_rows(conn)
        assert (stored.revision, stored.attempt, stored.sha256) == (1, 6, sha(b"attempt 6"))
        events = await event_rows(conn, run, "artifact.registered")
        assert len(events) == len(bound)                                       # one event per binding that moved forward
        assert [e.data["previous_sha256"] for e in events] == [None] + [e.data["sha256"] for e in events[:-1]]
        attempts = [e.data["attempt"] for e in events]
        assert attempts == sorted(attempts) and attempts[-1] == 6
    finally:
        await conn.close()


# --- arguments are checked before any SQL -------------------------------------------------------------------------------------


@pytest.mark.parametrize("override", [
    {"sha256": "XYZ"}, {"sha256": "A" * 64}, {"kind": "nope.json"}, {"kind": "DataProfile"}, {"storage": "s3"},
    {"size_bytes": -1}, {"revision": 0, "attempt": 1}, {"revision": 1, "attempt": 0}, {"revision": 0, "attempt": 0}], ids=str)
async def test_a_step_output_with_invalid_arguments_is_refused_before_any_sql(pg_conn, run, override):
    with pytest.raises(ValueError):
        await bind(pg_conn, step_alias(run), **override)
    assert pg_conn.info.transaction_status == TransactionStatus.IDLE          # nothing was sent, so nothing can be aborted


@pytest.mark.parametrize(("revision", "attempt"), [(1, 1), (0, 1), (1, 0)])
async def test_a_run_input_must_be_bound_at_zero_zero(pg_conn, run, revision, attempt):
    with pytest.raises(ValueError):
        await bind(pg_conn, run_alias(run), revision=revision, attempt=attempt)
    assert pg_conn.info.transaction_status == TransactionStatus.IDLE


@pytest.mark.parametrize("alias", ["not a reference", f"art://demo/sha256/{'0' * 64}", "art://demo/run_x/s.a/n"])
async def test_only_an_alias_can_be_registered(pg_conn, run, alias):
    with pytest.raises(ValueError):
        await bind(pg_conn, alias)
    assert pg_conn.info.transaction_status == TransactionStatus.IDLE


async def test_register_takes_keywords_only(pg_conn, run):
    with pytest.raises(TypeError):
        await register(pg_conn, step_alias(run), sha(b"x"))                    # type: ignore[misc]


# --- resolve ------------------------------------------------------------------------------------------------------------------


async def test_resolve_returns_the_row_of_an_alias(pg_conn, run):
    alias = step_alias(run)
    registered = await bind(pg_conn, alias, data=b"payload")
    assert await resolve(pg_conn, alias) == registered


async def test_resolve_of_an_unknown_alias_is_not_found(pg_conn, run):
    with pytest.raises(ArtifactNotFound):
        await resolve(pg_conn, step_alias(run, name="nothing"))
    with pytest.raises(ArtifactNotFound):
        await resolve(pg_conn, identity("demo", sha(b"never registered")))


async def test_resolve_refuses_a_malformed_reference(pg_conn):
    with pytest.raises(ValueError):
        await resolve(pg_conn, "art://demo/nothing")


async def test_an_identity_resolves_to_the_earliest_created_row(pg_conn, run):
    first = step_alias(run, name="first", step="stats.a.one")
    second = step_alias(run, name="second", step="stats.a.two")
    one = await bind(pg_conn, first, data=b"shared bytes")
    await pg_conn.commit()
    await bind(pg_conn, second, data=b"shared bytes")                         # the same bytes under another alias
    await pg_conn.commit()
    assert await resolve(pg_conn, identity("demo", sha(b"shared bytes"))) == one

    await bind(pg_conn, first, data=b"other bytes", attempt=2)                # the first alias moves on to other bytes
    await pg_conn.commit()
    resolved = await resolve(pg_conn, identity("demo", sha(b"shared bytes")))
    assert resolved.alias == second                                           # and the identity follows the rows that remain


async def test_an_identity_does_not_resolve_across_projects(pg_conn, run):
    other_run = await seed_run(pg_conn, 2, "other-project")
    await bind(pg_conn, step_alias(other_run, project="other-project"), data=b"theirs")
    await pg_conn.commit()
    assert (await resolve(pg_conn, identity("other-project", sha(b"theirs")))).project_id == "other-project"
    with pytest.raises(ArtifactNotFound):
        await resolve(pg_conn, identity("demo", sha(b"theirs")))
