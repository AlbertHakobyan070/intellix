"""The ledger kinds (docs/contracts/M1.md §7.1): each kind's unit and default cap per tier, loaded from ``kinds.d/<piece>.json``.

A file is ``{"piece": ..., "migration": ..., "kinds": {"<kind>": {"unit": ..., "caps": {"T0": n, "T1": n, "T2": n, "T3": n}}}}``.
``load_ledger_kinds`` merges the kinds of every file (through ``importlib.resources``, so a source checkout and an installed wheel
read the same files) and raises ``LedgerKindError`` for a kind two files define. A later piece adds a kind with a file of its own
and a migration in its range inserting the same row into ``core.ledger_kinds``; a test keeps the union of the files equal to that
table. Caps are exact decimals, read from the file's text and never through a float; a T3 cap applies per phase (TRD), and is
stored as given.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from importlib import resources


class LedgerKindError(ValueError):
    """Two ``kinds.d`` files define the same kind."""


class UnknownLedgerKind(ValueError):
    """A kind that no ``kinds.d`` file defines."""


@dataclass(frozen=True)
class LedgerKind:
    unit: str                       # usd | count | cpu_s | bytes
    caps: Mapping[str, Decimal]     # the default cap per tier, T0 to T3: what a run gets for a kind its own budget leaves out
    piece: str                      # the piece whose file defines the kind (``core.ledger_kinds.since``)


def _files() -> list[tuple[str, str]]:
    """``(file name, text)`` of every ``kinds.d/*.json``, by name."""
    folder = resources.files("ds_agents.budget") / "kinds.d"
    return sorted((entry.name, entry.read_text(encoding="utf-8")) for entry in folder.iterdir() if entry.name.endswith(".json"))


def load_ledger_kinds() -> Mapping[str, LedgerKind]:
    kinds: dict[str, LedgerKind] = {}
    for name, text in _files():
        document = json.loads(text, parse_float=Decimal)
        for kind, spec in document["kinds"].items():
            if kind in kinds:
                raise LedgerKindError(
                    f"ledger kind {kind!r} is defined by {kinds[kind].piece} and again by {document['piece']} ({name})")
            caps = {tier: Decimal(cap) for tier, cap in spec["caps"].items()}
            kinds[kind] = LedgerKind(spec["unit"], caps, document["piece"])
    return kinds
