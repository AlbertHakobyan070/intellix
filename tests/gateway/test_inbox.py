"""Attachments saved to the inbox (docs/contracts/M2a.md §9.6, `ds_agents.gateway.inbox`)."""
import hashlib
import os
import unicodedata
from datetime import UTC, datetime, timedelta, timezone

import pytest

from ds_agents.gateway import inbox
from ds_agents.gateway.inbox import InboxConflict, fmt_bytes, safe_name, save_attachment

WHEN = datetime(2026, 11, 4, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize("raw,want", [
    ("data.csv", "data.csv"),
    ("../../etc/passwd", "passwd"),
    ("..\\..\\Windows\\system32\\evil.dll", "evil.dll"),
    ("C:\\Users\\a\\b.csv", "b.csv"),
    ("/abs/path/report.pdf", "report.pdf"),
    ("dir/", "file"),
    ("a?b*c|d<e>f\"g.txt", "a_b_c_d_e_f_g.txt"),
    ("a???b.txt", "a_b.txt"),
    ("my file (1).csv", "my file _1_.csv"),
    ("  .hidden", "hidden"),
    ("name. ", "name"),
    ("...", "file"),
    ("", "file"),
    ("   ", "file"),
    ("Տվյալներ_2026.csv", "Տվյալներ_2026.csv"),
    ("résumé.pdf", "résumé.pdf"),
    ("📊.csv", "_.csv"),
    ("a\x00b.txt", "a_b.txt"),
    ("a\nb.txt", "a_b.txt"),
])
def test_safe_name_cases(raw, want):
    assert safe_name(raw) == want


def test_safe_name_is_nfc():
    decomposed = unicodedata.normalize("NFD", "résumé.pdf")
    assert decomposed != "résumé.pdf" and safe_name(decomposed) == "résumé.pdf"


@pytest.mark.parametrize("raw", ["CON", "con.txt", "PRN.csv", "Aux", "NUL.tar.gz", "COM1", "com9.log", "LPT1.txt", "lpt9", "CON ",
                                 "aux."])
def test_windows_reserved_names_get_a_leading_underscore(raw):
    out = safe_name(raw)
    assert out.startswith("_") and out[1:].lower().startswith(raw.strip(" .").split(".")[0].lower())


@pytest.mark.parametrize("raw", ["console.txt", "com10.csv", "lpt.txt", "nullable", "CON1.txt", "auxiliary.md"])
def test_names_that_only_start_like_a_reserved_one_are_kept(raw):
    assert safe_name(raw) == raw


def test_a_long_name_is_cut_to_120_characters_keeping_its_extension():
    out = safe_name("x" * 300 + ".csv")
    assert len(out) == 120 and out.endswith(".csv")
    out = safe_name("Հ" * 300 + ".parquet")
    assert len(out) == 120 and out.endswith(".parquet")


def test_a_very_long_extension_is_not_kept():
    out = safe_name("name." + "e" * 200)
    assert len(out) <= 120
    assert safe_name("x" * 100 + "." + "e" * 16) == "x" * 100 + "." + "e" * 16          # 117 characters, untouched


def test_a_cut_never_leaves_a_trailing_dot_or_space():
    out = safe_name("a" * 115 + " . ." + "z" * 30 + ".txt")
    assert len(out) <= 120 and not out.endswith((" ", "."))


def test_fmt_bytes():
    assert fmt_bytes(0) == "0 B"
    assert fmt_bytes(512) == "512 B"
    assert fmt_bytes(2048) == "2.0 KB"
    assert fmt_bytes(1024 * 1024) == "1.0 MB"
    assert fmt_bytes(25 * 1024 * 1024) == "25.0 MB"
    assert inbox.MAX_DOWNLOAD == 20 * 1024 * 1024


def test_save_writes_atomically_under_the_utc_date(tmp_path):
    data = b"a,b\n1,2\n"
    saved = save_attachment(tmp_path, sent_at=WHEN, message_id=12, name="data.csv", data=data)
    assert saved.inbox_path == "2026-11-04/12_data.csv"
    assert saved.path == tmp_path / "2026-11-04" / "12_data.csv" and saved.path.read_bytes() == data
    assert saved.sha256 == hashlib.sha256(data).hexdigest() and saved.size_bytes == len(data)
    assert [p.name for p in saved.path.parent.iterdir()] == ["12_data.csv"]             # no .part left


def test_the_date_folder_is_the_messages_utc_date(tmp_path):
    late = datetime(2026, 11, 4, 23, 30, tzinfo=timezone(timedelta(hours=-3)))          # 02:30 UTC on the 5th
    assert save_attachment(tmp_path, sent_at=late, message_id=1, name="a.txt", data=b"x").inbox_path == "2026-11-05/1_a.txt"
    early = datetime(2026, 11, 5, 1, 0, tzinfo=timezone(timedelta(hours=5)))            # 20:00 UTC on the 4th
    assert save_attachment(tmp_path, sent_at=early, message_id=2, name="a.txt", data=b"x").inbox_path == "2026-11-04/2_a.txt"


def test_a_naive_datetime_is_refused(tmp_path):
    with pytest.raises(ValueError):
        save_attachment(tmp_path, sent_at=datetime(2026, 11, 4, 12, 0), message_id=1, name="a", data=b"x")


def test_a_hostile_name_stays_inside_the_inbox(tmp_path):
    saved = save_attachment(tmp_path, sent_at=WHEN, message_id=7, name="../../../escape.txt", data=b"x")
    assert saved.path.parent == tmp_path / "2026-11-04" and saved.inbox_path == "2026-11-04/7_escape.txt"
    assert not (tmp_path.parent / "escape.txt").exists()


def test_the_same_file_again_is_kept_and_not_rewritten(tmp_path):
    first = save_attachment(tmp_path, sent_at=WHEN, message_id=12, name="data.csv", data=b"same")
    os.utime(first.path, (1_000_000, 1_000_000))
    again = save_attachment(tmp_path, sent_at=WHEN, message_id=12, name="data.csv", data=b"same")
    assert again == first and first.path.stat().st_mtime == 1_000_000


def test_a_different_file_under_the_same_name_is_a_conflict_and_changes_nothing(tmp_path):
    first = save_attachment(tmp_path, sent_at=WHEN, message_id=12, name="data.csv", data=b"one")
    with pytest.raises(InboxConflict):
        save_attachment(tmp_path, sent_at=WHEN, message_id=12, name="data.csv", data=b"two")
    assert first.path.read_bytes() == b"one" and [p.name for p in first.path.parent.iterdir()] == ["12_data.csv"]


def test_a_failed_replace_leaves_no_partial_file(tmp_path, monkeypatch):
    def fail(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        save_attachment(tmp_path, sent_at=WHEN, message_id=3, name="a.txt", data=b"x")
    assert list((tmp_path / "2026-11-04").iterdir()) == []
