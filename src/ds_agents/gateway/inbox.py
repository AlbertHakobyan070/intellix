"""Attachments saved to the inbox (docs/contracts/M2a.md §9.6; M2a-D9).

Contract:
- `save_attachment` writes `inbox/<yyyy-mm-dd>/.part-<message_id>` (the date is the message's own, in UTC), fsyncs it and
  `os.replace`s it to `inbox/<yyyy-mm-dd>/<message_id>_<safe_name>`. A final file with the same sha256 is kept (a redelivered
  update saves nothing twice); a different one raises `InboxConflict`. A failed write leaves no `.part` file behind.
- `safe_name` makes a Telegram file name safe on Windows and POSIX: NFC, last path component only (`/` and `\\`), every
  character that is not a Unicode letter or digit, ".", "-", "_" or a space becomes "_" (runs of "_" collapse), leading and
  trailing dots and spaces go, Windows reserved device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9, with or without an extension)
  get a leading "_", at most 120 characters keeping an extension of at most 16, and an empty result is "file".
- Pure of Telegram: the handler downloads the bytes and passes them in.
"""
from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

__all__ = ["MAX_DOWNLOAD", "InboxConflict", "Saved", "fmt_bytes", "safe_name", "save_attachment"]

MAX_DOWNLOAD = 20 * 1024 * 1024               # the Bot API's getFile limit
_NAME_MAX = 120
_EXT_MAX = 16
_RESERVED = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])")


class InboxConflict(Exception):
    """A different file is already saved under this name."""


@dataclass(frozen=True)
class Saved:
    inbox_path: str                           # "<yyyy-mm-dd>/<message_id>_<safe_name>", POSIX, relative to the inbox
    path: Path
    sha256: str
    size_bytes: int


def fmt_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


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
    if len(name) > _NAME_MAX:
        dot = name.rfind(".")
        ext = name[dot:] if dot > 0 else ""
        if len(ext) > _EXT_MAX:
            ext = ""
        name = name[: _NAME_MAX - len(ext)].rstrip(". ") + ext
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
