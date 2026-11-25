"""The shared models and display rules of docs/contracts/M2a.md §11 (`ds_agents.payloads`) and their JSON Schemas.

Each file `contracts/schemas/<name>.v1.json` is the model's own schema serialised as in M1 §2.7:
`json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=True) + "\\n"`. This test regenerates them and compares bytes;
`DSA_WRITE_SCHEMAS=1` rewrites the files instead."""
import json
import os
import re
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents import payloads as p

SCHEMAS = Path(__file__).resolve().parent.parent / "contracts" / "schemas"
RUN = "run_01JAAAAAAAAAAAAAAAAAAAAAAA"
GATE = "gate_01JAAAAAAAAAAAAAAAAAAAAAAA"
SHA = "a" * 64

SCHEMA_MODELS = {
    "tg_ref": p.TgRef,
    "button": p.Button,
    "track": p.Track,
    "outbox_tg_send": p.TgSend,
    "tg_target": p.TgTarget,
    "outbox_tg_edit": p.TgEdit,
    "command_start_run": p.StartRun,
    "command_cancel": p.Cancel,
    "command_continue": p.Continue,
    "command_ingest": p.Ingest,
    "command_set_setting": p.SetSetting,
    "command_set_project": p.SetProject,
    "command_send_artifact": p.SendArtifact,
    "command_result": p.CommandResult,
    "run_request": p.RunRequest,
    "event_run_created": p.RunCreatedData,
    "event_run_status": p.RunStatusData,
    "probe_result": p.ProbeResult,
    "heartbeat_detail": p.HeartbeatDetail,
}


def serialise(schema: dict) -> bytes:
    return (json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


@pytest.mark.parametrize("name", SCHEMA_MODELS)
def test_schema_file_is_the_generated_one(name):
    path = SCHEMAS / f"{name}.v1.json"
    expected = serialise(SCHEMA_MODELS[name].model_json_schema())
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    # git on Windows may check text files out with CRLF (core.autocrlf); the committed file has LF line ends
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


# --- helpers ----------------------------------------------------------------------------------------------------------------


def test_tg_len_counts_utf16_units():
    assert p.tg_len("abc") == 3
    assert p.tg_len("😀") == 2          # an emoji is a surrogate pair
    assert p.tg_len("Հայ") == 3
    assert p.TG_LIMIT == 4096


def test_tg_cut_keeps_a_short_text_and_marks_a_cut():
    assert p.tg_cut("hello", 100) == "hello"
    cut = p.tg_cut("x" * 5000)
    assert p.tg_len(cut) <= p.TG_LIMIT and cut.endswith("\n…(cut)")


@pytest.mark.parametrize("limit", [-5, 0, 1, 2, 6, 7, 8, 9, 10, 50])
def test_tg_cut_terminates_and_fits_for_every_limit(limit):
    for text in ("x" * 200, "😀" * 200, "a😀" * 100):
        cut = p.tg_cut(text, limit)
        assert p.tg_len(cut) <= max(limit, 0)
        cut.encode("utf-8")            # no lone surrogate
    assert p.tg_cut("anything", 0) == "" and p.tg_cut("anything", -1) == ""


def test_tg_cut_never_splits_a_surrogate_pair():
    cut = p.tg_cut("😀" * 100, 21)     # head budget 14 units = 7 emoji
    assert cut == "😀" * 7 + "\n…(cut)"
    odd = p.tg_cut("😀" * 100, 20)     # head budget 13 units: the half pair is dropped
    assert odd == "😀" * 6 + "\n…(cut)" and p.tg_len(odd) <= 20


def test_cut_chars_counts_code_points_with_the_ellipsis_inside():
    assert p.cut_chars("hello", 5) == "hello"
    assert p.cut_chars("hello world", 5) == "hell…"
    assert p.cut_chars("😀" * 10, 4) == "😀😀😀…"


def test_fmt_duration_rounds_half_up_at_each_step():
    assert p.fmt_duration(0) == "0 s"
    assert p.fmt_duration(59.4) == "59 s"
    assert p.fmt_duration(59.5) == "1 min"
    assert p.fmt_duration(150) == "3 min"
    assert p.fmt_duration(3570) == "1 h 0 min"
    assert p.fmt_duration(7170) == "2 h 0 min"
    assert p.fmt_duration(3600 + 30 * 60) == "1 h 30 min"


def test_fmt_usd():
    assert p.fmt_usd(None) is None
    assert p.fmt_usd(Decimal(0)) is None
    assert p.fmt_usd(Decimal("0.004")) == "<$0.01"
    assert p.fmt_usd(Decimal("0.005")) == "$0.01"
    assert p.fmt_usd(Decimal("0.165")) == "$0.17"
    assert p.fmt_usd(Decimal("12")) == "$12.00"


def test_short_ref_and_tables():
    assert p.short_ref(RUN) == "…" + RUN[-6:]
    assert p.STALE_AFTER_S == 45
    assert set(p.RUN_GLYPH) == set(p.RUN_LABEL) == {
        "created", "planning", "awaiting_gate", "running", "draining", "paused", "paused_quota", "completed", "failed",
        "cancelled"}
    assert p.RUN_GLYPH["running"] == "🔄" and p.RUN_LABEL["awaiting_gate"] == "waiting for your approval"
    assert p.RUN_LABEL["paused_quota"] == "paused: out of quota" and p.RUN_LABEL["draining"] == "cancelling"


# --- validators -------------------------------------------------------------------------------------------------------------


def test_button_has_exactly_one_target():
    p.Button(text="⏹ Cancel", callback_data=f"run:cancel:{RUN}")
    p.Button(text="Open", url="https://example.org/x")
    p.Button(text="Open", web_app_url="https://example.org/#/runs/x")
    for bad in ({"text": "x"}, {"text": "x", "url": "https://a.b", "web_app_url": "https://a.b"},
                {"text": "x", "callback_data": "run:cancel:x", "url": "https://a.b"}):
        with pytest.raises(ValidationError):
            p.Button(**bad)


@pytest.mark.parametrize("bad", [
    {"text": ""}, {"text": "x" * 65},
    {"text": "x", "url": "http://a.b"}, {"text": "x", "web_app_url": "ftp://a.b"},
    {"text": "x", "callback_data": "no-colons"}, {"text": "x", "callback_data": "RUN:cancel:x"},
    {"text": "x", "callback_data": "run:cancel:" + "a" * 41},
])
def test_button_refuses_malformed_fields(bad):
    with pytest.raises(ValidationError):
        p.Button(**bad)


def test_callback_data_fits_telegrams_64_bytes_for_a_run_id():
    p.Button(text="x", callback_data=f"run:continue:{RUN}")           # 13 + 30 bytes
    assert len(f"run:continue:{RUN}".encode()) <= 64


def test_tg_send_text_buttons_and_track():
    p.TgSend(chat_id=1, text="hi")
    for bad_text in ("", "x" * 4097, "😀" * 2049):
        with pytest.raises(ValidationError):
            p.TgSend(chat_id=1, text=bad_text)
    p.TgSend(chat_id=1, text="😀" * 2048)                              # exactly 4096 units
    button = p.Button(text="x", callback_data="run:cancel:x")
    p.TgSend(chat_id=1, text="x", buttons=((button,) * 4,) * 8)
    with pytest.raises(ValidationError):
        p.TgSend(chat_id=1, text="x", buttons=((button,) * 5,))
    with pytest.raises(ValidationError):
        p.TgSend(chat_id=1, text="x", buttons=((button,),) * 9)


def test_track_never_names_progress_and_needs_its_id():
    with pytest.raises(ValidationError):
        p.Track(kind="progress", run_id=RUN)
    p.Track(kind="result", run_id=RUN)
    p.Track(kind="problem", run_id=RUN)
    p.Track(kind="gate", gate_id=GATE)
    p.Track(kind="question", batch_id="b1")
    p.Track(kind="notice")
    for bad in ({"kind": "result"}, {"kind": "problem"}, {"kind": "gate"}, {"kind": "question"}):
        with pytest.raises(ValidationError):
            p.Track(**bad)


def test_tg_target_is_one_of_its_two_forms():
    p.TgTarget(chat_id=1, message_id=2)
    p.TgTarget(kind="result", run_id=RUN)
    p.TgTarget(kind="gate", gate_id=GATE)
    p.TgTarget(kind="question", batch_id="b1")
    p.TgTarget(kind="notice")
    for bad in ({}, {"chat_id": 1}, {"message_id": 2}, {"chat_id": 1, "message_id": 2, "kind": "notice"},
                {"kind": "result"}, {"kind": "gate"}, {"kind": "question"}, {"kind": "progress", "run_id": RUN},
                {"chat_id": 1, "kind": "notice"}):
        with pytest.raises(ValidationError):
            p.TgTarget(**bad)


def test_tg_edit_text_is_bounded():
    p.TgEdit(target=p.TgTarget(chat_id=1, message_id=2), text="x")
    with pytest.raises(ValidationError):
        p.TgEdit(target=p.TgTarget(chat_id=1, message_id=2), text="")


def test_start_run_text_is_non_blank_and_bounded():
    assert p.StartRun(text="  a  ").text == "  a  "
    for bad in ("", "   \n", "x" * 4097):
        with pytest.raises(ValidationError):
            p.StartRun(text=bad)
    p.StartRun(text="x" * 4096, tier="T0", project_id="chat", reply_to=p.TgRef(chat_id=1, message_id=2))
    for bad in ({"tier": "T9"}, {"project_id": "Bad Id"}):
        with pytest.raises(ValidationError):
            p.StartRun(text="a", **bad)


def test_a_pin_rides_on_start_run_and_run_request_and_an_unpinned_one_dumps_as_before():
    """M7 §32.6: `cookbook` and `params` are left out of the dump at their defaults, so an unpinned payload is byte-equal."""
    plain_start = p.StartRun(text="go", project_id="chat")
    assert plain_start.model_dump(mode="json") == {"reply_to": None, "text": "go", "tier": None, "project_id": "chat",
                                                   "attachments": []}
    plain_request = p.RunRequest(text="go", actor="console:1")
    assert set(plain_request.model_dump(mode="json")) == {"text", "attachments", "files", "tier_forced", "reply_to", "actor",
                                                           "command_id"}
    start = p.StartRun(text="go", cookbook="stats.hypothesis_test", params={"alpha": 0.05})
    request = p.RunRequest(text="go", actor="console:1", cookbook="stats.hypothesis_test", params={"alpha": 0.05})
    for model in (start, request):
        dumped = model.model_dump(mode="json")
        assert (dumped["cookbook"], dumped["params"]) == ("stats.hypothesis_test", {"alpha": 0.05})
        assert type(model).model_validate(dumped) == model
    for bad in ({"cookbook": "Not An Id"}, {"params": {"Bad-Name": 1}}):
        with pytest.raises(ValidationError):
            p.StartRun(text="a", **bad)


def test_cancel_and_continue_defaults():
    assert p.Cancel().mode == "drain" and p.Cancel().run_ref is None
    assert p.Cancel(mode="now").mode == "now"
    with pytest.raises(ValidationError):
        p.Cancel(mode="later")
    assert p.Continue().run_ref is None
    with pytest.raises(ValidationError):
        p.Continue(unknown=1)                                          # extra="forbid"


def _ingest(**over):
    base = {"inbox_path": "2026-11-04/12_data.csv", "file_name": "data.csv", "size_bytes": 10, "sha256": SHA,
            "media_type": "text/csv", "tg_file_unique_id": "u1"}
    return p.Ingest(**{**base, **over})


def test_ingest_validators():
    assert _ingest().source == "telegram" and _ingest().caption == ""
    _ingest(size_bytes=0)
    _ingest(size_bytes=20 * 1024 * 1024)
    for bad in ({"size_bytes": 20 * 1024 * 1024 + 1}, {"size_bytes": -1}, {"sha256": "xyz"}, {"caption": "x" * 1025},
                {"inbox_path": "../x/12_a"}, {"inbox_path": "2026-11-04/12_a/b"}, {"inbox_path": "2026-11-04\\12_a"},
                {"inbox_path": "2026-11-04/a_12"}):
        with pytest.raises(ValidationError):
            _ingest(**bad)


GOLDEN = Path(__file__).resolve().parent.parent / "contracts" / "golden"
MTIME = 1_762_000_000_123_456_789


def _drop(**over):
    base = {"inbox_path": "drop/a.csv", "file_name": "a.csv", "size_bytes": 10, "sha256": SHA, "media_type": "text/csv",
            "source": "drop", "drop_mtime_ns": MTIME, "caption": "plot sales by month"}
    return p.Ingest(**{**base, **over})


def _golden(name):
    return json.loads((GOLDEN / name).read_text(encoding="utf-8"))


def test_a_telegram_ingest_built_as_the_gateway_builds_it_validates_unchanged_and_equals_the_golden():
    # handlers.py:298-301: Ingest(inbox_path, file_name, size_bytes, sha256, media_type, tg_file_unique_id, caption, reply_to)
    built = p.Ingest(inbox_path="2026-11-04/12_data.csv", file_name="data.csv", size_bytes=10, sha256=SHA, media_type="text/csv",
                     tg_file_unique_id="u1", caption="what is this", reply_to=p.TgRef(chat_id=5, message_id=12))
    golden = _golden("command_ingest_telegram.v1.json")
    assert built.model_dump(mode="json") == golden
    # a row the gateway wrote before Revision 8 has no drop_mtime_ns: it still validates, to the same model
    old = {k: v for k, v in golden.items() if k != "drop_mtime_ns"}
    assert p.Ingest.model_validate(old) == built


def test_the_drop_golden_validates_and_round_trips():
    golden = _golden("command_ingest_drop.v1.json")
    ingest = p.Ingest.model_validate(golden)
    assert ingest.source == "drop" and ingest.tg_file_unique_id is None and ingest.drop_mtime_ns is not None
    assert ingest.model_dump(mode="json") == golden


def test_a_drop_ingest_may_be_5_gib_and_a_telegram_one_may_not_pass_20_mib():
    assert _drop(size_bytes=5 * 1024**3).size_bytes == 5 * 1024**3
    _ingest(size_bytes=p.MAX_UPLOAD)
    with pytest.raises(ValidationError):
        _ingest(size_bytes=p.MAX_UPLOAD + 1)
    assert "maximum" not in p.Ingest.model_json_schema()["properties"]["size_bytes"]


@pytest.mark.parametrize("bad", [
    {"source": "telegram", "inbox_path": "drop/a.csv", "tg_file_unique_id": "u1", "drop_mtime_ns": None},   # telegram + drop path
    {"inbox_path": "2026-11-04/12_a"},                                  # drop + telegram path
    {"tg_file_unique_id": "u1"}, {"drop_mtime_ns": None}, {"caption": ""}, {"caption": "  \n\t "}, {"caption": "x" * 1025},
    {"drop_mtime_ns": -1}, {"source": "other"}])
def test_the_two_ingest_forms_are_told_apart(bad):
    with pytest.raises(ValidationError):
        _drop(**bad)


def test_a_telegram_ingest_refuses_a_drop_field():
    with pytest.raises(ValidationError):
        _ingest(drop_mtime_ns=MTIME)
    with pytest.raises(ValidationError):
        _ingest(tg_file_unique_id=None)


@pytest.mark.parametrize("path", [
    "drop/a.csv", "drop/drive/sales 2026.csv", "drop/" + "/".join("d" * 1 for _ in range(8)) + "/f.csv",      # eight directories
    "drop/данные.csv", "drop/a..b.csv", "drop/~$x.xlsx"])
def test_drop_path_accepts(path):
    assert re.fullmatch(p.DROP_PATH, path)
    _drop(inbox_path=path, file_name=path.rsplit("/", 1)[1])


@pytest.mark.parametrize("path", [
    "drop", "drop/", "drop/..", "drop/../x", "drop/./x", "drop/.hidden", "drop/a/.tmp.drivedownload/x", "drop/a\\b", "drop//a",
    "drop/a/", "drop/a\x00b", "drop/a\x01b", "drop/a\nb", "/drop/a", "xdrop/a",
    "drop/" + "/".join("d" * 1 for _ in range(9)) + "/f"])
def test_drop_path_refuses(path):
    assert not re.fullmatch(p.DROP_PATH, path)
    with pytest.raises(ValidationError):
        _drop(inbox_path=path)


def test_an_nfd_inbox_path_comes_back_nfc():
    ingest = _drop(inbox_path="drop/é.csv", file_name="é.csv")
    assert ingest.inbox_path == "drop/é.csv"


def test_drop_media_types():
    assert p.DROP_MEDIA_TYPES == {
        ".csv": "text/csv", ".tsv": "text/tab-separated-values",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".parquet": "application/vnd.apache.parquet", ".json": "application/json", ".txt": "text/plain",
        ".pdf": "application/pdf"}


# --- M7 §7.2, §12.2 (W0g): the upload form of Ingest and the console's three commands -----------------------------------------

UPLOAD = "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA/sales 2026.csv"


def _upload(**over):
    base = {"inbox_path": UPLOAD, "file_name": "sales 2026.csv", "size_bytes": 10, "sha256": SHA, "media_type": "text/csv",
            "source": "upload", "project_id": "churn", "caption": "plot sales by month"}
    return p.Ingest(**{**base, **over})


def test_an_upload_ingest_validates_with_its_path_and_project_and_an_empty_caption_too():
    ingest = _upload()
    assert (ingest.source, ingest.project_id, ingest.tg_file_unique_id, ingest.drop_mtime_ns) == ("upload", "churn", None, None)
    assert _upload(caption="").caption == ""                              # R4-4: telegram's rule, not drop's
    assert len(_upload(caption="x" * 1024).caption) == 1024
    assert _upload(size_bytes=5 * 1024**3).size_bytes == 5 * 1024**3      # the api's cap, not telegram's (§12.3)
    assert p.Ingest.model_validate(ingest.model_dump(mode="json")) == ingest


@pytest.mark.parametrize("bad", [
    {"project_id": None},                                                 # refused unset
    {"inbox_path": "drop/a.csv"}, {"inbox_path": "2026-11-04/12_a.csv"},   # a drop path, a telegram path
    {"tg_file_unique_id": "u1"}, {"drop_mtime_ns": MTIME}, {"caption": "x" * 1025}, {"project_id": "Bad Id"}])
def test_an_upload_ingest_refuses(bad):
    with pytest.raises(ValidationError):
        _upload(**bad)


def test_a_telegram_or_drop_ingest_refuses_a_project_id_and_keeps_it_none():
    assert _ingest().project_id is None and _drop().project_id is None
    with pytest.raises(ValidationError):
        _ingest(project_id="churn")
    with pytest.raises(ValidationError):
        _drop(project_id="churn")
    with pytest.raises(ValidationError):
        _ingest(inbox_path=UPLOAD)                                        # an upload path is no telegram path
    with pytest.raises(ValidationError):
        _drop(inbox_path=UPLOAD)                                          # nor a drop path


@pytest.mark.parametrize("path", [
    UPLOAD, "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA/a", "uploads/up_0123456789ABCDEFGHJKMNPQRS/данные.csv",
    "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA/a..b.csv", "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA/" + "n" * 255])
def test_upload_path_accepts(path):
    assert re.fullmatch(p.UPLOAD_PATH, path)
    _upload(inbox_path=path)


@pytest.mark.parametrize("path", [
    "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA", "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA/", "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA/.x",
    "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA/..", "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA/a/b",
    "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA/a\\b", "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA/a\x00b",
    "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA/a\nb", "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA/" + "n" * 256,
    "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAA/a", "uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAI/a",
    "uploads/up_01jaaaaaaaaaaaaaaaaaaaaaaa/a",
    "uploads/../up_01JAAAAAAAAAAAAAAAAAAAAAAA/a", "/uploads/up_01JAAAAAAAAAAAAAAAAAAAAAAA/a",
    "upload/up_01JAAAAAAAAAAAAAAAAAAAAAAA/a"])
def test_upload_path_refuses(path):
    assert not re.fullmatch(p.UPLOAD_PATH, path)
    with pytest.raises(ValidationError):
        _upload(inbox_path=path)


def test_set_setting_needs_expect_and_takes_it_null():
    assert p.SetSetting(key="budget.daily_usd", value=5, expect=None).expect is None            # S3-2: null = no stored value
    assert p.SetSetting(key="k", value={"a": [1, None]}, expect={"a": [2]}).expect == {"a": (2,)}
    assert p.SetSetting.model_validate({"key": "k", "value": None, "expect": None}).value is None
    for bad in ({"key": "k", "value": 1}, {"key": "k", "expect": None}, {"value": 1, "expect": None}):
        with pytest.raises(ValidationError):
            p.SetSetting.model_validate(bad)
    assert set(p.SetSetting.model_json_schema()["required"]) == {"key", "value", "expect"}


def test_set_project_needs_expect_and_takes_it_null():
    made = p.SetProject(project_id="churn", expect=None, title="Churn", goal="", data_policy="local_only")
    assert made.expect is None and p.SetProject(project_id="churn", expect="redacted").title is None
    assert set(p.SetProject.model_json_schema()["required"]) == {"project_id", "expect"}
    for bad in ({"project_id": "churn"}, {"expect": None}, {"project_id": "Bad Id", "expect": None},
                {"project_id": "churn", "expect": "open"}, {"project_id": "churn", "expect": None, "title": ""},
                {"project_id": "churn", "expect": None, "title": "t" * 121},
                {"project_id": "churn", "expect": None, "goal": "g" * 2001},
                {"project_id": "churn", "expect": None, "data_policy": "public"}):
        with pytest.raises(ValidationError):
            p.SetProject.model_validate(bad)


def test_send_artifact_takes_a_run_artifact_ref_only():
    ref = f"art://churn/{RUN}/s1/report"
    assert p.SendArtifact(ref=ref, reply_to=p.TgRef(chat_id=1, message_id=2)).ref == ref
    for bad in (f"art://churn/sha256/{SHA}", f"art://churn/{RUN}/s1", f"art://churn/{RUN}/a/b/report", f"art://churn/{RUN}/s1/Report",
                f"art://Churn/{RUN}/s1/report", f"art://churn/{RUN}/s1/report\n", f"x{ref}", ""):
        with pytest.raises(ValidationError):
            p.SendArtifact(ref=bad)
    with pytest.raises(ValidationError):
        p.SendArtifact()


def test_command_result_bounds():
    p.CommandResult(ok=True, code="applied", message="ok", run_id=RUN, candidates=(RUN,) * 5)
    for bad in ({"message": "x" * 501}, {"code": "other"}, {"run_id": "run_x"}, {"candidates": (RUN,) * 6},
                {"candidates": ("nope",)}):
        with pytest.raises(ValidationError):
            p.CommandResult(**{"ok": True, "code": "applied", "message": "m", **bad})


def test_run_request_actor():
    for actor in ("telegram:1", "console:2", "cli", "system"):
        assert p.RunRequest(text="t", actor=actor).actor == actor
    with pytest.raises(ValidationError):
        p.RunRequest(text="t", actor="telegram:abc")
    with pytest.raises(ValidationError):
        p.RunRequest(text="t", actor="agent:x")


def test_event_models():
    p.RunCreatedData(tier="T0", origin="telegram", project_id="chat", title="t", actor="telegram:1")
    with pytest.raises(ValidationError):
        p.RunCreatedData(tier="T0", origin="mars", project_id="chat", title="t", actor="telegram:1")
    p.RunStatusData(status="draining", reason="owner", mode="now", fork_of={"a": [1, {"b": None}]})
    with pytest.raises(ValidationError):
        p.RunStatusData(status="x", reason="r" * 501)


def test_probe_and_heartbeat_models():
    probe = p.ProbeResult(ok=True, ms=12, at="2026-11-04T00:00:00Z")
    with pytest.raises(ValidationError):
        p.ProbeResult(ok=True, at="x", detail="d" * 201)
    detail = p.HeartbeatDetail(version="0", pid=1, started_at="2026-11-04T00:00:00Z", probes={"noetrix": probe},
                               announced_down=("orchestrator",), counters={"outbox_sent": 3})
    assert p.HeartbeatDetail.model_validate(json.loads(detail.model_dump_json())) == detail
    assert p.HeartbeatDetail(version="0", pid=1, started_at="x").probes == {}


# --- pg: core.inbox_drop_used (0047, Revision 8) ----------------------------------------------------------------------------


def test_the_inbox_drop_used_view_lists_non_rejected_drop_commands_only_and_hides_the_payload_from_the_gateway(pg_dsn):
    import psycopg
    from psycopg import errors
    from psycopg.types.json import Jsonb

    def payload(path, source, mtime):
        return {"inbox_path": path, "size_bytes": 10, "source": source, "drop_mtime_ns": mtime}

    with psycopg.connect(pg_dsn, autocommit=True) as admin:
        for n, status in enumerate(("new", "taken", "done", "rejected")):
            admin.execute("INSERT INTO core.commands (kind, payload, actor, status) VALUES ('ingest', %s, 'telegram:1', %s)",
                          (Jsonb(payload(f"drop/{status}.csv", "drop", 100 + n)), status))
        admin.execute("INSERT INTO core.commands (kind, payload, actor) VALUES ('ingest', %s, 'telegram:1')",
                      (Jsonb({"inbox_path": "2026-11-04/12_a.csv", "size_bytes": 10, "source": "telegram"}),))
        admin.execute("INSERT INTO core.commands (kind, payload, actor) VALUES ('ingest', %s, 'telegram:1')",
                      (Jsonb({"inbox_path": "2026-11-04/13_a.csv", "size_bytes": 10}),))        # a pre-Revision 8 row: no source
        with psycopg.connect(pg_dsn, autocommit=True) as gateway:
            gateway.execute("SET ROLE dsa_gateway")
            rows = gateway.execute(
                "SELECT inbox_path, size_bytes, mtime_ns FROM core.inbox_drop_used ORDER BY inbox_path").fetchall()
            assert rows == [("drop/done.csv", 10, 102), ("drop/new.csv", 10, 100), ("drop/taken.csv", 10, 101)]
            with pytest.raises(errors.InsufficientPrivilege):
                gateway.execute("SELECT payload FROM core.commands")
