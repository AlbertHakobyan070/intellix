"""The event kinds (docs/contracts/M1.md §8.1): each piece's kinds are listed in ``kinds.d/<piece>.json``.

A file is ``{"piece": "M1", "migration": "0005_kinds_v1.sql", "kinds": ["run.created", ...]}``. ``load_event_kinds`` merges
the kinds of every file (through ``importlib.resources``, so a source checkout and an installed wheel read the same files)
into kind -> piece, and raises ``KindRegistryError`` for a kind that does not match ``^[a-z_]+(\\.[a-z0-9_]+)+$``, for a
kind two files (or one file twice) define, and for a file whose ``piece`` differs from its name. A later piece adds kinds
with a file of its own and a migration in its range inserting the same rows into ``core.event_kinds``; it edits no M1 file.
A test keeps the union of the files equal to that table, and the table's foreign key rejects a kind nobody migrated.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from importlib import resources

__all__ = ["KindRegistryError", "load_event_kinds"]

_KIND = re.compile(r"^[a-z_]+(\.[a-z0-9_]+)+$")


class KindRegistryError(ValueError):
    """A ``kinds.d`` file that breaks the registry's rules: a malformed or duplicate kind, or a piece not named as its file."""


def _files() -> list[tuple[str, str]]:
    """``(file name, text)`` of every ``kinds.d/*.json``, by name."""
    folder = resources.files("ds_agents.events") / "kinds.d"
    return sorted((entry.name, entry.read_text(encoding="utf-8")) for entry in folder.iterdir() if entry.name.endswith(".json"))


def load_event_kinds() -> Mapping[str, str]:
    """Kind -> the piece whose file defines it, over every ``kinds.d`` file."""
    kinds: dict[str, str] = {}
    for name, text in _files():
        document = json.loads(text)
        piece = document["piece"]
        if name != f"{piece}.json":
            raise KindRegistryError(f"{name} declares piece {piece!r}: a file is named after its piece ({piece}.json)")
        for kind in document["kinds"]:
            if not isinstance(kind, str) or _KIND.fullmatch(kind) is None:
                raise KindRegistryError(f"event kind {kind!r} in {name} does not match {_KIND.pattern}")
            if kind in kinds:
                raise KindRegistryError(f"event kind {kind!r} is defined by {kinds[kind]} and again by {piece} ({name})")
            kinds[kind] = piece
    return kinds
