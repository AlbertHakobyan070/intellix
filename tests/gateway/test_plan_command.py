"""`/plan` (docs/contracts/M5b.md §5): `/task`'s path with tier T2, and a document or photo captioned `/plan `."""
import json
from pathlib import Path

from telegram.ext import CommandHandler

from ds_agents.gateway import handlers
from ds_agents.gateway.handlers import COMMANDS
from ds_agents.payloads import Ingest, RunFile, StartRun
from ds_agents.plan.canonical import digest
from tests.gateway import test_handlers
from tests.gateway.fakebot import OWNER_ID, command_update, document_update, photo_update

make_harness, h = test_handlers.make_harness, test_handlers.h   # the harness fixtures, shared
GOLDEN_INGEST = Path(__file__).resolve().parents[2] / "contracts" / "golden" / "command_ingest_telegram.v1.json"


async def test_plan_records_start_run_with_tier_t2(h):
    await h.feed(command_update("plan", "compare arms A and B", message_id=40))
    [row] = h.store.rows
    assert row["kind"] == "start_run" and row["run_id"] is None and row["dedupe_key"] == f"tg:{OWNER_ID}:40"
    assert row["actor"] == f"telegram:{OWNER_ID}"
    assert row["payload"] == {"reply_to": {"chat_id": OWNER_ID, "message_id": 40}, "text": "compare arms A and B", "tier": "T2",
                              "project_id": None, "attachments": []}
    assert not h.api.calls


async def test_plan_without_a_request_shows_usage(h):
    await h.feed(command_update("plan"))
    await h.feed(command_update("plan", "   "))
    assert h.api.texts() == ["Usage: /plan <request>"] * 2 and not h.store.rows
    await h.feed(command_update("plan@ds_test_bot", "x"))
    assert h.store.rows[0]["payload"]["tier"] == "T2"


async def test_a_document_captioned_plan_records_ingest_with_tier_t2(h):
    h.api.add_file("doc1", b"a,b\n1,2\n")
    await h.feed(document_update("d.csv", "doc1", size=8, caption="/plan x", message_id=81))
    [row] = h.store.rows
    assert row["kind"] == "ingest" and row["payload"]["tier"] == "T2" and row["payload"]["caption"] == "x"


async def test_a_document_captioned_x_records_tier_none(h):
    h.api.add_file("doc1", b"a,b\n1,2\n")
    await h.feed(document_update("d.csv", "doc1", size=8, caption="x", message_id=81))
    [row] = h.store.rows
    assert "tier" not in row["payload"] and Ingest.model_validate(row["payload"]).tier is None
    assert set(row["payload"]) == {"reply_to", "inbox_path", "file_name", "size_bytes", "sha256", "media_type", "source",
                                   "tg_file_unique_id", "caption", "drop_mtime_ns", "project_id"}


async def test_a_photo_captioned_plan_is_t2_too(h):
    h.api.add_file("ph1", b"\xff\xd8jpeg")
    await h.feed(photo_update("ph1", size=6, caption="/plan look at this", message_id=82))
    [row] = h.store.rows
    assert row["payload"]["tier"] == "T2" and row["payload"]["caption"] == "look at this"


async def test_plan_is_listed_after_task_with_its_handler(h):
    names = [c.command for c in COMMANDS]
    assert names[names.index("task") + 1] == "plan"
    line = "/plan — Run a multi-step workflow: you approve its plan first"
    assert line in handlers.GUIDE and line in handlers.START_TEXT
    registered = {n for handler in h.app.handlers[0] if isinstance(handler, CommandHandler) for n in handler.commands}
    assert "plan" in registered


def test_payloads_without_the_new_fields_validate_and_hash_as_before():
    old = {"reply_to": None, "text": "x", "tier": None, "project_id": None, "attachments": []}
    dump = StartRun.model_validate(old).model_dump(mode="json")
    assert dump == old and digest(StartRun(text="x").model_dump(mode="json")) == digest(old)
    golden = json.loads(GOLDEN_INGEST.read_text(encoding="utf-8"))
    ingest = Ingest.model_validate(golden)
    assert ingest.model_dump(mode="json") == golden and digest(ingest.model_dump(mode="json")) == digest(golden)
    assert ingest.tier is None
    file = RunFile(ref="art://chat/sha256/" + "a" * 64, file_name="d.csv", media_type="text/csv", size_bytes=3)
    with_files = StartRun(text="x", files=(file,))
    dumped = with_files.model_dump(mode="json")
    assert len(dumped["files"]) == 1 and StartRun.model_validate(dumped) == with_files
    assert Ingest.model_validate(golden | {"tier": "T2"}).model_dump(mode="json")["tier"] == "T2"
