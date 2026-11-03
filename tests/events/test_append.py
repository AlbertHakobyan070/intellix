"""`append_event` (docs/contracts/M1.md §8.2): refusals come before any SQL, a summary is never truncated, data over 8192
canonical bytes is offloaded to the blob store (or refused without one), and the event is appended in the caller's
transaction."""
import json

import psycopg
import pytest

from ds_agents.events.append import (
    EventError,
    EventSummaryTooLong,
    EventTooLarge,
    UnknownEventKind,
    append_event,
)
from ds_agents.plan.canonical import CanonicalizationError, jcs
from tests.events.support import STEP, NoSql, event_rows

RUN = "run_00000000000000000000000001"


def big(n: int) -> dict:
    """Data whose canonical form is exactly 8 + n bytes: `{"p":"` + n ASCII characters + `"}`."""
    return {"p": "x" * n}


# --- refusals, before any SQL ---------------------------------------------------------------------------------------------------


def test_the_error_classes_are_value_errors():
    assert issubclass(EventError, ValueError)
    assert all(issubclass(c, EventError) for c in (UnknownEventKind, EventSummaryTooLong, EventTooLarge))


@pytest.mark.parametrize("kind", ["nope.never", "Run.Created", "run", "", "run.created "])
async def test_an_unknown_kind_is_rejected_before_any_sql(kind):
    conn = NoSql()
    with pytest.raises(UnknownEventKind, match="kind"):
        await append_event(conn, RUN, kind, actor="system")
    assert conn.sent == []


async def test_a_summary_over_140_characters_is_rejected_not_truncated_before_any_sql():
    conn = NoSql()
    with pytest.raises(EventSummaryTooLong, match="141"):
        await append_event(conn, RUN, "step.progress", actor="system", summary="x" * 141)
    assert conn.sent == []


async def test_data_over_8192_bytes_without_a_blob_store_raises_before_any_sql():
    conn = NoSql()
    with pytest.raises(EventTooLarge, match="8193"):
        await append_event(conn, RUN, "step.progress", actor="system", data=big(8185))
    assert conn.sent == []


@pytest.mark.parametrize("actor", ["", "root", "owner:", "agent", "service: gateway", "System", "owner:1 2", "user:5"])
async def test_a_bad_actor_is_rejected_before_any_sql(actor):
    conn = NoSql()
    with pytest.raises(EventError, match="actor"):
        await append_event(conn, RUN, "step.progress", actor=actor)
    assert conn.sent == []


@pytest.mark.parametrize("level", ["", "warning", "INFO", "fatal"])
async def test_a_bad_level_is_rejected_before_any_sql(level):
    conn = NoSql()
    with pytest.raises(EventError, match="level"):
        await append_event(conn, RUN, "step.progress", actor="system", level=level)
    assert conn.sent == []


async def test_data_that_has_no_canonical_form_raises_before_any_sql():
    conn = NoSql()
    with pytest.raises(CanonicalizationError):
        await append_event(conn, RUN, "step.progress", actor="system", data={"x": float("nan")})
    assert conn.sent == []


# --- appending ------------------------------------------------------------------------------------------------------------------


async def test_an_event_is_appended_with_every_column_and_its_seq_returned(pg_conn, run):
    seq = await append_event(pg_conn, run, "step.progress", actor="agent:analyst", data={"note": "fitting"}, step_id=STEP,
                             attempt=2, call_seq=3, level="warn", summary="fitting the model", cost={"usd": 0.5})
    assert seq == 1 and isinstance(seq, int)
    [row] = await event_rows(pg_conn, run)
    assert (row.seq, row.kind, row.level, row.actor, row.step_id, row.attempt, row.call_seq, row.summary) == (
        1, "step.progress", "warn", "agent:analyst", STEP, 2, 3, "fitting the model")
    assert row.data == {"note": "fitting"} and row.cost == {"usd": 0.5}


async def test_the_defaults_are_an_empty_info_event_without_step_or_cost(pg_conn, run):
    await append_event(pg_conn, run, "step.progress", actor="system")
    [row] = await event_rows(pg_conn, run)
    assert (row.level, row.summary, row.data, row.cost, row.step_id, row.attempt, row.call_seq) == (
        "info", "", {}, None, None, None, None)


@pytest.mark.parametrize("actor", ["system", "owner:123456", "agent:data_engineer", "service:gateway"])
async def test_the_four_actor_forms_are_accepted(pg_conn, run, actor):
    await append_event(pg_conn, run, "step.progress", actor=actor)
    assert (await event_rows(pg_conn, run))[0].actor == actor


async def test_seqs_are_gapless_in_append_order(pg_conn, run):
    seqs = [await append_event(pg_conn, run, "step.progress", actor="system", data={"i": i}) for i in range(5)]
    assert seqs == [1, 2, 3, 4, 5]
    assert [r.data["i"] for r in await event_rows(pg_conn, run)] == [0, 1, 2, 3, 4]


async def test_a_summary_of_exactly_140_characters_is_stored_whole(pg_conn, run):
    text = "é" * 140                                    # 280 bytes: the limit counts characters
    await append_event(pg_conn, run, "step.progress", actor="system", summary=text)
    assert (await event_rows(pg_conn, run))[0].summary == text


async def test_tuples_and_nested_json_are_stored_as_json(pg_conn, run):
    await append_event(pg_conn, run, "step.progress", actor="system", data={"a": (1, 2), "b": {"c": [None, True, 1.5, "é"]}})
    assert (await event_rows(pg_conn, run))[0].data == {"a": [1, 2], "b": {"c": [None, True, 1.5, "é"]}}


async def test_the_append_belongs_to_the_callers_transaction(pg_conn, run):
    with pytest.raises(RuntimeError, match="rolled back"):
        async with pg_conn.transaction():
            await append_event(pg_conn, run, "step.progress", actor="system", data={"i": 1})
            raise RuntimeError("rolled back")
    assert await event_rows(pg_conn, run) == []
    assert await append_event(pg_conn, run, "step.progress", actor="system", data={"i": 2}) == 1     # no gap after a rollback


async def test_an_unknown_run_is_the_databases_error_not_swallowed(pg_conn, run):
    with pytest.raises(psycopg.errors.RaiseException, match="unknown run"):
        await append_event(pg_conn, "run_0000000000000000000000000Z", "step.progress", actor="system")
    await pg_conn.rollback()


# --- the 8 KB rule --------------------------------------------------------------------------------------------------------------


async def test_data_of_exactly_8192_canonical_bytes_stays_in_the_row(pg_conn, run, blobs):
    data = big(8184)
    assert len(jcs(data)) == 8192
    await append_event(pg_conn, run, "step.progress", actor="system", data=data, blobs=blobs)
    assert (await event_rows(pg_conn, run))[0].data == data and blobs.puts == 0


async def test_data_of_8193_bytes_is_offloaded_and_replaced_by_a_stub(pg_conn, run, blobs):
    data = {"zeta": "x" * 8000, "alpha": "y" * 300, "mid": [1, 2]}
    body = jcs(data)
    assert len(body) > 8192
    await append_event(pg_conn, run, "step.progress", actor="system", data=data, blobs=blobs)
    [row] = await event_rows(pg_conn, run)
    digest = next(iter(blobs.blobs))
    assert row.data == {"$blob": f"sha256:{digest}", "bytes": len(body), "keys": ["alpha", "mid", "zeta"]}
    assert blobs.blobs[digest] == body and json.loads(blobs.blobs[digest]) == data       # the whole data, canonical


async def test_the_limit_counts_bytes_not_characters(pg_conn, run, blobs):
    data = {"p": "é" * 4093}                           # 4100 characters, 8194 bytes in UTF-8
    assert len(jcs(data)) == 8194
    await append_event(pg_conn, run, "step.progress", actor="system", data=data, blobs=blobs)
    assert "$blob" in (await event_rows(pg_conn, run))[0].data


async def test_data_beyond_the_tables_64_kb_backstop_is_offloaded_not_refused(pg_conn, run, blobs):
    data = {"p": "x" * 100_000}
    await append_event(pg_conn, run, "step.progress", actor="system", data=data, blobs=blobs)
    stub = (await event_rows(pg_conn, run))[0].data
    assert stub["bytes"] == len(jcs(data)) and stub["keys"] == ["p"]


async def test_the_stub_is_small_and_names_every_top_level_key(pg_conn, run, blobs):
    data = {k: "v" * 500 for k in "abcdefghijklmnopqrstuvwxyz"}
    await append_event(pg_conn, run, "step.progress", actor="system", data=data, blobs=blobs)
    stub = (await event_rows(pg_conn, run))[0].data
    assert set(stub) == {"$blob", "bytes", "keys"} and len(jcs(stub)) < 400 and stub["keys"] == sorted(data)
