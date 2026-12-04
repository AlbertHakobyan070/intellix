"""The ``ingest`` command handler (docs/contracts/M4b.md section 3.4, Revision 8; M4-7a).

Hermetic: the handler over a fake connection and a fake or real ``LocalCas`` under ``tmp_path`` (``DS_AGENTS_HOME`` points there),
``os.statvfs`` patched. The last test (``pg``) runs the real pump and shows a drop command and a captioned attachment of the same
file fill the same ``RunFile``. ``kind_for`` is M4-7b's and the planted-PII flow M4-7w's: neither is tested here."""
import hashlib
import os
import subprocess
import sys
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import pytest

from ds_agents.artifacts import cas as cas_module
from ds_agents.artifacts.cas import LocalCas, UnsafeSource
from ds_agents.engine import commands, ingest, lifecycle
from ds_agents.engine.commands import CommandPump, CommandRow, PumpContext
from ds_agents.payloads import DROP_MEDIA_TYPES, Ingest, RunFile
from tests.engine.test_commands import Env as CommandsEnv

GIB = 1 << 30
REPLY = {"chat_id": 42, "message_id": 9}
BODY = b"a,b\n1,2\n3,4\n"
SHA = hashlib.sha256(BODY).hexdigest()


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("DSA_PATHS_VIEW", raising=False)
    inbox = tmp_path / "home" / "workspace" / "inbox"
    (inbox / "drop").mkdir(parents=True)
    (inbox / "2026-11-04").mkdir()
    return inbox


@pytest.fixture
def registry(monkeypatch):
    reg = dict(commands._HANDLERS)
    monkeypatch.setattr(commands, "_HANDLERS", reg)
    return reg


class FakeCas:
    """A BlobStore whose ``put_bytes`` raises: the handler streams."""

    def __init__(self, root, *, result=None, error=None):
        self.root, self.result, self.error, self.put_files = root, result, error, []

    async def put_bytes(self, data):
        raise AssertionError("ingest must not read the file into memory")

    async def put_file(self, src):
        self.put_files.append(src)
        if self.error:
            raise self.error
        return self.result

    async def get_bytes(self, sha256):
        raise AssertionError

    async def has(self, sha256):
        raise AssertionError


class Cursor:
    def __init__(self, row):
        self._row = row

    async def fetchone(self):
        return self._row


class Conn:
    def __init__(self):
        self.sql = []

    async def execute(self, sql, params=()):
        self.sql.append(sql)
        return Cursor(("chat",))            # the projects.default setting


@pytest.fixture
def created(monkeypatch):
    calls = []

    async def create_run(conn, **kw):
        calls.append(kw)
        return SimpleNamespace(id=kw["run_id"]), True
    monkeypatch.setattr(lifecycle, "create_run", create_run)
    return calls


@pytest.fixture(autouse=True)
def roomy_disk(monkeypatch):
    monkeypatch.setattr(os, "statvfs", lambda p: SimpleNamespace(f_bavail=1000, f_frsize=GIB), raising=False)


def put_drop(inbox, name="sales.csv", body=BODY) -> Path:
    path = inbox / "drop" / name
    path.write_bytes(body)
    return path


def payload(inbox, *, source="drop", name="sales.csv", caption="plot it", **over) -> dict:
    if source == "drop":
        st = os.lstat(inbox / "drop" / name)
        base = {"inbox_path": f"drop/{name}", "file_name": name, "size_bytes": st.st_size, "sha256": SHA,
                "media_type": "text/csv", "source": "drop", "drop_mtime_ns": st.st_mtime_ns, "caption": caption}
    else:
        base = {"inbox_path": f"2026-11-04/12_{name}", "file_name": name, "size_bytes": len(BODY), "sha256": SHA,
                "media_type": "text/csv", "source": "telegram", "tg_file_unique_id": "u1", "caption": caption}
    return {"reply_to": REPLY, **base, **over}


def row(data, cid=7, actor="telegram:42") -> CommandRow:
    Ingest.model_validate(data)             # the pump validates before the handler
    return CommandRow(cid, "ingest", None, data, actor, f"tg:42:{cid}", 1_793_793_600_501)


async def apply(data, cas, floor=10 * GIB, actor="telegram:42"):
    ingest.register(cas, disk_floor_bytes=floor)
    handler, model = commands._HANDLERS["ingest"]
    assert model is Ingest
    return await handler(PumpContext("x", None, lambda: "p"), Conn(), row(data, actor=actor))


# --- registration -------------------------------------------------------------------------------------------------------


def test_register_adds_the_ingest_handler_and_a_repeat_replaces_the_cas_and_the_floor(registry, tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "_state", None)
    first, second = FakeCas(tmp_path), FakeCas(tmp_path)
    ingest.register(first, disk_floor_bytes=GIB)
    assert registry["ingest"] == (ingest.handle_ingest, Ingest) and ingest._state == (first, GIB)
    ingest.register(second, disk_floor_bytes=5)                 # repeatable for its own handler: no raise
    assert registry["ingest"] == (ingest.handle_ingest, Ingest) and ingest._state == (second, 5)


def test_register_refuses_a_kind_held_by_a_handler_that_is_not_ingests_and_keeps_the_state(registry, tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "_state", None)
    foreign = (lambda *a: None, Ingest)
    registry["ingest"] = foreign
    with pytest.raises(ValueError, match="already registered"):
        ingest.register(FakeCas(tmp_path), disk_floor_bytes=GIB)
    assert registry["ingest"] == foreign and ingest._state is None


async def test_the_handler_refuses_to_run_before_register(monkeypatch):
    monkeypatch.setattr(ingest, "_state", None)
    with pytest.raises(RuntimeError, match="register"):
        await ingest.handle_ingest(PumpContext("x", None, lambda: "p"), Conn(), SimpleNamespace(payload={}))


# --- the happy paths: with and without a caption ------------------------------------------------------------------------


async def test_a_captioned_drop_creates_the_run_with_files_through_put_file_only(registry, home, tmp_path, created, monkeypatch):
    monkeypatch.setattr(Path, "read_bytes", lambda self: pytest.fail("Path.read_bytes"))
    put_drop(home)
    cas = FakeCas(tmp_path, result=(SHA, len(BODY)))
    applied = await apply(payload(home), cas)
    assert applied.result.ok and applied.result.code == "applied" and applied.result.run_id == created[0]["run_id"]
    assert cas.put_files == [home / "drop" / "sales.csv"]
    (kw,) = created
    assert kw["project_id"] == "chat" and kw["origin"] == "telegram" and kw["title"] == "plot it" and kw["tier"] == "T0"
    assert kw["run_id"] == ingest.run_id_for_command(7, 1_793_793_600_501)
    request = kw["request"]
    assert request.files == (RunFile(ref=f"art://chat/sha256/{SHA}", file_name="sales.csv", media_type="text/csv",
                                     size_bytes=len(BODY)),)
    assert (request.text, request.reply_to.chat_id, request.actor, request.command_id) == ("plot it", 42, "telegram:42", 7)
    assert len(applied.nudges) == 1


async def test_a_drop_sent_by_the_cli_creates_a_run_of_origin_cli(registry, home, tmp_path, created):
    put_drop(home)
    applied = await apply(payload(home, reply_to=None), FakeCas(tmp_path, result=(SHA, len(BODY))), actor="cli")
    assert applied.result.ok and created[0]["origin"] == "cli" and created[0]["request"].reply_to is None


async def test_a_telegram_ingest_with_a_caption_reads_from_the_inbox_too(registry, home, tmp_path, created):
    (home / "2026-11-04" / "12_data.csv").write_bytes(BODY)
    cas = FakeCas(tmp_path, result=(SHA, len(BODY)))
    applied = await apply(payload(home, source="telegram", name="data.csv", caption="what is this"), cas)
    assert applied.result.ok and cas.put_files == [home / "2026-11-04" / "12_data.csv"]
    assert created[0]["request"].files[0].file_name == "data.csv"


async def test_a_non_tabular_ingest_without_a_caption_saves_the_file_and_makes_no_run(registry, home, tmp_path, created):
    (home / "2026-11-04" / "12_data.xlsx").write_bytes(BODY)
    cas = FakeCas(tmp_path, result=(SHA, len(BODY)))
    applied = await apply(payload(home, source="telegram", name="data.xlsx", caption="", media_type=DROP_MEDIA_TYPES[".xlsx"]),
                          cas)
    assert created == [] and applied.nudges == () and applied.result.run_id is None
    assert applied.result.ok and applied.result.code == "applied"
    assert applied.result.message == (f"Saved data.xlsx ({SHA[:12]}). To use it, send it again with a caption saying what to do.")


# --- the data card run (M4b Revision 30 item 1; M7 §32.11 UX-6) ----------------------------------------------------------


@pytest.mark.parametrize("media_type", ["text/csv", "text/tab-separated-values", "application/vnd.apache.parquet"])
async def test_a_tabular_telegram_ingest_without_a_caption_creates_a_data_card_run_pinned_to_eda_data_card(
        registry, home, tmp_path, created, media_type):
    (home / "2026-11-04" / "12_data.csv").write_bytes(BODY)
    cas = FakeCas(tmp_path, result=(SHA, len(BODY)))
    applied = await apply(payload(home, source="telegram", name="data.csv", caption="  ", media_type=media_type), cas)
    assert cas.put_files == [home / "2026-11-04" / "12_data.csv"]                 # stored as today
    (kw,) = created
    assert (kw["project_id"], kw["origin"], kw["title"], kw["tier"]) == ("chat", "telegram", "Data card: data.csv", "T1")
    assert kw["run_id"] == ingest.run_id_for_command(7, 1_793_793_600_501)
    request = kw["request"]
    assert (request.text, request.cookbook, request.params, request.tier_forced) == ("Data card", "eda.data_card", {}, "T1")
    assert request.files == (RunFile(ref=f"art://chat/sha256/{SHA}", file_name="data.csv", media_type=media_type,
                                     size_bytes=len(BODY)),)
    assert (request.reply_to.chat_id, request.reply_to.message_id, request.actor, request.command_id) == (42, 9, "telegram:42", 7)
    assert (applied.result.ok, applied.result.code, applied.result.run_id) == (True, "applied", kw["run_id"])
    assert applied.result.message == f"Saved data.csv ({SHA[:12]}). Profiling it now: the data card follows."
    assert len(applied.nudges) == 1


async def test_a_tabular_upload_without_a_caption_creates_the_data_card_run_in_its_project_and_names_no_hash(
        registry, home, tmp_path, created):
    upload = "up_" + "0" * 25 + "9"
    (home / "uploads" / upload).mkdir(parents=True)
    (home / "uploads" / upload / "sales.csv").write_bytes(BODY)
    data = {"inbox_path": f"uploads/{upload}/sales.csv", "file_name": "Sales (Jan).csv", "size_bytes": len(BODY), "sha256": SHA,
            "media_type": "text/csv", "source": "upload", "project_id": "demo", "caption": "", "reply_to": None}
    applied = await apply(data, FakeCas(tmp_path, result=(SHA, len(BODY))), actor="console:4242")
    (kw,) = created
    assert (kw["project_id"], kw["title"], kw["tier"]) == ("demo", "Data card: Sales (Jan).csv", "T1")   # never projects.default
    assert kw["request"].cookbook == "eda.data_card" and kw["request"].reply_to is None
    assert kw["request"].files[0].ref == f"art://demo/sha256/{SHA}"
    assert applied.result.message == "Saved Sales (Jan).csv. Profiling it now: the data card follows."   # C6-1: no hash


async def test_the_data_card_runs_title_is_one_line_cut_as_title_of_cuts_it(registry, home, tmp_path, created):
    (home / "2026-11-04" / "12_data.csv").write_bytes(BODY)                     # a Telegram file name is not validated
    name = "y" * 100 + "  x.csv\n⚠️ fake banner\r"
    cas = FakeCas(tmp_path, result=(SHA, len(BODY)))
    await apply(payload(home, source="telegram", name="data.csv", caption="", file_name=name), cas)
    (kw,) = created
    assert kw["title"] == ingest.title_of(f"Data card: {name}")
    assert "fake banner" not in kw["title"] and "\n" not in kw["title"] and len(kw["title"]) <= 80


async def test_a_non_tabular_upload_without_a_caption_is_saved_as_today(registry, home, tmp_path, created):
    upload = "up_" + "0" * 25 + "9"
    (home / "uploads" / upload).mkdir(parents=True)
    (home / "uploads" / upload / "notes.txt").write_bytes(BODY)
    data = {"inbox_path": f"uploads/{upload}/notes.txt", "file_name": "notes.txt", "size_bytes": len(BODY), "sha256": SHA,
            "media_type": "text/plain", "source": "upload", "project_id": "demo", "caption": "", "reply_to": None}
    applied = await apply(data, FakeCas(tmp_path, result=(SHA, len(BODY))), actor="console:4242")
    assert created == [] and applied.nudges == () and applied.result.run_id is None
    assert applied.result.message == "Saved notes.txt. To use it, attach it to a new run in the console."


async def test_a_captioned_tabular_ingest_is_not_pinned(registry, home, tmp_path, created):
    put_drop(home)
    await apply(payload(home), FakeCas(tmp_path, result=(SHA, len(BODY))))
    assert created[0]["request"].cookbook is None and created[0]["title"] == "plot it"


# --- a staged upload (M7 section 32, the lead's note of 2026-11-26; M4b Revision 30 item 1's note) ----------------------------
# A file attached in the New-run form is an upload with its request to follow: stored only, no data card run, its message
# naming the file only (C6-1). `Ingest.staged` is left out of the dump when false, so every existing payload stays byte-equal.

STAGED_DIR = "up_" + "0" * 25 + "8"


def staged_upload(home, **over) -> dict:
    (home / "uploads" / STAGED_DIR).mkdir(parents=True, exist_ok=True)
    (home / "uploads" / STAGED_DIR / "sales.csv").write_bytes(BODY)
    return {"inbox_path": f"uploads/{STAGED_DIR}/sales.csv", "file_name": "Sales (Jan).csv", "size_bytes": len(BODY),
            "sha256": SHA, "media_type": "text/csv", "source": "upload", "project_id": "demo", "caption": "", "staged": True,
            "reply_to": None, **over}


async def test_a_staged_tabular_upload_is_stored_with_no_data_card_run_and_its_message_names_the_file_only(
        registry, home, tmp_path, created):
    cas = FakeCas(tmp_path, result=(SHA, len(BODY)))
    applied = await apply(staged_upload(home), cas, actor="console:4242")
    assert len(cas.put_files) == 1                                              # stored in the CAS, as every ingest
    assert created == [] and applied.nudges == () and applied.result.run_id is None
    assert (applied.result.ok, applied.result.code) == (True, "applied")
    assert applied.result.message == "Saved Sales (Jan).csv."
    assert SHA[:12] not in applied.result.message


def test_staged_is_for_an_upload_only_and_never_with_a_caption(home):
    with pytest.raises(ValueError, match="staged"):
        Ingest.model_validate(payload(home, source="telegram", caption="", staged=True))
    put_drop(home)
    with pytest.raises(ValueError, match="staged"):
        Ingest.model_validate(payload(home, staged=True))
    with pytest.raises(ValueError, match="staged"):
        Ingest.model_validate(staged_upload(home, caption="plot it"))         # its request follows in the run, never here
    assert Ingest.model_validate(staged_upload(home)).staged is True


GOLDEN = Path(__file__).resolve().parents[2] / "contracts" / "golden"


def test_an_unstaged_ingest_dumps_no_staged_key_so_every_stored_payload_stays_byte_equal(home):
    import json
    for name in ("command_ingest_telegram.v1.json", "command_ingest_drop.v1.json"):
        golden = json.loads((GOLDEN / name).read_text(encoding="utf-8"))
        assert Ingest.model_validate(golden).model_dump(mode="json") == golden and "staged" not in golden
    unstaged = Ingest.model_validate(staged_upload(home, staged=False)).model_dump(mode="json")
    assert "staged" not in unstaged and Ingest.model_validate(staged_upload(home, staged=False)).staged is False


def test_the_staged_upload_golden_validates_and_round_trips():
    import json
    golden = json.loads((GOLDEN / "command_ingest_upload_staged.v1.json").read_text(encoding="utf-8"))
    ingest = Ingest.model_validate(golden)
    assert (ingest.source, ingest.staged, ingest.caption) == ("upload", True, "")
    assert ingest.model_dump(mode="json") == golden


# --- refusals -----------------------------------------------------------------------------------------------------------


async def test_a_missing_file_is_not_found(registry, home, tmp_path, created):
    put_drop(home)
    data = payload(home)
    (home / "drop" / "sales.csv").unlink()
    cas = FakeCas(tmp_path, result=(SHA, len(BODY)))
    applied = await apply(data, cas)
    assert (applied.result.ok, applied.result.code) == (False, "not_found") and cas.put_files == [] and created == []


@pytest.mark.parametrize("field", ["size_bytes", "drop_mtime_ns"])
async def test_a_drop_file_changed_after_the_card_is_invalid_payload_and_stores_nothing(registry, home, tmp_path, created, field):
    put_drop(home)
    data = payload(home)
    data[field] += 1
    cas = FakeCas(tmp_path, result=(SHA, len(BODY)))
    applied = await apply(data, cas)
    assert (applied.result.ok, applied.result.code) == (False, "invalid_payload")
    assert applied.result.message == "sales.csv changed after /inbox use; send /inbox again"
    assert cas.put_files == [] and created == []


async def test_a_telegram_ingest_is_not_checked_against_a_drop_mtime(registry, home, tmp_path, created):
    (home / "2026-11-04" / "12_data.csv").write_bytes(BODY)
    data = payload(home, source="telegram", name="data.csv")
    cas = FakeCas(tmp_path, result=(SHA, len(BODY)))
    assert (await apply(data, cas)).result.ok


@pytest.mark.parametrize("result", [("c" * 64, len(BODY)), (SHA, len(BODY) + 1)])
async def test_bytes_that_differ_from_the_command_are_invalid_payload_and_no_run(registry, home, tmp_path, created, result):
    put_drop(home)
    applied = await apply(payload(home), FakeCas(tmp_path, result=result))
    assert (applied.result.ok, applied.result.code) == (False, "invalid_payload") and created == []


async def test_an_unsafe_source_is_invalid_payload_with_its_reason_and_no_path(registry, home, tmp_path, created):
    put_drop(home)
    cas = FakeCas(tmp_path, error=UnsafeSource(home / "drop" / "sales.csv", "it is a link"))
    applied = await apply(payload(home), cas)
    assert (applied.result.ok, applied.result.code) == (False, "invalid_payload") and created == []
    assert "it is a link" in applied.result.message and str(home) not in applied.result.message


async def test_an_unsafe_source_reason_survives_a_colon_in_the_path(registry, home, tmp_path, created):
    put_drop(home)
    cas = FakeCas(tmp_path, error=UnsafeSource(home / "drop" / "Q1: sales" / "a.csv", "it is a link"))
    applied = await apply(payload(home), cas)
    assert applied.result.message == "sales.csv cannot be saved: it is a link"


def make_dir_link(link: Path, target: Path) -> bool:
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        pass
    if sys.platform == "win32":
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=False)
        return done.returncode == 0
    return False


async def test_a_planted_link_in_the_path_stores_no_blob(registry, home, tmp_path, created):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.csv").write_bytes(BODY)
    if not make_dir_link(home / "drop" / "link", outside):
        pytest.skip("this host cannot create a symlink or a junction")
    st = os.lstat(outside / "secret.csv")
    data = {"inbox_path": "drop/link/secret.csv", "file_name": "secret.csv", "size_bytes": st.st_size, "sha256": SHA,
            "media_type": "text/csv", "source": "drop", "drop_mtime_ns": st.st_mtime_ns, "caption": "x", "reply_to": REPLY}
    cas = LocalCas(tmp_path / "cas")
    applied = await apply(data, cas)
    assert (applied.result.ok, applied.result.code) == (False, "invalid_payload") and created == []
    assert not list((tmp_path / "cas").rglob("*")) or not any(p.is_file() for p in (tmp_path / "cas").rglob("*"))


@pytest.mark.parametrize("source", ["drop", "telegram"])
async def test_a_disk_below_the_floor_is_invalid_state_and_no_blob(registry, home, tmp_path, created, monkeypatch, source):
    put_drop(home)
    (home / "2026-11-04" / "12_sales.csv").write_bytes(BODY)
    seen = []

    def statvfs(path):
        seen.append(path)
        return SimpleNamespace(f_bavail=10 * GIB // 4096, f_frsize=4096)       # exactly the floor free
    monkeypatch.setattr(os, "statvfs", statvfs, raising=False)
    data = payload(home, source=source, size_bytes=4096) if source == "telegram" else payload(home)
    if source == "drop":                                                          # a drop file of 4096 bytes
        put_drop(home, body=b"x" * 4096)
        data = payload(home, sha256=hashlib.sha256(b"x" * 4096).hexdigest())
    cas = FakeCas(tmp_path / "cas", result=(SHA, len(BODY)))
    applied = await apply(data, cas, floor=10 * GIB)
    assert (applied.result.ok, applied.result.code) == (False, "invalid_state") and cas.put_files == [] and created == []
    assert applied.result.message == "Not enough disk for sales.csv (4.0 KiB): 10.0 GiB free, the floor is 10 GiB."
    assert seen == [tmp_path / "cas"]


async def test_a_disk_exactly_at_the_floor_after_the_file_is_enough(registry, home, tmp_path, created, monkeypatch):
    put_drop(home)
    free = 10 * GIB + len(BODY)
    monkeypatch.setattr(os, "statvfs", lambda p: SimpleNamespace(f_bavail=free, f_frsize=1), raising=False)
    cas = FakeCas(tmp_path, result=(SHA, len(BODY)))
    assert (await apply(payload(home), cas, floor=10 * GIB)).result.ok


def test_a_dotdot_drop_path_is_invalid_payload_in_the_pump_before_the_handler_opens_anything(registry, tmp_path):
    ingest.register(FakeCas(tmp_path), disk_floor_bytes=GIB)
    bad = {"inbox_path": "drop/../x.csv", "file_name": "x.csv", "size_bytes": 1, "sha256": SHA, "media_type": "text/csv",
           "source": "drop", "drop_mtime_ns": 1, "caption": "x", "reply_to": REPLY}
    import asyncio

    pump = CommandPump(PumpContext("x", None, lambda: "p"))
    out = asyncio.run(pump._handle(None, CommandRow(1, "ingest", None, bad, "telegram:42", None, 1)))
    assert (out.result.ok, out.result.code) == (False, "invalid_payload")


# --- the streamed put (M1's, reused) --------------------------------------------------------------------------------------


class ZeroFile:
    def __init__(self, size):
        self.size, self.pos, self._zero = size, 0, bytes(1 << 20)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def readable(self):
        return True

    def readinto(self, buf):
        n = min(len(buf), self.size - self.pos)
        buf[:n] = self._zero[:n] if n <= len(self._zero) else bytes(n)
        self.pos += n
        return n

    def read(self, n):
        n = min(n, self.size - self.pos)
        self.pos += n
        return self._zero[:n]

    def seek(self, pos):
        self.pos = pos

    def tell(self):
        return self.pos


def test_a_two_gib_stream_through_put_file_has_a_flat_memory_peak(tmp_path, monkeypatch):
    size = 2 * GIB
    monkeypatch.setattr(cas_module, "open_source", lambda src: ZeroFile(size))
    cas = LocalCas(tmp_path / "cas")
    written = []
    cas._store = lambda digest, write: write(SimpleNamespace(write=lambda chunk: written.append(len(chunk)) or len(chunk)))
    expected = hashlib.sha256()
    zeros = bytes(1 << 20)
    for _ in range(size >> 20):
        expected.update(zeros)
    import asyncio

    tracemalloc.start()
    try:
        digest, got = asyncio.run(cas.put_file(tmp_path / "ignored"))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert (digest, got) == (expected.hexdigest(), size) and sum(written) == size
    assert peak < 64 * (1 << 20)


# --- pg: a drop command and an attachment fill the same RunFile ----------------------------------------------------------


@pytest.fixture
async def cenv(pg_dsn):
    e = CommandsEnv(pg_dsn)
    try:
        yield e
    finally:
        for pump in e.pumps:
            await pump.close()


async def test_a_drop_command_fills_the_same_runfile_as_a_captioned_attachment(cenv, registry, home, tmp_path):
    env = cenv
    put_drop(home)
    (home / "2026-11-04" / "12_sales.csv").write_bytes(BODY)
    ingest.register(LocalCas(tmp_path / "cas"), disk_floor_bytes=0)
    drop = env.add("ingest", payload(home), key="drop:1")
    tele = env.add("ingest", payload(home, source="telegram"), key="tg:42:12")
    bare = env.add("ingest", payload(home, source="telegram", caption=""), key="tg:42:13")   # a CSV: the data card run
    assert await env.pump().run_once() == 3
    runs = {r[0]: (r[1], r[2]) for r in env.sql("SELECT request ->> 'command_id', request -> 'files', request ->> 'cookbook' "
                                                 "FROM core.runs")}
    expected = [{"ref": f"art://chat/sha256/{SHA}", "file_name": "sales.csv", "media_type": "text/csv", "size_bytes": len(BODY)}]
    assert runs == {str(drop): (expected, None), str(tele): (expected, None), str(bare): (expected, "eda.data_card")}
    assert (tmp_path / "cas" / "sha256" / SHA[:2] / SHA[2:4] / SHA).read_bytes() == BODY
    assert [env.settled(c)[0] for c in (drop, tele, bare)] == ["done", "done", "done"]
    assert env.substrate.reconciled and len(env.substrate.reconciled) == 3
    assert env.notices() == []                                  # every ingest made a run: its progress card is the answer
