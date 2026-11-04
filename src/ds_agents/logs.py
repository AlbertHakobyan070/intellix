"""Service logging with redaction (docs/contracts/M2a.md §9.8).

Contract:
- `setup_logging(service)` installs one stderr handler on the root logger at INFO (httpx and httpcore at WARNING). The format is
  `DSA_LOG_FORMAT`: "text" (default; an empty value counts as unset) or "json"; anything else raises `ValueError` naming the
  variable. Calling it again replaces the handler it installed, so a process never logs a line twice.
- Every message, traceback and stack text passes through `redact.scrub_text` and then `_TG_TOKEN` before the line is formatted (in
  json mode before the object is encoded, so an escaped quote or backslash cannot hide a secret; in text mode the whole line is
  scrubbed). The bot token is in every Bot API URL (`/bot<token>/<method>`), so a log of a failed request would carry it.
- json: one object per line `{"ts": ISO-8601 UTC, "level", "logger", "service", "msg", "exc"?}`.
- `sys.excepthook` and `threading.excepthook` log uncaught exceptions at CRITICAL through the same handler; `KeyboardInterrupt`
  keeps Python's handling.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
from datetime import UTC, datetime
from typing import TextIO

from ds_agents.redact import scrub_text

__all__ = ["setup_logging"]

_TG_TOKEN = re.compile(r"bot\d{5,}:[A-Za-z0-9_-]{30,}")
_FORMATS = ("text", "json")


def _clean(text: str) -> str:
    return _TG_TOKEN.sub("bot<redacted>", scrub_text(text))


def _stamp(record: logging.LogRecord) -> str:
    return datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class _Formatter(logging.Formatter):
    def __init__(self, service: str, fmt: str) -> None:
        super().__init__()
        self.service, self.fmt = service, fmt

    def _traces(self, record: logging.LogRecord) -> list[str]:
        parts = []
        if record.exc_info:
            parts.append(self.formatException(record.exc_info))
        elif record.exc_text:
            parts.append(record.exc_text)
        if record.stack_info:
            parts.append(self.formatStack(record.stack_info))
        return parts

    def format(self, record: logging.LogRecord) -> str:
        if self.fmt == "text":
            head = f"{_stamp(record)} {record.levelname:<8} {self.service} {record.name}: {record.getMessage()}"
            return _clean("\n".join([head, *self._traces(record)]))
        entry = {"ts": _stamp(record), "level": record.levelname, "logger": record.name, "service": self.service,
                 "msg": _clean(record.getMessage())}
        traces = self._traces(record)
        if traces:
            entry["exc"] = _clean("\n".join(traces))
        return json.dumps(entry, ensure_ascii=False)


def _install_hooks() -> None:
    log = logging.getLogger("dsa.uncaught")

    def hook(exc_type, exc, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        log.critical("uncaught exception", exc_info=(exc_type, exc, tb))

    def thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread else "?"
        log.critical("uncaught exception in thread %s", name, exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = hook
    threading.excepthook = thread_hook


def setup_logging(service: str, *, fmt: str | None = None, stream: TextIO | None = None) -> None:
    fmt = fmt or os.environ.get("DSA_LOG_FORMAT") or "text"
    if fmt not in _FORMATS:
        raise ValueError(f"DSA_LOG_FORMAT must be one of {', '.join(_FORMATS)}, got {fmt!r}")
    root = logging.getLogger()
    for handler in [h for h in root.handlers if getattr(h, "_dsa_log", False)]:
        root.removeHandler(handler)
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler._dsa_log = True                                       # type: ignore[attr-defined]
    handler.setFormatter(_Formatter(service, fmt))
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    _install_hooks()
