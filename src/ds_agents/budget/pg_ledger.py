"""PgLedger: the budget ledger persisted in ``core.ledger`` (docs/contracts/M1.md §7; M1-D21, M1-D23, M1-D24, M1-D29).

``RunLedger``'s role (``ds_agents.engines.ledger``) with the numbers in PostgreSQL. Every method takes the caller's connection and
runs inside the caller's (fenced) transaction, so a rollback takes the rows and the events with it; nothing here commits.

* **One lock.** Every method that writes starts with ``SELECT pg_advisory_xact_lock(hashtext('budget'))``; the lock is held until
  the transaction ends, so no other writer's checks and inserts can interleave with this one's. That needs a transaction (an
  autocommit connection outside ``conn.transaction()`` would drop the lock at once) at READ COMMITTED, where each statement sees
  what the previous holder committed; anything else is refused (``BudgetConfigError``). Call the methods inside the fenced
  transaction, after it has locked the run row (§5.6): the lock order is run row, then budget lock.
* **Used** = committed (``phase = 'commit'``) + open reservations (``core.ledger_open``), per scope: a step (the caller's
  ``step_caps``), the run (``core.runs.budget``, else the tier default of ``kinds.d``, never "uncapped"), and for every kind of
  unit ``usd`` (``llm_usd``, ``argus_usd``; M6-D35) the UTC day and month across all runs, the kinds summed together (settings
  ``budget.daily_usd`` and ``budget.monthly_usd``; a row's ``ts`` decides the
  window).
* **Per issue.** ``reserve`` writes one ``reserve`` row per kind; ``commit`` writes the ``commit`` rows and a ``release`` row of
  ``max(0, reserved - actual)`` for every reservation it closes; ``release`` and ``release_calls`` close reservations with their
  full quantity (the terminal transition of an attempt calls ``release_calls``, so no reservation stays open forever).
* **Events** go through ``core.append_event`` (actor ``system``) with the data of §8.3: ``budget.reserved`` (debug; ``used`` and
  ``cap`` are the run's, after the reservation) and ``budget.warning_80`` (warn; ``used`` is the amount after the move that
  crossed). The day and month warnings are checked once per move on the summed amount of its usd kinds and name the move's last
  usd kind with a positive amount (M6-D35, docs/contracts/M6.md Erratum 1), after every kind's step and run warnings.
  Quantities in event data are fixed-point strings with 8 places. ``budget.exhausted`` is the caller's: the refusing
  transaction rolls back.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal

from psycopg import AsyncConnection
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from ds_agents.budget.kinds import LedgerKind, UnknownLedgerKind, load_ledger_kinds
from ds_agents.budget.reservation import CapExceeded, Limit, crossed_80, quantities, quantity, refuse_over_cap, text

__all__ = ["BudgetConfigError", "CapExceeded", "PgLedger", "UnknownLedgerKind"]

_ZERO = Decimal(0)
_LOCK = "SELECT pg_advisory_xact_lock(hashtext('budget')), current_setting('transaction_isolation')"
_ACCOUNT_CAPS = "SELECT key, value FROM core.settings WHERE key IN ('budget.daily_usd', 'budget.monthly_usd')"
_ACCOUNT_USED = """
    SELECT coalesce(sum(qty) FILTER (WHERE ts >= date_trunc('day', now(), 'UTC')), 0), coalesce(sum(qty), 0)
      FROM (SELECT ts, qty FROM core.ledger
             WHERE kind IN (SELECT kind FROM core.ledger_kinds WHERE unit = 'usd') AND phase = 'commit'
               AND ts >= date_trunc('month', now(), 'UTC')
            UNION ALL
            SELECT ts, qty FROM core.ledger_open
             WHERE kind IN (SELECT kind FROM core.ledger_kinds WHERE unit = 'usd')
               AND ts >= date_trunc('month', now(), 'UTC')) u"""
_INSERT = ("INSERT INTO core.ledger (run_id, step_id, call_key, issue, kind, phase, qty, estimated, provider, model, role, "
           "usage, price_ref) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)")
_OPENED = "SELECT run_id, step_id, kind, qty FROM core.ledger_open WHERE call_key = %s AND issue = %s ORDER BY id"
_NO_RECORD = (False, None, None, None, None, None)           # estimated, provider, model, role, usage, price_ref
_RELEASE = """
    INSERT INTO core.ledger (run_id, step_id, call_key, issue, kind, phase, qty)
    SELECT run_id, step_id, call_key, issue, kind, 'release', qty FROM core.ledger_open
     WHERE call_key = ANY(%s) AND (%s::integer IS NULL OR issue = %s) ORDER BY id
    RETURNING kind, qty"""


class BudgetConfigError(RuntimeError):
    """The database or the connection lacks what the budget needs: the run, an account-cap setting, or a READ COMMITTED
    transaction."""


async def _lock(conn: AsyncConnection) -> None:
    cur = await conn.execute(_LOCK)
    isolation = (await cur.fetchone())[1]
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise BudgetConfigError("budget writes need a transaction: an autocommit connection outside conn.transaction() "
                                "releases the lock when the statement ends, so nothing would serialise the writers")
    if isolation != "read committed":
        raise BudgetConfigError(
            f"budget writes need a READ COMMITTED transaction, not {isolation}: the caps are read after the lock, "
            "and a snapshot taken before it would hide what the previous holder committed")


async def _used(conn: AsyncConnection, run_id: str, kinds: list[str], step_id: str | None = None) -> dict[str, Decimal]:
    """Committed plus open-reserved quantity per kind for the run, or for one step of it."""
    if not kinds:
        return {}
    step = "AND step_id = %(step)s" if step_id is not None else ""
    cur = await conn.execute(f"""
        SELECT kind, sum(qty) FROM (
            SELECT kind, qty FROM core.ledger WHERE phase = 'commit' AND run_id = %(run)s AND kind = ANY(%(kinds)s) {step}
            UNION ALL
            SELECT kind, qty FROM core.ledger_open WHERE run_id = %(run)s AND kind = ANY(%(kinds)s) {step}) u
        GROUP BY kind""", {"run": run_id, "kinds": kinds, "step": step_id})
    return dict(await cur.fetchall())


async def _account(conn: AsyncConnection) -> list[Limit]:
    """The day and month limits of every ``usd`` kind, summed together: the account-cap settings against the current UTC day's
    and month's usage."""
    cur = await conn.execute(_ACCOUNT_CAPS)
    caps = dict(await cur.fetchall())
    cur = await conn.execute(_ACCOUNT_USED)
    day, month = await cur.fetchone()
    limits = []
    for scope, key, used in (("day", "budget.daily_usd", day), ("month", "budget.monthly_usd", month)):
        if key not in caps:
            raise BudgetConfigError(f"setting {key} is missing; an account cap is never 'uncapped' (docs/contracts/M1.md §7.2)")
        limits.append(Limit(scope, quantity(caps[key]), used))
    return limits


async def _event(conn: AsyncConnection, run_id: str, kind: str, data: dict, step_id: str | None, level: str) -> None:
    await conn.execute(
        "SELECT core.append_event(p_run => %s, p_kind => %s, p_actor => 'system', p_data => %s, p_step => %s, p_level => %s)",
        (run_id, kind, Jsonb(data), step_id, level))


async def _warn(conn: AsyncConnection, run_id: str, step_id: str | None, kind: str, limit: Limit, used: Decimal) -> None:
    data = {"kind": kind, "scope": limit.scope, "used": text(used), "cap": text(limit.cap)}
    await _event(conn, run_id, "budget.warning_80", data, step_id, "warn")


async def _insert(conn: AsyncConnection, rows: list[tuple]) -> None:
    async with conn.cursor() as cur:
        await cur.executemany(_INSERT, rows)


class PgLedger:
    """The run ledger of ``ds_agents.engines.ledger``, persisted: see the module docstring for the rules every method follows."""

    def __init__(self) -> None:
        self._kinds: Mapping[str, LedgerKind] = load_ledger_kinds()

    # --- reads: no lock, they see what is committed --------------------------------------------------------------------

    async def caps(self, conn: AsyncConnection, run_id: str) -> dict[str, Decimal]:
        """The run's cap for every ledger kind: its own ``core.runs.budget``, else the default of its tier (M1-D23)."""
        cur = await conn.execute("SELECT tier, budget FROM core.runs WHERE id = %s", (run_id,))
        row = await cur.fetchone()
        if row is None:
            raise BudgetConfigError(f"unknown run {run_id!r}")
        tier, budget = row
        caps = {kind: quantity(spec.caps[tier]) for kind, spec in self._kinds.items()}
        caps.update(quantities(self._kinds, budget))           # a key that is not a ledger kind is an UnknownLedgerKind
        return caps

    async def used(self, conn: AsyncConnection, run_id: str) -> dict[str, Decimal]:
        """Committed plus open-reserved quantity per kind (0 for a kind the run never touched)."""
        used = await _used(conn, run_id, list(self._kinds))
        return {kind: used.get(kind, _ZERO) for kind in self._kinds}

    async def remaining(self, conn: AsyncConnection, run_id: str) -> dict[str, Decimal]:
        """``caps - used`` per kind, never below 0 (a commit may overrun its reservation)."""
        caps = await self.caps(conn, run_id)
        used = await self.used(conn, run_id)
        return {kind: max(_ZERO, cap - used[kind]) for kind, cap in caps.items()}

    async def step_remaining(self, conn: AsyncConnection, run_id: str, step_id: str, attempt: int,
                             caps: Mapping[str, Decimal]) -> dict[str, Decimal]:
        """``caps`` minus what every attempt of the step committed and still holds reserved, per kind, never below 0
        (ADR-0008 row 35; M4b Revision 11: as ``reserve``'s step caps and ``runtime._ToolLedger`` sum them, so an attempt-2
        reservation is clamped by what attempt 1 spent). ``attempt`` stays in the signature for its callers. A kind outside
        ``caps`` is not returned; an unknown kind raises ``UnknownLedgerKind``. No lock: a read, as ``remaining`` is."""
        capped = quantities(self._kinds, caps)
        used = await _used(conn, run_id, list(capped), step_id)
        return {kind: max(_ZERO, cap - used.get(kind, _ZERO)) for kind, cap in capped.items()}

    # --- writes: inside the caller's transaction, under the budget lock ----------------------------------------------------

    async def reserve(self, conn: AsyncConnection, *, run_id: str, step_id: str | None, call_key: str, issue: int,
                      estimate: Mapping[str, float | Decimal], step_caps: Mapping[str, float | Decimal] = {}) -> None:
        """Reserve ``estimate`` for issue ``issue`` of ``call_key``, or raise ``CapExceeded`` (the first scope over its cap, in
        the order step, run, day, month) having written nothing."""
        est, scaps = self._checked(estimate, step_id, step_caps)
        kinds = [kind for kind, q in est.items() if q > 0]
        await _lock(conn)
        if not kinds:
            return
        limits = await self._limits(conn, run_id, step_id, kinds, scaps)
        for kind in kinds:
            refuse_over_cap(kind, est[kind], limits[kind])
        usd = [kind for kind in kinds if self._kinds[kind].unit == "usd"]
        if len(usd) > 1:                                   # M6-D35: the day and month caps bind the sum of every usd kind
            account = [x for x in limits[usd[0]] if x.scope in ("day", "month")]
            refuse_over_cap(usd[-1], sum((est[k] for k in usd), _ZERO), account)
        await _insert(conn, [(run_id, step_id, call_key, issue, kind, "reserve", est[kind], *_NO_RECORD) for kind in kinds])
        for kind in kinds:
            run = next(limit for limit in limits[kind] if limit.scope == "run")
            data = {"call_key": call_key, "issue": issue, "kind": kind, "qty": text(est[kind]),
                    "used": text(run.used + est[kind]), "cap": text(run.cap)}
            await _event(conn, run_id, "budget.reserved", data, step_id, "debug")
        for kind in kinds:
            for limit in limits[kind]:
                if limit.scope in ("step", "run") and crossed_80(limit.used, limit.used + est[kind], limit.cap):
                    await _warn(conn, run_id, step_id, kind, limit, limit.used + est[kind])
        if usd:                         # M6-D35 (Erratum 1): the day and month warnings read the summed usd amount, once per move
            total = sum((est[k] for k in usd), _ZERO)
            for limit in limits[usd[-1]]:
                if limit.scope in ("day", "month") and crossed_80(limit.used, limit.used + total, limit.cap):
                    await _warn(conn, run_id, step_id, usd[-1], limit, limit.used + total)

    async def commit(self, conn: AsyncConnection, *, run_id: str, step_id: str | None, call_key: str, issue: int,
                     actual: Mapping[str, float | Decimal], provider: str | None = None, model: str | None = None,
                     role: str | None = None, usage: Mapping[str, int] | None = None, price_ref: str | None = None,
                     estimated: bool = False) -> None:
        """Record what the call really used: a ``commit`` row per kind in ``actual`` (never refused: the money is spent), and a
        ``release`` row of ``max(0, reserved - actual)`` for each reservation of the issue, which the commit closes."""
        act = quantities(self._kinds, actual)
        await _lock(conn)
        before = await self._limits(conn, run_id, step_id, list(act), {})
        cur = await conn.execute(_OPENED, (call_key, issue))
        reserved = await cur.fetchall()
        record = (estimated, provider, model, role, Jsonb(dict(usage)) if usage is not None else None, price_ref)
        await _insert(conn, [(run_id, step_id, call_key, issue, kind, "commit", q, *record) for kind, q in act.items()]
                      + [(run, step, call_key, issue, kind, "release", max(_ZERO, q - act.get(kind, _ZERO)), *_NO_RECORD)
                         for run, step, kind, q in reserved])
        after = await self._limits(conn, run_id, step_id, list(act), {})
        for kind in act:
            for was, now in zip(before[kind], after[kind], strict=True):
                if now.scope in ("step", "run") and crossed_80(was.used, now.used, now.cap):
                    await _warn(conn, run_id, step_id, kind, now, now.used)
        usd = [kind for kind, q in act.items() if q > 0 and self._kinds[kind].unit == "usd"]
        if usd:                         # M6-D35 (Erratum 1): one day and one month warning per move, on the account totals
            for was, now in zip(before[usd[-1]], after[usd[-1]], strict=True):
                if now.scope in ("day", "month") and crossed_80(was.used, now.used, now.cap):
                    await _warn(conn, run_id, step_id, usd[-1], now, now.used)

    async def release(self, conn: AsyncConnection, *, call_key: str, issue: int) -> dict[str, Decimal]:
        """Close every open reservation of ``(call_key, issue)`` with its full quantity; returns what was released per kind."""
        return await self._release(conn, [call_key], issue)

    async def release_calls(self, conn: AsyncConnection, *, call_keys: Sequence[str]) -> dict[str, Decimal]:
        """``release`` for every open issue of each call key (an attempt's terminal transition, M1-D29); the total per kind."""
        return await self._release(conn, list(call_keys), None)

    async def take(self, conn: AsyncConnection, *, run_id: str, step_id: str | None, key: str, kind: str, n: float | Decimal = 1,
                   step_caps: Mapping[str, float | Decimal] = {}) -> None:
        """A keyed counter: ``reserve`` + ``commit`` of ``n`` ``kind`` under issue 1 of ``key`` (64 hex, derived by the caller
        from what it counts). A second ``take`` of the same key and kind does nothing."""
        amount, _ = self._checked({kind: n}, step_id, step_caps)          # bad input is refused before the first statement
        await _lock(conn)
        cur = await conn.execute("SELECT 1 FROM core.ledger WHERE call_key = %s AND issue = 1 AND kind = %s AND phase = 'commit'",
                                 (key, kind))
        if await cur.fetchone() is not None:
            return
        await self.reserve(conn, run_id=run_id, step_id=step_id, call_key=key, issue=1, estimate=amount, step_caps=step_caps)
        await self.commit(conn, run_id=run_id, step_id=step_id, call_key=key, issue=1, actual=amount)

    # --- internals ---------------------------------------------------------------------------------------------------------

    def _checked(self, amounts: Mapping[str, float | Decimal], step_id: str | None,
                 step_caps: Mapping[str, float | Decimal]) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
        """The amounts and step caps as quantities, or ``UnknownLedgerKind`` / ``ValueError``, before any SQL."""
        quantified, caps = quantities(self._kinds, amounts), quantities(self._kinds, step_caps)
        if caps and step_id is None:
            raise ValueError("step_caps need a step_id: a step cap has no scope without one")
        return quantified, caps

    async def _limits(self, conn: AsyncConnection, run_id: str, step_id: str | None, kinds: list[str],
                      step_caps: Mapping[str, Decimal]) -> dict[str, list[Limit]]:
        """For each kind, the caps that apply and what is used under each, in the order they are checked: step (only when the
        caller gave a step cap), run, then day and month for a kind of unit ``usd``."""
        caps = await self.caps(conn, run_id)
        run_used = await _used(conn, run_id, kinds)
        capped = [kind for kind in kinds if kind in step_caps]
        step_used = await _used(conn, run_id, capped, step_id)
        usd = [kind for kind in kinds if self._kinds[kind].unit == "usd"]
        account = await _account(conn) if usd else []
        limits: dict[str, list[Limit]] = {}
        for kind in kinds:
            limits[kind] = [Limit("step", step_caps[kind], step_used.get(kind, _ZERO))] if kind in step_caps else []
            limits[kind].append(Limit("run", caps[kind], run_used.get(kind, _ZERO)))
            if kind in usd:
                limits[kind].extend(account)
        return limits

    async def _release(self, conn: AsyncConnection, call_keys: list[str], issue: int | None) -> dict[str, Decimal]:
        if not call_keys:
            return {}
        await _lock(conn)
        cur = await conn.execute(_RELEASE, (call_keys, issue, issue))
        released: dict[str, Decimal] = {}
        for kind, q in await cur.fetchall():
            released[kind] = released.get(kind, _ZERO) + q
        return released
