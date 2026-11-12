"""`write_jsonl` (docs/contracts/M1.md §8.4): every event of a run as one JSON line, written through a temporary file and
`os.replace`, never into a synced folder."""
import json
import os
from datetime import UTC, datetime

import pytest

from ds_agents.artifacts.cas import SyncedFolderError
from ds_agents.events import mirror
from ds_agents.events.append import append_event
from ds_agents.events.mirror import write_jsonl
from tests.events.support import STEP, NoSql

COLUMNS = {"id", "run_id", "seq", "ts", "kind", "step_id", "attempt", "call_seq", "actor", "level", "summary", "data", "cost",
           "trace_id", "span_id", "schema_v"}


async def fill(conn, run: str) -> None:
    await append_event(conn, run, "step.started", actor="system", data={"revision": 1, "attempt": 1, "resource": "batch"},
                       step_id=STEP, attempt=1)
    await append_event(conn, run, "step.progress", actor="agent:analyst",
                       data={"note": "naïve — 日本語", "z": 1, "a": [1, {"y": 2, "b": 3}]},
                       summary="é — 日本", level="debug", cost={"usd": 0.25}, call_seq=4)
    await conn.commit()


def lines(path) -> list[str]:
    return path.read_bytes().decode("utf-8").split("\n")


async def test_every_event_is_one_line_in_seq_order_and_the_count_is_returned(pg_conn, run, tmp_path):
    await fill(pg_conn, run)
    dest = tmp_path / "events.jsonl"
    assert await write_jsonl(pg_conn, run, dest) == 2
    text = lines(dest)
    assert text[-1] == "" and len(text) == 3                       # each line, the last included, ends with "\n"
    rows = [json.loads(line) for line in text[:-1]]
    assert [r["seq"] for r in rows] == [1, 2] and [r["kind"] for r in rows] == ["step.started", "step.progress"]
    assert all(set(r) == COLUMNS for r in rows)
    assert rows[0]["data"] == {"revision": 1, "attempt": 1, "resource": "batch"} and rows[0]["step_id"] == STEP
    assert rows[1]["cost"] == {"usd": 0.25} and rows[1]["call_seq"] == 4 and rows[1]["level"] == "debug"


async def test_a_line_is_json_dumps_with_sorted_keys_compact_separators_and_unescaped_text(pg_conn, run, tmp_path):
    await fill(pg_conn, run)
    dest = tmp_path / "events.jsonl"
    await write_jsonl(pg_conn, run, dest)
    raw = lines(dest)[1]
    row = json.loads(raw)
    assert raw == json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert "naïve — 日本語" in raw and "\\u" not in raw                # ensure_ascii=False
    assert raw.index('"a":') < raw.index('"z":') and raw.index('"b":3') < raw.index('"y":2')       # keys sorted at every depth
    assert ": " not in raw and ", " not in raw


async def test_ts_is_iso_8601_in_utc(pg_conn, run, tmp_path):
    await fill(pg_conn, run)
    dest = tmp_path / "events.jsonl"
    await write_jsonl(pg_conn, run, dest)
    cur = await pg_conn.execute("SELECT seq, ts FROM core.events WHERE run_id = %s ORDER BY seq", (run,))
    stored = await cur.fetchall()
    for line, (_, ts) in zip(lines(dest)[:-1], stored, strict=True):
        written = datetime.fromisoformat(json.loads(line)["ts"])
        assert written.utcoffset().total_seconds() == 0 and written.tzinfo is not None
        assert written == ts and written.astimezone(UTC) == ts.astimezone(UTC)


async def test_an_offloaded_event_is_mirrored_as_its_stub(pg_conn, run, tmp_path, blobs):
    await append_event(pg_conn, run, "step.progress", actor="system", data={"p": "x" * 9000}, blobs=blobs)
    await pg_conn.commit()
    dest = tmp_path / "events.jsonl"
    await write_jsonl(pg_conn, run, dest)
    [row] = [json.loads(line) for line in lines(dest)[:-1]]
    assert set(row["data"]) == {"$blob", "bytes", "keys"}


async def test_a_run_without_events_gives_an_empty_file(pg_conn, run, tmp_path):
    dest = tmp_path / "events.jsonl"
    assert await write_jsonl(pg_conn, run, dest) == 0
    assert dest.read_bytes() == b""


async def test_only_the_events_of_the_given_run_are_written(pg_conn, run, tmp_path):
    from tests.events.support import seed_run

    other = await seed_run(pg_conn, 2)
    await fill(pg_conn, run)
    await append_event(pg_conn, other, "step.progress", actor="system")
    await pg_conn.commit()
    dest = tmp_path / "events.jsonl"
    assert await write_jsonl(pg_conn, other, dest) == 1
    assert {json.loads(line)["run_id"] for line in lines(dest)[:-1]} == {other}


async def test_an_existing_file_is_replaced_whole_and_no_temporary_file_is_left(pg_conn, run, tmp_path):
    dest = tmp_path / "events.jsonl"
    dest.write_text("old content\n", encoding="utf-8")
    await fill(pg_conn, run)
    await write_jsonl(pg_conn, run, dest)
    assert "old content" not in dest.read_text(encoding="utf-8") and len(lines(dest)) == 3
    assert [p.name for p in tmp_path.iterdir()] == ["events.jsonl"]


async def test_the_file_is_written_to_a_temporary_name_and_swapped_in_with_os_replace(pg_conn, run, tmp_path, monkeypatch):
    await fill(pg_conn, run)
    dest = tmp_path / "events.jsonl"
    swaps = []
    real = os.replace

    def spy(src, dst):
        swaps.append((os.path.basename(src), os.path.dirname(src) == os.path.dirname(dst), os.path.exists(dst)))
        real(src, dst)

    monkeypatch.setattr(mirror.os, "replace", spy)
    await write_jsonl(pg_conn, run, dest)
    [(temp, same_directory, existed)] = swaps
    assert temp != "events.jsonl" and temp.startswith("events.jsonl") and same_directory and not existed


async def test_a_failure_before_the_swap_keeps_the_old_file_and_removes_the_temporary_one(pg_conn, run, tmp_path, monkeypatch):
    dest = tmp_path / "events.jsonl"
    dest.write_text("old content\n", encoding="utf-8")
    await fill(pg_conn, run)

    def refuse(src, dst):
        raise PermissionError("the destination is open elsewhere")

    monkeypatch.setattr(mirror.os, "replace", refuse)
    with pytest.raises(PermissionError, match="open elsewhere"):
        await write_jsonl(pg_conn, run, dest)
    assert dest.read_text(encoding="utf-8") == "old content\n"
    assert [p.name for p in tmp_path.iterdir()] == ["events.jsonl"]


async def test_a_missing_destination_folder_is_an_error_not_a_new_folder(pg_conn, run, tmp_path):
    with pytest.raises(FileNotFoundError):
        await write_jsonl(pg_conn, run, tmp_path / "runs" / "events.jsonl")
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize("folder", ["OneDrive", "Dropbox", "Google Drive", "iCloudDrive", "OneDrive - Contoso"])
async def test_a_destination_inside_a_synced_folder_is_refused_before_anything_is_read_or_written(tmp_path, folder):
    dest = tmp_path / folder / "events.jsonl"
    dest.parent.mkdir()
    conn = NoSql()
    with pytest.raises(SyncedFolderError) as error:
        await write_jsonl(conn, "run_00000000000000000000000001", dest)
    assert error.value.path == dest and conn.sent == [] and list(dest.parent.iterdir()) == []


async def test_a_destination_under_the_onedrive_variable_is_refused(tmp_path, monkeypatch):
    sync_root = tmp_path / "sync"
    sync_root.mkdir()
    monkeypatch.setenv("OneDrive", str(sync_root))
    with pytest.raises(SyncedFolderError, match="OneDrive"):
        await write_jsonl(NoSql(), "run_00000000000000000000000001", sync_root / "events.jsonl")
