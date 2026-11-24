"""CallRecords reach the event log and the ledger (docs/contracts/M1.md §8.5; TRD "Budgets" and "Engines", rule 2).

Contract:
- ``CallCollector`` is the ``observer`` passed to ``ds_agents.llm.complete``. The facade runs in a worker thread under
  ``acomplete``, so ``__call__(rec)`` takes a lock, only appends, and never raises; ``drain()`` returns what was collected,
  in order, and empties it. Use one collector per durable call: whatever it holds when a hook drains it is taken to be that
  call's.
- ``LedgerEventHooks`` implements ``CallHooks`` (§9) for an ``llm`` call, on the connection of the phase it runs in (the
  reconciler's; ``FakeSubstrate`` passes none). It passes ``blobs`` to every ``append_event``, so a large record (the
  Noetrix driver copies citations and sources into ``extra``) is offloaded instead of failing the commit, which would leave
  a completed call ``issued`` to be re-issued.
  - ``on_issue`` reserves ``estimate`` for the issue, and one ``llm_calls`` when the call is an ``llm`` call (a key of
    ``estimate`` wins); ``step_caps`` go to the ledger as they are.
  - ``on_reissue`` releases the prior issue's open reservations when that issue was lost (``uncommitted``); a settled
    failure (``retryable``) was committed by its ``on_error``, so there is nothing to do.
  - ``on_commit`` and ``on_error`` settle the issue alike: drain the collector, append one ``llm.call`` event per record
    (the record's ``model_dump()`` plus ``call_key`` and ``issue``), then commit the ledger with ``llm_usd`` the sum of the
    records' ``usd`` and ``llm_calls`` 1 (for an ``llm`` call), ``usage`` the sum of their tokens, and ``provider``,
    ``model`` (served, else requested) and ``role`` the last record's. If any record's engine has no price
    (``registry.price_for`` is None: the attempt counts whether it failed or not), the committed ``llm_usd`` is
    ``max(sum, reserved llm_usd)`` and ``estimated`` is True (TRD Budgets: an unknown price commits an estimate, flagged).
    A call with no record commits zero USD and no usage. ``on_commit`` also commits every other kind of ``estimate`` at its
    estimated quantity (a ``plan_repairs`` unit, M5a Revision 13 N1), so the completed call spends it and the commit's release
    closes nothing of it; ``on_error`` does not, so a failed call's unit is released.
  - What a record holds can never stop the ledger commit: a hook that raises rolls its phase back, which leaves the completed,
    paid call ``issued`` for the next invocation to re-issue and pay for again. A large record, and one with a NUL character
    (RFC 8785 accepts U+0000, PostgreSQL refuses it), is offloaded by ``append_event``. A record with no canonical JSON form
    (an integer beyond 2**53 - 1, a lone surrogate, NaN, a non-JSON type: a driver copies the provider's data unchecked) is
    appended with each top-level value at fault replaced by a marker that says why (``{"unstorable": why}`` for ``extra``, the
    text ``unstorable: why`` for a plain field) and the rest kept: the event is the declaration of the loss. The served model
    name, which the summary and the ledger row hold as text, has a NUL or a lone surrogate replaced by ``?``.
"""
from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING

from ds_agents.engines import registry
from ds_agents.events.append import SUMMARY_LIMIT, append_event
from ds_agents.plan.canonical import CanonicalizationError, jcs

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.artifacts.cas import BlobStore
    from ds_agents.budget import PgLedger
    from ds_agents.engine.substrate import CallSpec
    from ds_agents.llm import CallRecord
    from ds_agents.plan.ir import Json

__all__ = ["CallCollector", "LedgerEventHooks"]

_TOKENS = ("prompt_tokens", "completion_tokens", "reasoning_tokens", "cache_read_tokens", "cache_write_tokens")


class CallCollector:
    """``observer`` for ``ds_agents.llm.complete``: collects the ``CallRecord`` of every attempt, thread-safely."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: list[CallRecord] = []

    def __call__(self, rec: CallRecord) -> None:
        with self._lock:
            self._records.append(rec)

    def drain(self) -> list[CallRecord]:
        with self._lock:
            records, self._records = self._records, []
        return records


@dataclass(frozen=True)
class LedgerEventHooks:
    ledger: PgLedger
    collector: CallCollector
    blobs: BlobStore
    estimate: Mapping[str, float | Decimal]
    step_caps: Mapping[str, float | Decimal] = field(default_factory=dict)

    async def on_issue(self, conn: AsyncConnection | None, spec: CallSpec, issue: int) -> None:
        reserved = {**({"llm_calls": 1} if spec.kind == "llm" else {}), **self.estimate}
        await self.ledger.reserve(conn, run_id=spec.run_id, step_id=spec.step_id, call_key=spec.call_key, issue=issue,
                                  estimate=reserved, step_caps=self.step_caps)

    async def on_reissue(self, conn: AsyncConnection | None, spec: CallSpec, prior_issue: int, uncommitted: bool) -> None:
        if uncommitted:
            await self.ledger.release(conn, call_key=spec.call_key, issue=prior_issue)

    async def on_commit(self, conn: AsyncConnection | None, spec: CallSpec, issue: int, result: Json) -> None:
        await self._settle(conn, spec, issue, completed=True)

    async def on_error(self, conn: AsyncConnection | None, spec: CallSpec, issue: int, exc: Exception) -> None:
        await self._settle(conn, spec, issue)

    async def _settle(self, conn: AsyncConnection | None, spec: CallSpec, issue: int, completed: bool = False) -> None:
        records = self.collector.drain()
        for rec in records:
            append = partial(append_event, conn, spec.run_id, "llm.call", actor="system", step_id=spec.step_id,
                             attempt=spec.attempt, call_seq=spec.call_seq, summary=_summary(rec), blobs=self.blobs)
            data = {**rec.model_dump(), "call_key": spec.call_key, "issue": issue}
            try:
                await append(data=data)
            except CanonicalizationError:               # raised before any SQL, so the transaction is intact
                await append(data=_storable(data))
        spent = sum((Decimal(str(rec.usd)) for rec in records), Decimal(0))
        unpriced = any(registry.price_for(rec.provider, _model(rec)) is None for rec in records)
        actual = {"llm_usd": max(spent, Decimal(str(self.estimate.get("llm_usd", 0)))) if unpriced else spent}
        if spec.kind == "llm":
            actual["llm_calls"] = Decimal(1)
        if completed:                               # N1: a counted unit the call reserved is spent once it completes
            actual.update({kind: Decimal(str(q)) for kind, q in self.estimate.items() if kind not in ("llm_usd", "llm_calls")})
        last = records[-1] if records else None
        await self.ledger.commit(
            conn, run_id=spec.run_id, step_id=spec.step_id, call_key=spec.call_key, issue=issue, actual=actual,
            provider=last.provider if last else None, model=_model(last) if last else None, role=last.role if last else None,
            usage={name: sum(getattr(rec, name) for rec in records) for name in _TOKENS} if records else None, estimated=unpriced)


def _model(rec: CallRecord) -> str:
    """The model the attempt was priced by (``ds_agents.llm`` prices the served model, else the requested one), fit for a
    ``text`` value: the served name is the provider's, and PostgreSQL text holds no NUL and UTF-8 no lone surrogate (each
    becomes ``?``)."""
    return (rec.served_model or rec.requested_model).encode("utf-8", "replace").decode("utf-8").replace("\x00", "?")


def _storable(data: dict[str, Json]) -> dict[str, Json]:
    """``data`` with each top-level value that has no canonical JSON form replaced by a marker that says why; the rest is kept.
    ponytail: the whole value goes, not only the part at fault; replace per entry if drivers return such values routinely."""
    out: dict[str, Json] = {}
    for name, value in data.items():
        try:
            jcs(value)
        except CanonicalizationError as error:
            why = str(error)[:200]
            value = {"unstorable": why} if isinstance(value, dict) else f"unstorable: {why}"
        out[name] = value
    return out


def _summary(rec: CallRecord) -> str:
    return f"{rec.role}: {rec.provider}/{_model(rec)} {'ok' if rec.ok else 'failed'}"[:SUMMARY_LIMIT]
