"""Identifiers (docs/contracts/M2a.md §5.5).

Contract:
- `ulid(ms, entropy)` is 26 Crockford base32 characters, big-endian: 48 bits of time then 80 bits of entropy. `ms` always comes
  from the database clock (a row's timestamp, or `clock_timestamp()`, floored to the millisecond in SQL), never from Python.
- `run_id_for_command(command_id, created_ms)` derives a run's id from the command that starts it, so a `start_run` applied again
  finds its run already inserted (M2a-D11). The entropy is the first 10 bytes of `sha256(b"dsa:run:command:<id>")`.
- Scheduler gates and AskOwner questions use M3a's slot-hashed ids, not these (M2a-D32); `short_ref` is re-exported from
  `ds_agents.payloads`.
"""
from __future__ import annotations

import hashlib
import secrets

from ds_agents.payloads import short_ref

__all__ = ["CROCKFORD", "new_ulid", "run_id_for_command", "short_ref", "ulid"]

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def ulid(ms: int, entropy: bytes) -> str:
    if type(ms) is not int or not 0 <= ms < 2**48:
        raise ValueError("ms must be an int with 0 <= ms < 2**48")
    if not isinstance(entropy, bytes) or len(entropy) != 10:
        raise ValueError("entropy must be exactly 10 bytes")
    value = (ms << 80) | int.from_bytes(entropy, "big")
    return "".join(CROCKFORD[(value >> shift) & 31] for shift in range(125, -1, -5))


def new_ulid(ms: int) -> str:
    return ulid(ms, secrets.token_bytes(10))


def run_id_for_command(command_id: int, created_ms: int) -> str:
    return "run_" + ulid(created_ms, hashlib.sha256(b"dsa:run:command:%d" % command_id).digest()[:10])
