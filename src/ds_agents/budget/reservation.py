"""The arithmetic of the budget ledger, with no I/O (docs/contracts/M1.md §7.3).

``quantity`` normalises every amount that enters the ledger: ``Decimal(str(x))`` quantised to 8 places with ROUND_HALF_EVEN
(``core.ledger.qty`` is ``numeric(24, 8)``; the facade prices to 1e-8 USD). A negative or non-finite amount is a ``ValueError``:
``Decimal.quantize`` keeps a NaN silently, and PostgreSQL sorts a NaN above every number, so one would poison every sum.
``refuse_over_cap`` is the check ``reserve`` makes, ``crossed_80`` the rule of ``budget.warning_80``; both compare exact decimals
(the 80% test is ``used * 5 >= cap * 4``, never a float 0.8).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Literal

from ds_agents.budget.kinds import LedgerKind, UnknownLedgerKind
from ds_agents.engines.ledger import BudgetExceeded

Scope = Literal["step", "run", "day", "month"]
_PLACES = Decimal("1e-8")


class CapExceeded(BudgetExceeded):
    """A reservation would take a scope over its cap: ``BudgetExceeded`` (the M0 run ledger's error, with ``kind``, ``cap``,
    ``spent`` and ``n`` as floats) plus the ``scope`` that refused. The reservation wrote nothing."""

    def __init__(self, kind: str, cap: Decimal, spent: Decimal, n: Decimal, scope: Scope):
        super().__init__(kind, float(cap), float(spent), float(n))
        self.scope = scope
        self.args = (f"{self.args[0]} ({scope} cap)",)


@dataclass(frozen=True)
class Limit:
    """One cap a reservation is checked against, and what is used under it."""

    scope: Scope
    cap: Decimal
    used: Decimal


def quantity(x: float | Decimal) -> Decimal:
    try:
        d = Decimal(str(x))
        if not d.is_finite() or d < 0:
            raise ValueError(f"a quantity is finite and not negative, got {x!r}")
        return d.quantize(_PLACES, rounding=ROUND_HALF_EVEN)
    except InvalidOperation:        # not a number at all, or more digits than a Decimal context holds (1e20 and up)
        raise ValueError(f"not a usable quantity: {x!r}") from None


def quantities(kinds: Mapping[str, LedgerKind], amounts: Mapping[str, float | Decimal]) -> dict[str, Decimal]:
    """``amounts`` with every kind checked against ``kinds`` (``UnknownLedgerKind``) and every amount through ``quantity``."""
    out: dict[str, Decimal] = {}
    for kind, amount in amounts.items():
        if kind not in kinds:
            raise UnknownLedgerKind(f"unknown ledger kind {kind!r} (known: {', '.join(sorted(kinds))})")
        out[kind] = quantity(amount)
    return out


def text(d: Decimal) -> str:
    """Fixed-point, for event data (``str`` would write 1E-8)."""
    return format(d, "f")


def refuse_over_cap(kind: str, q: Decimal, limits: Iterable[Limit]) -> None:
    """Raise ``CapExceeded`` for the first of ``limits`` (given in check order) that ``used + q`` would pass."""
    for limit in limits:
        if limit.used + q > limit.cap:
            raise CapExceeded(kind, limit.cap, limit.used, q, limit.scope)


def crossed_80(before: Decimal, after: Decimal, cap: Decimal) -> bool:
    """Used moved from below 80% of the cap to at least 80%. A zero cap is exhausted from the start, so it is never crossed."""
    return before * 5 < cap * 4 <= after * 5
