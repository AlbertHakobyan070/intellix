"""RunLedger: every budget of one run through one lock (generalised from
ARGUS ``engines/ledger.py``'s SpendLedger).

``take(kind, n)`` is an atomic check-and-count against a capped kind (all or
nothing); ``count(kind, n)`` bumps a counter with no cap check; ``add_usd``
sums priced LLM spend. ``snapshot()`` is what the run state checkpoints, and
``RunLedger.restore(caps, snapshot)`` rebuilds it, so budgets survive resume.

Typical kinds (docs/TRD.md §Budgets): ``llm_calls``, ``llm_usd`` (via
``add_usd``), ``sandbox_seconds``, ``web_searches``, ``web_fetches``,
``noetrix_queries``, ``argus_runs``, ``plan_repairs``.
"""
from __future__ import annotations

import re
import threading
from collections.abc import Mapping
from typing import Any

_KIND = re.compile(r"^[a-z][a-z0-9_]*$")


class BudgetExceeded(RuntimeError):
    """A capped kind would go over its cap (raised by ``require``)."""

    def __init__(self, kind: str, cap: float, spent: float, n: float):
        super().__init__(f"budget {kind}: {spent:g} spent of {cap:g}, {n:g} more refused")
        self.kind, self.cap, self.spent, self.n = kind, cap, spent, n


class RunLedger:
    def __init__(self, caps: Mapping[str, float] | None = None, spent: Mapping[str, Any] | None = None):
        caps = dict(caps or {})
        for k in caps:
            if not _KIND.match(k):
                raise ValueError(f"invalid budget kind {k!r}")
        self._lock = threading.Lock()
        usd_cap = caps.pop("llm_usd", None)                  # the USD cap is checked by usd_exhausted(), not take()
        self._usd_cap = float(usd_cap) if usd_cap is not None else None
        self._caps = {k: float(v) for k, v in caps.items()}
        spent = dict(spent or {})
        self._usd = float(spent.get("usd", 0.0) or 0.0)
        self._spent: dict[str, float] = {k: float(v) for k, v in (spent.get("counts") or {}).items()}

    @classmethod
    def restore(cls, caps: Mapping[str, float] | None, snapshot: Mapping[str, Any] | None) -> RunLedger:
        return cls(caps, snapshot)

    def take(self, kind: str, n: float = 1) -> bool:
        """Count ``n`` of a capped ``kind`` if it fits under the cap."""
        if kind not in self._caps:
            raise ValueError(f"take(): {kind!r} has no cap (caps: {sorted(self._caps)})")
        with self._lock:
            if self._spent.get(kind, 0.0) + n > self._caps[kind]:
                return False
            self._spent[kind] = self._spent.get(kind, 0.0) + n
            return True

    def require(self, kind: str, n: float = 1) -> None:
        """``take`` or raise ``BudgetExceeded``."""
        if not self.take(kind, n):
            raise BudgetExceeded(kind, self._caps[kind], self.spent(kind), n)

    def count(self, kind: str, n: float = 1) -> None:
        if not _KIND.match(kind):
            raise ValueError(f"invalid budget kind {kind!r}")
        with self._lock:
            self._spent[kind] = self._spent.get(kind, 0.0) + n

    def add_usd(self, x: float) -> None:
        with self._lock:
            self._usd += float(x)

    @property
    def usd(self) -> float:
        with self._lock:
            return self._usd

    def usd_exhausted(self) -> bool:
        """True once priced LLM spend reached the ``llm_usd`` cap (if any)."""
        with self._lock:
            return self._usd_cap is not None and self._usd >= self._usd_cap

    def spent(self, kind: str) -> float:
        with self._lock:
            return self._spent.get(kind, 0.0)

    def remaining(self, kind: str) -> float | None:
        """What is left under a cap; None for an uncapped kind."""
        with self._lock:
            if kind == "llm_usd" and self._usd_cap is not None:
                return max(0.0, self._usd_cap - self._usd)
            if kind not in self._caps:
                return None
            return max(0.0, self._caps[kind] - self._spent.get(kind, 0.0))

    def snapshot(self) -> dict:
        with self._lock:
            return {"counts": dict(self._spent), "usd": round(self._usd, 6),
                    "caps": {**self._caps, **({"llm_usd": self._usd_cap} if self._usd_cap is not None else {})}}


__all__ = ["BudgetExceeded", "RunLedger"]
