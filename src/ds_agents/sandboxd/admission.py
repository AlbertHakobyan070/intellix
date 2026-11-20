"""sandboxd admission arithmetic and host corroboration (docs/contracts/M4a.md §3.4, M4a-D8, D14; ADR-0008 §1.3 d and f, A2).

Contract:
- ``compute_room`` is ADR-0008 §1.3 d's rule in bytes, a pure function: ``room_budget = B - K``; ``room_host`` is 0 with reason
  ``host_unknown`` while the snapshot is stale, absent or not corroborated; infinite (``None``) when ``DSA_HOST_SNAPSHOT=off`` or
  ``W_max - V <= H - F``; 0 with ``host_commit`` while a live container has no memory limit; ``(H - F) - held`` otherwise.
  ``held`` sums ``max(0, L_c - min(u_c, s_c))`` per live container, ``s_c`` from ``UsageWindow``. The binding term is the smaller.
- ``HostGate`` is M4a-D14 b: a create queues ``host_unknown`` until a reading has passed (a ``taken_at`` that changed since the
  first read, ``wsl_version`` at or above ``DSA_WSL_MIN`` and equal to ``DSA_WSL_VERIFIED``, the VM's kernel equal to the
  installed package's), a parsed ``wsl_version`` that fails sets ``unpatched``, which only a later passing reading clears, and a
  null reading changes nothing. ``DSA_HOST_SNAPSHOT=off`` on a Docker Desktop engine is ``unpatched`` (ADR-0008 A2).
- Versions compare as integer tuples (``3.0.3`` equals ``3.0.3.0``).
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from ds_agents.sandboxd.contract import HostSnapshot

__all__ = ["HostGate", "Live", "Room", "UsageWindow", "compute_room", "parse_wsl_size", "version_tuple", "vm_cap"]

_VERSION = re.compile(r"\d+(?:\.\d+){1,3}")
_SIZE = re.compile(r"\s*(\d+(?:\.\d+)?)\s*([KMGT]?B)?\s*", re.IGNORECASE)
_UNITS = {None: 1, "B": 1, "KB": 2**10, "MB": 2**20, "GB": 2**30, "TB": 2**40}


def version_tuple(text: str | None, *, strict: bool = False) -> tuple[int, int, int, int] | None:
    """The leading ``\\d+(\\.\\d+){1,3}`` of ``text`` as four integers (``strict``: the whole text must be one); else None."""
    if not isinstance(text, str):
        return None
    m = _VERSION.fullmatch(text) if strict else _VERSION.match(text)
    if m is None:
        return None
    parts = [int(p) for p in m.group(0).split(".")]
    return (*parts, *([0] * (4 - len(parts))))                      # type: ignore[return-value]


def parse_wsl_size(text: str | None) -> int | None:
    """A ``.wslconfig`` size as WSL parses it (GB = 2^30); a bare number is bytes; None when it does not parse."""
    if not isinstance(text, str):
        return None
    m = _SIZE.fullmatch(text)
    if m is None:
        return None
    return int(float(m.group(1)) * _UNITS[m.group(2).upper() if m.group(2) else None])


@dataclass(frozen=True)
class Live:
    """A live (not exited) container as Docker reports it: its memory limit (0: none) and usage now, in bytes."""

    id: str
    name: str
    limit: int
    usage: int
    kernel: bool


@dataclass(frozen=True)
class Room:
    room_budget: int
    room_host: int | None                   # None: infinite
    room: int
    reason: Literal["sandbox_budget", "host_commit", "host_unknown"]
    room_max: int                           # the same minimum with no kernel live (ADR-0008 §1.3 e)
    unlimited: tuple[str, ...] = ()


class UsageWindow:
    """``s_c``: the minimum of a container's usage samples since sandboxd first saw the previous new ``taken_at``, 0 for a
    container that did not exist then (ADR-0008 §1.3 d, "Usage at the reading")."""

    def __init__(self) -> None:
        self.s: dict[str, int] = {}
        self._min: dict[str, int] = {}
        self._start_live: set[str] = set()

    def sample(self, usage: Mapping[str, int]) -> None:
        for cid, u in usage.items():
            self._min[cid] = min(self._min.get(cid, u), u)

    def roll(self) -> None:
        """A new ``taken_at`` was seen: freeze the window's minima (after this tick's sample) and start the next."""
        self.s = {cid: (m if cid in self._start_live else 0) for cid, m in self._min.items()}
        self._start_live = set(self._min)
        self._min = {}


def _room(*, budget: int, vm_mem_total: int, snapshot: HostSnapshot | None, host_ok: bool, host_mode: str, floor: int,
          live: Sequence[Live], s: Mapping[str, int]) -> tuple[int, int | None, str, tuple[str, ...]]:
    room_budget = budget - sum(x.limit for x in live if x.kernel)
    unlimited = tuple(x.name for x in live if x.limit <= 0)
    if host_mode == "required" and (not host_ok or snapshot is None):
        return room_budget, 0, "host_unknown", unlimited
    if host_mode == "off":
        return room_budget, None, "host_commit", unlimited
    assert snapshot is not None and snapshot.commit_limit_bytes is not None and snapshot.commit_used_bytes is not None
    headroom = snapshot.commit_limit_bytes - snapshot.commit_used_bytes                                    # H
    v = snapshot.vm_private_bytes or 0                                                                      # V, null read as 0
    cap = vm_cap(snapshot)
    if cap is not None and max(vm_mem_total, cap) - v <= headroom - floor:                                 # W_max - V <= H - F
        return room_budget, None, "host_commit", unlimited
    if unlimited:
        return room_budget, 0, "host_commit", unlimited
    held = sum(max(0, x.limit - min(x.usage, s.get(x.id, 0))) for x in live)
    return room_budget, (headroom - floor) - held, "host_commit", unlimited


def vm_cap(snapshot: HostSnapshot) -> int | None:
    """The VM's configured size: ``wslconfig.memory`` as WSL parses it, 50 % of RAM when the key is absent; None when unknown."""
    wsl = snapshot.wslconfig
    if wsl is not None and wsl.memory is not None:
        return parse_wsl_size(wsl.memory)
    if snapshot.ram_total_bytes is not None:
        return snapshot.ram_total_bytes // 2
    return None


def compute_room(*, budget: int, vm_mem_total: int, snapshot: HostSnapshot | None, host_ok: bool, host_mode: str, floor: int,
                 live: Sequence[Live], s: Mapping[str, int]) -> Room:
    """ADR-0008 §1.3 d: ``min(room_budget, room_host)`` and its binding term, plus ``room_max`` (no kernel live)."""
    common = {"budget": budget, "vm_mem_total": vm_mem_total, "snapshot": snapshot, "host_ok": host_ok, "host_mode": host_mode,
              "floor": floor, "s": s}
    room_budget, room_host, why, unlimited = _room(live=live, **common)
    base_budget, base_host, _, _ = _room(live=[x for x in live if not x.kernel], **common)
    room = room_budget if room_host is None else min(room_budget, room_host)
    reason = why if room_host is not None and room_host < room_budget else "sandbox_budget"
    room_max = base_budget if base_host is None else min(base_budget, base_host)
    return Room(room_budget, room_host, room, reason, room_max, unlimited)             # type: ignore[arg-type]


@dataclass
class HostGate:
    """M4a-D14 b's corroboration and ADR-0008 §1.3 f's freshness, on sandboxd's monotonic clock."""

    mode: str                                    # required | off
    fresh_s: float
    wsl_min: tuple[int, int, int, int]
    wsl_verified: tuple[int, int, int, int]
    vm_kernel: tuple[int, int, int, int] | None
    snapshot: HostSnapshot | None = None
    absent: bool = True
    unpatched: bool = False
    _first_taken_at: str | None = field(default=None, repr=False)
    _last_taken_at: str | None = field(default=None, repr=False)
    _last_change: float | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.mode == "off":
            self.unpatched = True                # on a Docker Desktop engine `off` has no reading to corroborate (ADR-0008 A2)

    def _fresh(self, now: float) -> bool:
        return self._last_change is not None and now - self._last_change <= self.fresh_s

    def _wsl_ok(self, snap: HostSnapshot) -> bool:
        wsl, installed = version_tuple(snap.wsl_version, strict=True), version_tuple(snap.wsl_kernel_version)
        return (wsl is not None and wsl >= self.wsl_min and wsl == self.wsl_verified and installed is not None
                and self.vm_kernel is not None and installed == self.vm_kernel)

    def update(self, snap: HostSnapshot | None, now: float) -> tuple[bool, bool]:
        """Take one reading of the snapshot file (None: missing, invalid). Returns ``(taken_at_changed, newly_unpatched)``."""
        if snap is None:
            self.absent, self.snapshot = True, None
            return False, False
        newly = False
        wsl = version_tuple(snap.wsl_version, strict=True)
        if self.mode != "off" and wsl is not None and (wsl < self.wsl_min or wsl != self.wsl_verified):
            newly, self.unpatched = not self.unpatched, True       # M4a-D14 b: judged even when the commit counters failed
        if snap.commit_limit_bytes is None or snap.commit_used_bytes is None:
            self.absent, self.snapshot = True, None                # no commit reading: absent for the room, never a clearing one
            return False, newly
        self.absent, self.snapshot = False, snap
        changed = False
        if self._first_taken_at is None:
            self._first_taken_at = self._last_taken_at = snap.taken_at
        elif snap.taken_at != self._last_taken_at:
            self._last_taken_at, self._last_change, changed = snap.taken_at, now, True
        if self.mode != "off" and self._wsl_ok(snap) and self._fresh(now) and snap.taken_at != self._first_taken_at:
            self.unpatched = False               # only a later passing reading clears it; a null reading never does
        return changed, newly

    def state(self, now: float) -> Literal["fresh", "stale", "absent", "off"]:
        if self.mode == "off":
            return "off"
        if self.absent:
            return "absent"
        return "fresh" if self._fresh(now) else "stale"

    def age_s(self, now: float) -> int | None:
        # never negative: health() reads `now` before awaiting Docker, and a reading taken meanwhile is newer (the 422s
        # on /v1/health that made the owner's chat flap, 2026-11-20)
        return None if self._last_change is None else max(0, int(now - self._last_change))

    def ok(self, now: float) -> bool:
        """The reading passes: fresh, corroborated and not unpatched. False queues a create ``host_unknown``."""
        return (self.mode != "off" and not self.unpatched and self.snapshot is not None and self._fresh(now)
                and self._wsl_ok(self.snapshot) and self.snapshot.taken_at != self._first_taken_at)
