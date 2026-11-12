"""`TgDocument` and `RunFile` (docs/contracts/M4b.md section 2) and `enqueue_tg`'s third kind (`tg.document`).

Hermetic: a recording fake connection. The `pg` test inserts through a real `core.outbox`. The two new schemas
(`outbox_tg_document.v1.json`, `run_file.v1.json`) and the regenerated `run_request.v1.json` are compared byte for byte;
`DSA_WRITE_SCHEMAS=1` rewrites them."""
import json
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents import outbox
from ds_agents import payloads as p

SCHEMAS = Path(__file__).resolve().parent.parent / "contracts" / "schemas"
RUN = "run_01JAAAAAAAAAAAAAAAAAAAAAAA"
SHA = "a" * 64
REF = f"art://demo/sha256/{SHA}"


def document(**over) -> p.TgDocument:
    base = {"chat_id": 42, "published_path": "published/sales_chart.png", "caption": "sales by month",
            "file_name": "sales_chart.png", "media_type": "image/png"}
    return p.TgDocument(**{**base, **over})


@pytest.mark.parametrize(("name", "model"), [("outbox_tg_document", p.TgDocument), ("run_file", p.RunFile),
                                              ("run_request", p.RunRequest)])
def test_schema_file_is_the_generated_one(name, model):
    path = SCHEMAS / f"{name}.v1.json"
    expected = (json.dumps(model.model_json_schema(), indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


def test_a_run_request_without_files_validates_as_before_and_one_with_files_round_trips():
    old = {"text": "plot it", "actor": "telegram:1"}
    assert p.RunRequest.model_validate(old).files == ()
    file = p.RunFile(ref=REF, file_name="a.csv", media_type="text/csv", size_bytes=10)
    request = p.RunRequest(text="plot it", actor="telegram:1", files=(file,))
    assert p.RunRequest.model_validate(json.loads(request.model_dump_json())) == request
    assert request.attachments == ()


@pytest.mark.parametrize("bad", [{"ref": f"art://demo/run_x/{SHA}"}, {"ref": f"art://demo/sha256/{SHA[:-1]}"},
                                 {"ref": f"/demo/sha256/{SHA}"}, {"file_name": "x" * 256}, {"media_type": "x" * 128},
                                 {"size_bytes": -1}])
def test_a_run_file_is_bounded(bad):
    with pytest.raises(ValidationError):
        p.RunFile(**{"ref": REF, "file_name": "a.csv", "media_type": "text/csv", "size_bytes": 1, **bad})


def test_a_tg_document_is_bounded_and_defaults():
    doc = document()
    assert doc.as_photo is False and doc.track is None and doc.reply_to_message_id is None
    document(caption="x" * 1024)
    document(caption="😀" * 512)
    for bad in ({"caption": "x" * 1025}, {"caption": "😀" * 513}, {"chat_id": "x"}, {"surprise": 1},
                {"published_path": "/abs/a.pdf"}, {"published_path": "projects/../a.pdf"}, {"published_path": "a\\b.pdf"},
                {"published_path": "a//b.pdf"}, {"published_path": "./a.pdf"}, {"published_path": "a/\x00.pdf"}):
        with pytest.raises(ValidationError):
            document(**bad)


class Cursor:
    def __init__(self, rows):
        self._rows = rows

    async def fetchone(self):
        return self._rows[0] if self._rows else None


class RecordingConn:
    def __init__(self, rows=((7,),)):
        self.rows = rows
        self.executed = []

    async def execute(self, sql, params=()):
        self.executed.append((sql, params))
        return Cursor(self.rows)


async def test_enqueue_tg_of_a_document_inserts_a_tg_document_row_for_the_gateway():
    conn = RecordingConn()
    track = p.Track(kind="result", run_id=RUN)
    got = await outbox.enqueue_tg(conn, document(track=track, as_photo=True), dedupe_key="pub:1", run_id=RUN)
    assert got == 7
    (sql, params), = conn.executed
    assert "ON CONFLICT (dedupe_key) DO NOTHING RETURNING id" in sql and "'L1', 'gateway'" in sql
    assert params[:4] == ("pub:1", "tg.document", RUN, None)
    assert params[4].obj == {"chat_id": 42, "published_path": "published/sales_chart.png", "caption": "sales by month",
                             "file_name": "sales_chart.png", "media_type": "image/png", "as_photo": True,
                             "track": {"kind": "result", "run_id": RUN}}


async def test_enqueue_tg_still_takes_only_the_three_models():
    conn = RecordingConn()
    with pytest.raises(TypeError, match="TgSend or a TgEdit or a TgDocument"):
        await outbox.enqueue_tg(conn, {"chat_id": 1}, dedupe_key="k")
    assert conn.executed == []


async def test_a_document_row_is_inserted_once_per_dedupe_key(pg_conn):
    await pg_conn.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo') ON CONFLICT (id) DO NOTHING")
    first = await outbox.enqueue_tg(pg_conn, document(), dedupe_key="pub:run:1")
    second = await outbox.enqueue_tg(pg_conn, document(caption="other"), dedupe_key="pub:run:1")
    assert isinstance(first, int) and second is None
    cur = await pg_conn.execute(
        "SELECT kind, side_effect, consumer, payload->>'caption' FROM core.outbox WHERE dedupe_key = 'pub:run:1'")
    assert await cur.fetchall() == [("tg.document", "L1", "gateway", "sales by month")]
