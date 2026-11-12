"""Callback data of inline buttons (docs/contracts/M2a.md §9.5): ``<ns>:<action>:<arg>``, ASCII, at most 64 bytes (Telegram's
limit).

``ns`` is ``^[a-z]{1,8}$``, ``action`` ``^[a-z_]{1,16}$`` and ``arg`` ``^[A-Za-z0-9_-]{1,40}$``; the three parts are matched
whole (a trailing newline does not pass). ``handlers.CALLBACKS`` maps a namespace to its handler.
"""
from __future__ import annotations

import re

__all__ = ["MAX_BYTES", "format_callback", "parse_callback"]

MAX_BYTES = 64
_NS = re.compile(r"[a-z]{1,8}")
_ACTION = re.compile(r"[a-z_]{1,16}")
_ARG = re.compile(r"[A-Za-z0-9_-]{1,40}")


def format_callback(ns: str, action: str, arg: str) -> str:
    for part, pattern, name in ((ns, _NS, "ns"), (action, _ACTION, "action"), (arg, _ARG, "arg")):
        if not pattern.fullmatch(part):
            raise ValueError(f"callback {name} must match {pattern.pattern}")
    data = f"{ns}:{action}:{arg}"
    if len(data) > MAX_BYTES:
        raise ValueError(f"callback data is longer than {MAX_BYTES} bytes")
    return data


def parse_callback(data: str) -> tuple[str, str, str] | None:
    if not isinstance(data, str) or len(data) > MAX_BYTES:
        return None
    parts = data.split(":")
    if len(parts) != 3 or not all(p.fullmatch(part) for p, part in zip((_NS, _ACTION, _ARG), parts, strict=True)):
        return None
    return parts[0], parts[1], parts[2]
