"""Attachments saved to the inbox (docs/contracts/M2a.md §9.6, `ds_agents.gateway.inbox`)."""
import hashlib
import io
import os
import re
import subprocess
import tracemalloc
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from ds_agents.artifacts.cas import UnsafeSource
from ds_agents.gateway import inbox
from ds_agents.gateway.inbox import (
    DropChanged,
    DropFile,
    DropScan,
    InboxConflict,
    drop_ref,
    fmt_bytes,
    hash_drop,
    recheck_drop,
    render_inbox,
    safe_name,
    save_attachment,
    scan_drop,
)
from ds_agents.payloads import DROP_PATH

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


@pytest.mark.parametrize("raw", ["表" * 251 + ".csv", "表" * 300 + ".表格表格", "𠀀" * 300 + ".csv", "é" * 119 + "表" * 5])
def test_a_long_multibyte_name_fits_linux_name_max_in_bytes_with_the_inbox_prefix(raw):
    out = safe_name(raw)                                   # Linux counts NAME_MAX (255) in bytes, NTFS in UTF-16 units
    assert len(f"{2**64 - 1}_{out}".encode()) <= 255 and len(out) <= 120
    assert out == unicodedata.normalize("NFC", out) and raw.startswith(out.rsplit(".", 1)[0])   # a whole-character prefix
    assert "." not in raw or out.endswith(raw[raw.rfind("."):])                                 # the extension is kept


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


def test_fmt_bytes_reaches_gigabytes():
    assert fmt_bytes(4 * 1024**3) == "4.0 GB" and fmt_bytes(1024**3 - 1) == "1024.0 MB"


# --- drop files (M4b §8.1) --------------------------------------------------------------------------------------------------

NOON = int(datetime(2026, 11, 4, 12, 0, tzinfo=UTC).timestamp()) * 10**9
CAP = 1_000_000


def put(inbox_dir, rel, data=b"a,b\n1,2\n", mtime_ns=NOON):
    path = inbox_dir / "drop" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


def listed(scan):
    return [f.inbox_path for f in scan.files]


class FakeEntry:
    """An `os.DirEntry` stand-in: `kind` is file, dir, symlink_file, symlink_dir, junction, fifo or device."""

    def __init__(self, parent, name, kind="file", size=10, mtime_ns=NOON):
        self.name, self.path, self.kind, self.size, self.mtime_ns = name, str(Path(parent) / name), kind, size, mtime_ns

    def is_symlink(self):
        return self.kind.startswith("symlink")

    def is_junction(self):
        return self.kind == "junction"

    def is_dir(self, *, follow_symlinks=True):
        return self.kind == "dir" or (follow_symlinks and self.kind in ("symlink_dir", "junction"))

    def is_file(self, *, follow_symlinks=True):
        return self.kind == "file" or (follow_symlinks and self.kind == "symlink_file")

    def stat(self, *, follow_symlinks=True):
        return SimpleNamespace(st_size=self.size, st_mtime_ns=self.mtime_ns)


@dataclass
class FailAfter:
    entries: list
    after: int
    error: BaseException


class FakeFs:
    """A fake `os.scandir` over `{directory: [entries]}`; a value that is an exception is raised when the directory is opened,
    and a `FailAfter` raises after n entries. `pulled` counts the entries the scan took."""

    def __init__(self, tree, devices=None):
        self.tree = {str(Path(k)): v for k, v in tree.items()}
        self.devices, self.pulled, self.opened = devices or {}, 0, []

    def install(self, monkeypatch):
        monkeypatch.setattr(inbox.os, "scandir", self.scandir)
        monkeypatch.setattr(inbox, "_st_dev", lambda path: self.devices.get(str(Path(path)), 1))

    def scandir(self, path):
        self.opened.append(str(Path(path)))
        entries = self.tree[str(Path(path))]
        fs = self

        class Listing:
            def __enter__(self):
                if isinstance(entries, BaseException):
                    raise entries
                return self

            def __exit__(self, *_):
                return False

            def __iter__(self):
                items = entries.entries if isinstance(entries, FailAfter) else entries
                for n, entry in enumerate(items):
                    if isinstance(entries, FailAfter) and n == entries.after:
                        raise entries.error
                    fs.pulled += 1
                    yield entry

        return Listing()


def test_drop_ref_is_the_first_six_hex_digits_of_the_sha256_of_path_size_and_mtime():
    want = hashlib.sha256(b"drop/a.csv\x0010\x00123").hexdigest()[:6]
    assert drop_ref("drop/a.csv", 10, 123) == want and re.fullmatch(r"[0-9a-f]{6}", want)
    assert len({drop_ref("drop/a.csv", 10, 123), drop_ref("drop/a.csv", 11, 123), drop_ref("drop/a.csv", 10, 124),
                drop_ref("drop/b.csv", 10, 123)}) == 4


def test_a_scan_lists_candidates_newest_first_then_by_path_with_posix_nfc_paths_and_their_refs(tmp_path):
    put(tmp_path, "b.csv", b"1234", NOON)
    put(tmp_path, "a.csv", b"12", NOON)
    put(tmp_path, "local/old.xlsx", b"123", NOON - 10**9)
    put(tmp_path, "drive/sales 2026.csv", b"1", NOON + 10**9)
    put(tmp_path, "данные.csv", b"1", NOON - 2 * 10**9)
    scan = scan_drop(tmp_path, max_bytes=CAP)
    assert listed(scan) == ["drop/drive/sales 2026.csv", "drop/a.csv", "drop/b.csv", "drop/local/old.xlsx", "drop/данные.csv"]
    assert scan.skipped == {} and scan.folder_exists
    first = scan.files[0]
    assert first == DropFile("drop/drive/sales 2026.csv", 1, NOON + 10**9, drop_ref("drop/drive/sales 2026.csv", 1, NOON + 10**9))
    assert all("\\" not in f.inbox_path and f.size_bytes > 0 for f in scan.files)


def test_a_missing_drop_folder_is_reported_and_never_created(tmp_path):
    scan = scan_drop(tmp_path, max_bytes=CAP)
    assert scan == DropScan((), {}, folder_exists=False) and not (tmp_path / "drop").exists()


def test_names_that_are_temporary_hidden_empty_or_not_nfc_are_counted_by_reason_and_never_listed(tmp_path):
    put(tmp_path, "ok.csv")
    for name in ("x.tmp", "~$x.xlsx", "x.partial", "x.crdownload", "Y.PART", "z.download", "desktop.ini", "Thumbs.db"):
        put(tmp_path, name)
    put(tmp_path, ".hidden.csv")
    put(tmp_path, ".tmp.drivedownload/a.csv")
    put(tmp_path, ".part-123")
    put(tmp_path, "empty.csv", b"")
    put(tmp_path, unicodedata.normalize("NFD", "résumé.csv"))
    scan = scan_drop(tmp_path, max_bytes=CAP)
    assert listed(scan) == ["drop/ok.csv"]
    assert scan.skipped == {"temporary": 8, "hidden": 3, "empty": 1, "name": 1}         # the hidden folder counts once, unentered


def test_a_file_of_exactly_the_cap_is_listed_and_one_byte_more_is_too_large(tmp_path):
    put(tmp_path, "exact.csv", b"x" * 1000)
    put(tmp_path, "over.csv", b"x" * 1001)
    scan = scan_drop(tmp_path, max_bytes=1000)
    assert listed(scan) == ["drop/exact.csv"] and scan.skipped == {"too_large": 1}


def test_a_directory_ten_deep_is_too_deep_and_eight_deep_is_listed(tmp_path):
    eight = "/".join(f"d{i}" for i in range(8))
    put(tmp_path, f"{eight}/at8.csv")
    put(tmp_path, f"{eight}/d8/never.csv")                                              # nine directories
    put(tmp_path, "/".join(f"e{i}" for i in range(10)) + "/ten.csv")
    scan = scan_drop(tmp_path, max_bytes=CAP)
    assert listed(scan) == [f"drop/{eight}/at8.csv"] and scan.skipped == {"too_deep": 2}


def test_a_planted_symlink_to_a_file_and_to_a_directory_is_a_link_and_never_listed_or_opened(tmp_path, monkeypatch):
    drop = tmp_path / "drop"
    fs = FakeFs({drop: [FakeEntry(drop, "l.csv", "symlink_file"), FakeEntry(drop, "ld", "symlink_dir"),
                        FakeEntry(drop, "j", "junction"), FakeEntry(drop, "real.csv")]})
    fs.install(monkeypatch)

    def refuse(*_args):
        raise AssertionError("a link was opened")

    monkeypatch.setattr(inbox, "open_source", refuse)
    scan = scan_drop(tmp_path, max_bytes=CAP)
    assert listed(scan) == ["drop/real.csv"] and scan.skipped == {"link": 3}
    assert fs.opened == [str(drop)]                                                      # the linked directories were not entered


@pytest.mark.skipif(os.name != "nt", reason="a directory junction exists on an NTFS host")
def test_a_real_directory_junction_to_a_folder_outside_drop_is_a_link(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.csv").write_bytes(b"not for the bot")
    (tmp_path / "drop").mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "drop" / "j"), str(outside)], check=True, capture_output=True)
    put(tmp_path, "real.csv")
    scan = scan_drop(tmp_path, max_bytes=CAP)
    assert listed(scan) == ["drop/real.csv"] and scan.skipped == {"link": 1}


@pytest.mark.skipif(os.name != "nt", reason="a directory junction exists on an NTFS host")
def test_a_drop_folder_that_is_itself_a_junction_lists_nothing(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "elsewhere.csv").write_bytes(b"not drop")
    inbox_dir = tmp_path / "inbox"
    inbox_dir.mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(inbox_dir / "drop"), str(outside)], check=True, capture_output=True)
    scan = scan_drop(inbox_dir, max_bytes=CAP)
    assert scan.files == () and scan.skipped == {"link": 1}


def test_a_drop_folder_that_is_a_link_lists_nothing(tmp_path, monkeypatch):
    (tmp_path / "drop").mkdir()
    (tmp_path / "drop" / "a.csv").write_bytes(b"x")
    monkeypatch.setattr(os.path, "isjunction", lambda p: Path(p) == tmp_path / "drop", raising=False)
    scan = scan_drop(tmp_path, max_bytes=CAP)
    assert scan.files == () and scan.skipped == {"link": 1}


def test_a_fifo_and_a_device_entry_are_special_and_never_listed(tmp_path, monkeypatch):
    drop = tmp_path / "drop"
    entries = [FakeEntry(drop, "pipe", "fifo"), FakeEntry(drop, "tty", "device"), FakeEntry(drop, "a.csv")]
    FakeFs({drop: entries}).install(monkeypatch)
    scan = scan_drop(tmp_path, max_bytes=CAP)
    assert listed(scan) == ["drop/a.csv"] and scan.skipped == {"special": 2}


def test_a_directory_on_another_device_is_other_device_and_is_not_entered(tmp_path, monkeypatch):
    drop, mount = tmp_path / "drop", tmp_path / "drop" / "mnt"
    fs = FakeFs({drop: [FakeEntry(drop, "mnt", "dir"), FakeEntry(drop, "same", "dir")], mount: [FakeEntry(mount, "x.csv")],
                 drop / "same": [FakeEntry(drop / "same", "y.csv")]}, devices={str(drop): 1, str(mount): 2})
    fs.install(monkeypatch)
    scan = scan_drop(tmp_path, max_bytes=CAP)
    assert listed(scan) == ["drop/same/y.csv"] and scan.skipped == {"other_device": 1} and str(mount) not in fs.opened


def test_the_scan_stops_after_the_limit_with_truncated_and_visits_at_most_one_more_entry(tmp_path, monkeypatch):
    monkeypatch.setattr(inbox, "DROP_SCAN_MAX", 5)
    drop = tmp_path / "drop"
    exact = FakeFs({drop: [FakeEntry(drop, f"f{i}.csv") for i in range(5)]})
    exact.install(monkeypatch)
    assert scan_drop(tmp_path, max_bytes=CAP).skipped == {} and exact.pulled == 5       # exactly the limit: nothing is cut
    many = FakeFs({drop: [FakeEntry(drop, f"f{i}.csv") for i in range(50)]})
    many.install(monkeypatch)
    scan = scan_drop(tmp_path, max_bytes=CAP)
    assert scan.skipped == {"truncated": 1} and len(scan.files) == 5 and many.pulled == 6      # DROP_SCAN_MAX + 1 visits


def test_the_real_limit_is_2000_entries():
    assert (inbox.DROP_SCAN_MAX, inbox.DROP_LIST_MAX, inbox.DROP_MAX_DEPTH) == (2000, 20, 8)


def test_an_unlistable_directory_is_unreadable_and_none_of_its_files_are_listed(tmp_path, monkeypatch):
    drop, locked, broken = tmp_path / "drop", tmp_path / "drop" / "locked", tmp_path / "drop" / "broken"
    # `broken` lists one file and then fails: that file is not listed either (fail closed)
    FakeFs({drop: [FakeEntry(drop, "locked", "dir"), FakeEntry(drop, "broken", "dir"), FakeEntry(drop, "ok.csv")],
            locked: PermissionError("denied"),
            broken: FailAfter([FakeEntry(broken, "half.csv"), FakeEntry(broken, "more.csv")], 1, OSError("input/output error"))}
           ).install(monkeypatch)
    scan = scan_drop(tmp_path, max_bytes=CAP)
    assert listed(scan) == ["drop/ok.csv"] and scan.skipped == {"unreadable": 2}


def test_a_path_longer_than_an_ingest_accepts_or_with_a_negative_mtime_is_name_and_never_listed():
    from collections import Counter
    from types import SimpleNamespace

    from ds_agents.gateway import inbox as inbox_module
    long_path = "drop/" + "/".join("d" * 200 for _ in range(6)) + "/f.csv"
    assert len(long_path) > 1024 and inbox_module._bad_name("f.csv", long_path)
    assert not inbox_module._bad_name("f.csv", "drop/f.csv")

    def entry(mtime_ns):
        return SimpleNamespace(name="f.csv", path="x", is_symlink=lambda: False, is_junction=lambda: False,
                               is_dir=lambda follow_symlinks: False, is_file=lambda follow_symlinks: True,
                               stat=lambda follow_symlinks: SimpleNamespace(st_size=5, st_mtime_ns=mtime_ns))
    for mtime, listed in ((-1, 0), (1, 1)):
        found, local = [], Counter()
        inbox_module._classify(entry(mtime), "drop", 0, 0, 100, found, [], local)
        assert (len(found), local["name"]) == (listed, 1 - listed)


def test_surrogate_escaped_overlong_and_not_nfc_names_are_name_and_never_listed(tmp_path, monkeypatch):
    drop = tmp_path / "drop"
    FakeFs({drop: [FakeEntry(drop, "bad\udcff.csv"), FakeEntry(drop, "x" * 256), FakeEntry(drop, "x" * 255),
                   FakeEntry(drop, unicodedata.normalize("NFD", "é.csv")),
                   FakeEntry(drop, "line\nbreak.csv")]}).install(monkeypatch)
    scan = scan_drop(tmp_path, max_bytes=CAP)
    assert listed(scan) == ["drop/" + "x" * 255] and scan.skipped == {"name": 4}


def test_every_listed_path_fullmatches_drop_path(tmp_path):
    put(tmp_path, "a..b.csv")
    put(tmp_path, "tilde~name.csv")
    put(tmp_path, "sub dir/with space.csv")
    files = scan_drop(tmp_path, max_bytes=CAP).files
    assert len(files) == 3 and all(re.fullmatch(DROP_PATH, f.inbox_path) for f in files)


def test_recheck_marks_a_file_that_grew_was_rewritten_or_vanished_as_arriving(tmp_path):
    grew, rewritten = put(tmp_path, "grew.csv", b"a" * 10), put(tmp_path, "rewritten.csv", b"b" * 10)
    gone, steady = put(tmp_path, "gone.csv"), put(tmp_path, "steady.csv")
    scan = scan_drop(tmp_path, max_bytes=CAP)
    with open(grew, "ab") as f:
        f.write(b"more")
    rewritten.write_bytes(b"B" * 10)
    os.utime(rewritten, ns=(NOON + 10**9, NOON + 10**9))
    gone.unlink()
    ready, arriving = recheck_drop(tmp_path, scan.files)
    assert [f.inbox_path for f in ready] == [f"drop/{steady.name}"] and arriving == 3


def test_hash_drop_returns_the_sha256_and_size_of_the_file(tmp_path):
    data = bytes(range(256)) * 1000
    put(tmp_path, "a.csv", data)
    (f,) = scan_drop(tmp_path, max_bytes=CAP).files
    assert hash_drop(tmp_path, f) == (hashlib.sha256(data).hexdigest(), len(data))


def test_hash_drop_refuses_a_file_whose_size_or_mtime_differs_from_its_ref(tmp_path):
    path = put(tmp_path, "a.csv", b"x" * 10)
    (f,) = scan_drop(tmp_path, max_bytes=CAP).files
    path.write_bytes(b"y" * 10)
    os.utime(path, ns=(NOON + 10**9, NOON + 10**9))
    with pytest.raises(DropChanged):
        hash_drop(tmp_path, f)
    path.write_bytes(b"y" * 11)
    os.utime(path, ns=(NOON, NOON))
    with pytest.raises(DropChanged):
        hash_drop(tmp_path, f)


def test_hash_drop_refuses_a_file_that_changes_while_it_is_hashed(tmp_path, monkeypatch):
    path = put(tmp_path, "a.csv", b"x" * 100)
    (f,) = scan_drop(tmp_path, max_bytes=CAP).files
    real = inbox.hash_stream

    def tamper(source):
        digest = real(source)
        os.utime(path, ns=(NOON + 7 * 10**9, NOON + 7 * 10**9))                         # same size, a new mtime
        return digest

    monkeypatch.setattr(inbox, "hash_stream", tamper)
    with pytest.raises(DropChanged):
        hash_drop(tmp_path, f)


def test_hash_drop_requires_the_real_path_to_lie_under_the_drop_folder(tmp_path):
    put(tmp_path, "a.csv", b"x" * 10)
    outside = tmp_path / "x.csv"
    outside.write_bytes(b"y" * 10)
    os.utime(outside, ns=(NOON, NOON))
    with pytest.raises(DropChanged, match="not inside"):
        hash_drop(tmp_path, DropFile("drop/../x.csv", 10, NOON, drop_ref("drop/../x.csv", 10, NOON)))


@pytest.mark.skipif(os.name != "nt", reason="a directory junction exists on an NTFS host")
def test_hash_drop_opens_through_open_source_so_a_junction_in_the_path_is_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.csv").write_bytes(b"x" * 10)
    os.utime(outside / "secret.csv", ns=(NOON, NOON))
    (tmp_path / "drop").mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "drop" / "j"), str(outside)], check=True, capture_output=True)
    with pytest.raises(UnsafeSource):
        hash_drop(tmp_path, DropFile("drop/j/secret.csv", 10, NOON, drop_ref("drop/j/secret.csv", 10, NOON)))


class ZeroReader(io.RawIOBase):
    """A binary reader that yields `total` zero bytes without ever holding them (`readinto`, as `hashlib.file_digest` uses)."""

    def __init__(self, total):
        super().__init__()
        self.total, self.pos, self._zeros = total, 0, bytes(1 << 20)

    def readable(self):
        return True

    def readinto(self, buffer):
        n = min(len(buffer), self.total - self.pos, len(self._zeros))
        buffer[:n] = self._zeros[:n]
        self.pos += n
        return n

    def tell(self):
        return self.pos


def test_hashing_a_2_gib_stream_takes_the_sha256_of_its_bytes_with_a_peak_below_64_mib(tmp_path, monkeypatch):
    size = 2 * 1024**3
    reader = ZeroReader(size)
    monkeypatch.setattr(inbox, "open_source", lambda path: reader)
    monkeypatch.setattr(inbox, "_fstat", lambda source: SimpleNamespace(st_size=size, st_mtime_ns=NOON))
    f = DropFile("drop/big.bin", size, NOON, drop_ref("drop/big.bin", size, NOON))
    expected = hashlib.sha256()
    chunk = bytes(1 << 20)
    for _ in range(size >> 20):
        expected.update(chunk)
    tracemalloc.start()
    try:
        assert hash_drop(tmp_path, f) == (expected.hexdigest(), size)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 64 * 1024 * 1024


def test_the_card_text_for_each_state():
    files = [DropFile("drop/a.csv", 1024, NOON, "aaaaaa"), DropFile("drop/" + "n" * 80 + ".csv", 5, NOON - 60 * 10**9, "bbbbbb")]
    text = render_inbox(files, {"arriving": 1, "used": 2, "too_large": 3, "hidden": 1, "temporary": 1, "empty": 4, "link": 1,
                                "special": 1, "other_device": 1, "too_deep": 1, "unreadable": 1, "name": 1, "truncated": 1},
                        max_bytes=4 * 1024**3)
    assert text.splitlines() == [
        "📂 workspace\\inbox\\drop: 2 file(s) ready",
        "1. aaaaaa  a.csv  1.0 KB  2026-11-04 12:00 UTC",
        "2. bbbbbb  " + "n" * 59 + "…  5 B  2026-11-04 11:59 UTC",
        "To use one: /inbox use <ref> <what to do with it>",
        "Not listed: 1 still arriving, 2 already used, 3 over the 4.0 GB cap, 2 temporary or hidden, 4 empty, "
        "2 links or special files, 2 on another drive or too deep, 2 unreadable or badly named, "
        "scan stopped after 2000 entries"]
    assert render_inbox([], {}, max_bytes=1) == ("📂 workspace\\inbox\\drop has no file ready. Put one there with LocalSend or a "
                                                 "Google Drive for desktop folder, then send /inbox.")
    assert render_inbox([], {}, max_bytes=1, folder_exists=False) == "Create the folder workspace\\inbox\\drop on the PC first."
    assert render_inbox([], {"truncated": 1}, max_bytes=1).splitlines()[-1] == "Not listed: scan stopped after 2000 entries"
