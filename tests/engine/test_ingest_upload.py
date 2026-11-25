"""The `ingest` handler's `upload` source (docs/contracts/M7.md section 7.2; R4-4, C6-1; M7-6's acceptance).

`pg`: the real pump over a clone, the file where the api's finish leaves it (`inbox/uploads/<id>/<stored name>`), a real
`LocalCas` under `tmp_path` and `os.statvfs` patched (Windows has none). A captioned upload starts its run in the command's
`project_id`, never `projects.default`; an upload without a caption is stored, starts no run, and is settled `done` with a
message that holds no hash and no prefix of one."""
from __future__ import annotations

import hashlib
import os
import re
from types import SimpleNamespace

import pytest

from ds_agents.artifacts.cas import LocalCas
from ds_agents.engine import commands, ingest
from tests.engine.test_commands import Env as CommandsEnv

pytestmark = pytest.mark.pg

BODY = b"month,amount\n2026-01,1100\n2026-02,2200\n"
SHA = hashlib.sha256(BODY).hexdigest()
UPLOAD = "up_" + "0" * 25 + "9"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("DSA_PATHS_VIEW", raising=False)
    monkeypatch.setattr(os, "statvfs", lambda p: SimpleNamespace(f_bavail=1000, f_frsize=1 << 30), raising=False)
    folder = tmp_path / "home" / "workspace" / "inbox" / "uploads" / UPLOAD
    folder.mkdir(parents=True)
    (folder / "sales.csv").write_bytes(BODY)
    return folder


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(commands, "_HANDLERS", dict(commands._HANDLERS))


@pytest.fixture
async def env(pg_dsn, registry, tmp_path):
    e = CommandsEnv(pg_dsn)
    e.sql("INSERT INTO core.projects (id, title, data_policy) VALUES ('demo', 'Demo', 'cloud_ok')")
    ingest.register(LocalCas(tmp_path / "cas"), disk_floor_bytes=0)
    try:
        yield e
    finally:
        for pump in e.pumps:
            await pump.close()


def payload(caption: str = "") -> dict:
    return {"inbox_path": f"uploads/{UPLOAD}/sales.csv", "file_name": "Sales (Jan).csv", "size_bytes": len(BODY),
            "sha256": SHA, "media_type": "text/csv", "source": "upload", "project_id": "demo", "caption": caption,
            "reply_to": None}


async def test_a_captioned_upload_puts_the_file_into_the_cas_and_starts_its_run_in_the_commands_project(env, tmp_path):
    cid = env.add("ingest", payload("plot sales by month"), actor="console:4242", key=f"api:upload:{UPLOAD}")
    assert await env.pump().run_once() == 1
    status, result, *_ = env.settled(cid)
    assert (status, result["ok"], result["code"]) == ("done", True, "applied")
    [(run_id, project_id, request)] = env.sql("SELECT id, project_id, request FROM core.runs")
    assert (run_id, project_id) == (result["run_id"], "demo")            # not projects.default ("chat")
    assert request["text"] == "plot sales by month" and request["files"] == [
        {"ref": f"art://demo/sha256/{SHA}", "file_name": "Sales (Jan).csv", "media_type": "text/csv", "size_bytes": len(BODY)}]
    assert (tmp_path / "cas" / "sha256" / SHA[:2] / SHA[2:4] / SHA).read_bytes() == BODY


async def test_a_tabular_upload_without_a_caption_starts_its_data_card_run_in_the_commands_project(env, tmp_path):
    """M4b Revision 30 item 1 (UX-6): a CSV with no request is profiled; the message holds no hash (C6-1)."""
    cid = env.add("ingest", payload(), actor="console:4242", key=f"api:upload:{UPLOAD}")
    assert await env.pump().run_once() == 1
    status, result, *_ = env.settled(cid)
    assert (status, result["ok"], result["code"]) == ("done", True, "applied")
    [(run_id, project_id, title, request)] = env.sql("SELECT id, project_id, title, request FROM core.runs")
    assert (run_id, project_id, title) == (result["run_id"], "demo", "Data card: Sales (Jan).csv")
    assert (request["cookbook"], request["tier_forced"], request["text"]) == ("eda.data_card", "T1", "Data card")
    assert result["message"] == "Saved Sales (Jan).csv. Profiling it now: the data card follows."
    assert re.search(r"[0-9a-f]{12}", result["message"]) is None


async def test_a_non_tabular_upload_without_a_caption_is_stored_starts_no_run_and_its_message_holds_no_hash(env, tmp_path):
    cid = env.add("ingest", payload() | {"media_type": "text/plain"}, actor="console:4242", key=f"api:upload:{UPLOAD}")
    assert await env.pump().run_once() == 1
    status, result, *_ = env.settled(cid)
    assert (status, result["ok"], result["code"], result["run_id"]) == ("done", True, "applied", None)
    assert result["message"].startswith("Saved Sales (Jan).csv.")
    assert not any(SHA[i:i + 12] in result["message"] for i in range(len(SHA) - 11))
    assert re.search(r"[0-9a-f]{12}", result["message"]) is None
    assert env.sql("SELECT count(*) FROM core.runs") == [(0,)] and env.notices() == []   # the api wrote no reply_to
    assert (tmp_path / "cas" / "sha256" / SHA[:2] / SHA[2:4] / SHA).read_bytes() == BODY


async def test_an_upload_whose_bytes_differ_from_the_command_is_invalid_payload_and_no_run(env, home):
    (home / "sales.csv").write_bytes(BODY + b"2026-03,1\n")
    cid = env.add("ingest", payload("plot it") | {"size_bytes": len(BODY) + 10}, actor="console:4242", key="api:upload:x")
    assert await env.pump().run_once() == 1
    status, result, *_ = env.settled(cid)
    assert (status, result["code"]) == ("rejected", "invalid_payload") and env.sql("SELECT count(*) FROM core.runs") == [(0,)]
