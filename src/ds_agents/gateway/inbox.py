"""Attachments saved to the inbox (docs/contracts/M2a.md §9.6; M2a-D9) and the hand-dropped files of /inbox (M4b §8.1).

Contract:
- `save_attachment` writes `inbox/<yyyy-mm-dd>/.part-<message_id>` (the date is the message's own, in UTC), fsyncs it and
  `os.replace`s it to `inbox/<yyyy-mm-dd>/<message_id>_<safe_name>`. A final file with the same sha256 is kept (a redelivered
  update saves nothing twice); a different one raises `InboxConflict`. A failed write leaves no `.part` file behind.
- `safe_name` makes a Telegram file name safe on Windows and POSIX: NFC, last path component only (`/` and `\\`), every
  character that is not a Unicode letter or digit, ".", "-", "_" or a space becomes "_" (runs of "_" collapse), leading and
  trailing dots and spaces go, Windows reserved device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9, with or without an extension)
  get a leading "_", at most 120 characters and 234 UTF-8 bytes (Linux's 255-byte NAME_MAX less the inbox's "<message_id>_"
  prefix; the cut falls on a character boundary) keeping an extension of at most 16, and an empty result is "file".
- Pure of Telegram: the handler downloads the bytes and passes them in.
- Drop files (M4b Revision 8, §8.1): `scan_drop` walks `inbox/drop` once with `os.scandir`, never following a link or a junction,
  and returns the candidates (newest first) with a count per reason for every entry it did not list, never a file name;
  `recheck_drop` is the second read after the settle wait; `hash_drop` streams a file through `artifacts.cas.open_source` and
  `hash_stream` and refuses one that changed or lies outside `drop`; `render_inbox` is the card's text. A file is named by
  `drop_ref`, six hex digits that bind its path, size and mtime, so a file that changed no longer matches its ref.
"""
from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from ds_agents.artifacts.cas import hash_stream, open_source
from ds_agents.payloads import DROP_PATH, cut_chars

__all__ = ["DROP_LIST_MAX", "DROP_MAX_DEPTH", "DROP_SCAN_MAX", "DROP_TEMP", "MAX_DOWNLOAD", "DropChanged", "DropFile", "DropScan",
           "InboxConflict", "Saved", "drop_ref", "fmt_bytes", "hash_drop", "recheck_drop", "render_inbox", "safe_name",
           "save_attachment", "scan_drop"]

MAX_DOWNLOAD = 20 * 1024 * 1024               # the Bot API's getFile limit
_NAME_MAX = 120
_NAME_MAX_BYTES = 255 - len(f"{2**64 - 1}_")   # Linux counts NAME_MAX (255) in bytes; save_attachment prefixes "<message_id>_"
_EXT_MAX = 16
_RESERVED = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])")

DROP_MAX_DEPTH = 8          # directories below drop/ (DROP_PATH allows 9 components)
DROP_SCAN_MAX = 2000        # entries one scan visits; past it the scan stops and the card says so
DROP_LIST_MAX = 20          # files on the card, newest first
DROP_TEMP = re.compile(r"(?i)^(?:~\$.*|.*\.(?:tmp|temp|part|partial|crdownload|download)|desktop\.ini|thumbs\.db)$")
_FILE_NAME_MAX = 255
_PATH_MAX = 1024            # Ingest.inbox_path's max_length: a longer path could be listed but never ingested


class InboxConflict(Exception):
    """A different file is already saved under this name."""


class DropChanged(Exception):
    """A drop file's size or mtime is not what its ref was made from, or it is not under `drop`."""


@dataclass(frozen=True)
class Saved:
    inbox_path: str                           # "<yyyy-mm-dd>/<message_id>_<safe_name>", POSIX, relative to the inbox
    path: Path
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class DropFile:
    inbox_path: str         # "drop/<relative path>", POSIX, NFC, fullmatches DROP_PATH
    size_bytes: int
    mtime_ns: int
    ref: str                # drop_ref(inbox_path, size_bytes, mtime_ns)


@dataclass(frozen=True)
class DropScan:
    files: tuple[DropFile, ...]          # candidates, newest mtime first, then by inbox_path
    skipped: Mapping[str, int]           # reason -> count; never a file's name
    folder_exists: bool = True           # False: there is no `drop` folder (the gateway never creates it)


def fmt_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024**3:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{n / 1024**3:.1f} GB"


def _keep(char: str) -> bool:
    if char in ".-_ ":
        return True
    category = unicodedata.category(char)
    return category.startswith("L") or category == "Nd"


def safe_name(name: str) -> str:
    name = unicodedata.normalize("NFC", name)
    name = re.split(r"[/\\]", name)[-1]
    name = re.sub(r"_+", "_", "".join(c if _keep(c) else "_" for c in name))
    name = name.strip(". ")
    if _RESERVED.fullmatch(name.split(".", 1)[0].rstrip(" ")):
        name = "_" + name
    if len(name) > _NAME_MAX or len(name.encode()) > _NAME_MAX_BYTES:
        dot = name.rfind(".")
        ext = name[dot:] if dot > 0 else ""
        if len(ext) > _EXT_MAX:
            ext = ""
        stem = name[: _NAME_MAX - len(ext)].encode()[: _NAME_MAX_BYTES - len(ext.encode())]
        name = stem.decode(errors="ignore").rstrip(". ") + ext          # "ignore" drops only a character the byte cut split
    return name or "file"


def save_attachment(inbox: Path, *, sent_at: datetime, message_id: int, name: str, data: bytes) -> Saved:
    if sent_at.tzinfo is None:
        raise ValueError("sent_at must be timezone-aware")
    day = sent_at.astimezone(UTC).date().isoformat()
    final_name = f"{message_id}_{safe_name(name)}"
    folder = inbox / day
    final = folder / final_name
    digest = hashlib.sha256(data).hexdigest()
    saved = Saved(f"{day}/{final_name}", final, digest, len(data))
    folder.mkdir(parents=True, exist_ok=True)
    if final.exists():
        if hashlib.sha256(final.read_bytes()).hexdigest() == digest:
            return saved
        raise InboxConflict(f"a different file is already saved as {saved.inbox_path}")
    part = folder / f".part-{message_id}"
    try:
        with open(part, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(part, final)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return saved


# --- drop files (M4b §8.1) ---------------------------------------------------------------------------------------------------


def drop_ref(inbox_path: str, size_bytes: int, mtime_ns: int) -> str:
    """Six hex digits that name one drop file as it is now: a changed size or mtime gives another ref."""
    return hashlib.sha256(f"{inbox_path}\0{size_bytes}\0{mtime_ns}".encode()).hexdigest()[:6]


def _st_dev(path: str | os.PathLike[str]) -> int:
    """The device of a directory, from `os.stat` (a Windows `DirEntry.stat` has no `st_dev`: it is always 0 there)."""
    return os.stat(path, follow_symlinks=False).st_dev


def _bad_name(name: str, inbox_path: str) -> bool:
    if len(name) > _FILE_NAME_MAX or len(inbox_path) > _PATH_MAX or not unicodedata.is_normalized("NFC", inbox_path):
        return True
    try:
        inbox_path.encode("utf-8")                       # a surrogate escape does not encode
    except UnicodeEncodeError:
        return True
    return re.fullmatch(DROP_PATH, inbox_path) is None


def scan_drop(inbox: Path, *, max_bytes: int) -> DropScan:
    """One pass over `inbox / "drop"` (blocking: run it with `asyncio.to_thread`). Every entry that is not a candidate is
    counted under its reason (`link`, `other_device`, `too_deep`, `special`, `hidden`, `temporary`, `name`, `empty`,
    `too_large`, `unreadable`, `truncated`); a directory that cannot be listed lists none of its files (fail closed)."""
    root = inbox / "drop"
    try:
        root_dev = _st_dev(root)
    except (FileNotFoundError, NotADirectoryError):
        return DropScan((), {}, folder_exists=False)
    except OSError:
        return DropScan((), {"unreadable": 1})
    if os.path.islink(root) or os.path.isjunction(root):        # §8.1: never follow a link, drop itself included
        return DropScan((), {"link": 1})
    skipped: Counter[str] = Counter()
    files: list[DropFile] = []
    visits = 0
    stopped = False
    stack: list[tuple[str, str, int]] = [(os.fspath(root), "drop", 0)]    # directory, its inbox path, directories below drop
    while stack and not stopped:
        directory, prefix, level = stack.pop()
        found: list[DropFile] = []
        subdirs: list[tuple[str, str, int]] = []
        local: Counter[str] = Counter()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    visits += 1
                    if visits > DROP_SCAN_MAX:
                        local["truncated"] += 1
                        stopped = True
                        break
                    try:
                        _classify(entry, prefix, level, root_dev, max_bytes, found, subdirs, local)
                    except OSError:
                        local["unreadable"] += 1
        except OSError:
            skipped["unreadable"] += 1                   # its files, and those found so far in it, are not listed
            continue
        files += found
        stack += subdirs
        skipped.update(local)
    files.sort(key=lambda f: (-f.mtime_ns, f.inbox_path))
    return DropScan(tuple(files), dict(skipped))


def _classify(entry: os.DirEntry[str], prefix: str, level: int, root_dev: int, max_bytes: int, found: list[DropFile],
              subdirs: list[tuple[str, str, int]], local: Counter[str]) -> None:
    name = entry.name
    if entry.is_symlink() or entry.is_junction():
        local["link"] += 1
    elif name.startswith("."):
        local["hidden"] += 1                             # a hidden directory is not descended (Drive's .tmp.drivedownload)
    elif entry.is_dir(follow_symlinks=False):
        if _st_dev(entry.path) != root_dev:
            local["other_device"] += 1                   # a mount, or a reparse point a bind mount shows as a directory
        elif level + 1 > DROP_MAX_DEPTH:
            local["too_deep"] += 1
        else:
            subdirs.append((entry.path, f"{prefix}/{name}", level + 1))
    elif entry.is_file(follow_symlinks=False):
        inbox_path = f"{prefix}/{name}"
        if DROP_TEMP.match(name):
            local["temporary"] += 1
        elif _bad_name(name, inbox_path):
            local["name"] += 1
        else:
            stat = entry.stat(follow_symlinks=False)
            if stat.st_mtime_ns < 0:
                local["name"] += 1                       # Ingest.drop_mtime_ns is >= 0: it could never be ingested
            elif stat.st_size == 0:
                local["empty"] += 1
            elif stat.st_size > max_bytes:
                local["too_large"] += 1
            else:
                found.append(DropFile(inbox_path, stat.st_size, stat.st_mtime_ns,
                                      drop_ref(inbox_path, stat.st_size, stat.st_mtime_ns)))
    else:
        local["special"] += 1                            # a FIFO, a socket, a device


def recheck_drop(inbox: Path, files: Sequence[DropFile]) -> tuple[tuple[DropFile, ...], int]:
    """The second read of `/inbox` (blocking): `os.lstat` each candidate again; `(ready, arriving)`, where a file that vanished
    or whose size or `st_mtime_ns` changed since the scan is still arriving."""
    ready: list[DropFile] = []
    arriving = 0
    for f in files:
        try:
            stat = os.lstat(inbox / f.inbox_path)
        except OSError:
            arriving += 1
            continue
        if stat.st_size != f.size_bytes or stat.st_mtime_ns != f.mtime_ns:
            arriving += 1
        else:
            ready.append(f)
    return tuple(ready), arriving


def _fstat(source: BinaryIO) -> os.stat_result:
    return os.fstat(source.fileno())


def _under(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.normcase(path), os.path.normcase(root)]) == os.path.normcase(root)
    except ValueError:                                   # another drive
        return False


def hash_drop(inbox: Path, f: DropFile) -> tuple[str, int]:
    """`(sha256, size)` of a drop file, streamed (blocking: run it with `asyncio.to_thread`). It opens through
    `open_source` (a link, a path under one and a non-regular file raise `UnsafeSource`), requires the real path to lie under
    the real `drop` folder, checks the open file's size and mtime against the ref's, hashes it with `hash_stream` and checks them
    again; any difference raises `DropChanged`. Memory stays constant whatever the size."""
    path = inbox / f.inbox_path
    with open_source(path) as source:
        if not _under(os.path.realpath(path), os.path.realpath(inbox / "drop")):
            raise DropChanged(f"{f.inbox_path} is not inside the drop folder")
        before = _fstat(source)
        if before.st_size != f.size_bytes or before.st_mtime_ns != f.mtime_ns:
            raise DropChanged(f.inbox_path)
        sha256, size = hash_stream(source)
        after = _fstat(source)
        if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns) or size != f.size_bytes:
            raise DropChanged(f.inbox_path)
    return sha256, size


def render_inbox(ready: Sequence[DropFile], counts: Mapping[str, int], *, max_bytes: int, folder_exists: bool = True) -> str:
    """The `/inbox` card (plain text; the handler applies `tg_cut`). `counts` holds the scan's reasons plus the handler's
    `arriving` and `used`; a part of the "Not listed" line with a zero count is left out."""
    if not folder_exists:
        return "Create the folder workspace\\inbox\\drop on the PC first."
    c = counts
    parts = [(c.get("arriving", 0), "still arriving"), (c.get("used", 0), "already used"),
             (c.get("too_large", 0), f"over the {fmt_bytes(max_bytes)} cap"),
             (c.get("hidden", 0) + c.get("temporary", 0), "temporary or hidden"), (c.get("empty", 0), "empty"),
             (c.get("link", 0) + c.get("special", 0), "links or special files"),
             (c.get("other_device", 0) + c.get("too_deep", 0), "on another drive or too deep"),
             (c.get("unreadable", 0) + c.get("name", 0), "unreadable or badly named")]
    shown = [f"{k} {label}" for k, label in parts if k]
    if c.get("truncated", 0):
        shown.append(f"scan stopped after {DROP_SCAN_MAX} entries")
    not_listed = ("Not listed: " + ", ".join(shown)) if shown else None
    if not ready:
        lines = ["📂 workspace\\inbox\\drop has no file ready. Put one there with LocalSend or a Google Drive for desktop "
                 "folder, then send /inbox."]
    else:
        lines = [f"📂 workspace\\inbox\\drop: {len(ready)} file(s) ready"]
        for n, f in enumerate(ready[:DROP_LIST_MAX], 1):
            when = datetime.fromtimestamp(f.mtime_ns / 1e9, UTC).strftime("%Y-%m-%d %H:%M")
            lines.append(f"{n}. {f.ref}  {cut_chars(f.inbox_path.removeprefix('drop/'), 60)}  {fmt_bytes(f.size_bytes)}  "
                         f"{when} UTC")
        if len(ready) > DROP_LIST_MAX:
            lines.append(f"… and {len(ready) - DROP_LIST_MAX} more")
        lines.append("To use one: /inbox use <ref> <what to do with it>")
    if not_listed:
        lines.append(not_listed)
    return "\n".join(lines)
