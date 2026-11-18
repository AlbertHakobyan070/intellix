"""The Agent Studio's service: the api-side fold of the runs in scope (docs/contracts/M7.md section 9.2, M7-D21;
docs/AGENT_STUDIO.md section 6, P8; M7-8). `api/studio.py`'s `setup` starts one per api process (M7-9).

What M7-9 calls (nothing here needs an edit for it):
- `service = StudioService(conninfo)`; `await service.start()` (the connection, the first fold, the loop task);
  `await service.close()`. `start` raises what the database raises: no service without its first fold.
- `service.snapshot(scope) -> StudioSnapshot`: the room now, its `cursor` set (section 9.3's `GET /api/studio`).
- `service.poll(scope, after) -> StudioPoll`: the deltas after the cursor `after` when it can be resumed, else a fresh
  snapshot (`GET /api/studio?after=`).
- `service.subscribe(scope, after=None) -> Subscription`: `.snapshot` is the first frame, or None when `after`
  (`Last-Event-ID`) was resumed; `await .get()` is the next `StudioDelta` (the missed ones first); `.close()` ends it.
  `get` raises `StudioLagged` when its reader fell a whole window behind (the client reconnects) and `StudioClosed`
  after `close` or when the service stopped.
- `service.withhold(run_ids)` and `service.release(run_ids)`: notes are withheld for a run on top of its plan's own
  `local_only` from `withhold` until `release` names it (section 9.3: the api re-reads each run's effective policy every
  15 s). Per run and additive, so a stream that checks one scope never brings back the notes of a run it did not check:
  call `withhold` for each run found `local_only` and `release` only for a run found not to be. A run that leaves the
  scope is forgotten. A change is a step like any other: presence deltas, note None. Fail closed: both drop the notes the
  run kept (`projector.blank_notes`), so after `release` a run shows only the notes written after it. Both take a
  collection of run ids: one id as a string raises `TypeError`, an element that is not a run id `ValueError`.
- `service.healthy`, `service.counters()`: for the api's health item.
- Calls on a service that was not started raise `StudioNotStarted`; on a closed one, `StudioClosed`.

Contract:
- Scope: the runs `core.runs` names as non-terminal, or ended less than 10 minutes ago by the database clock; a run
  that leaves the scope is dropped with its plans (`run_removed`). New runs come from `core.runs`.
- Each run is folded in `seq` order from its own `state.last_seq(run)` with `read_events` (M7-D21: never by `events.id`,
  so an event that commits after another run's larger id is not skipped). A `run_events` notification's `<run>:<seq>` is a
  hint that names the run to read; a payload that is not one is ignored; one that names a run not in scope re-reads
  `core.runs`. Every 5 s (`REREAD_S`) the scope and every run in it are read again: a lost notification costs at most 5 s.
  A re-read yields to the event loop between two runs.
- A step is one folded event of a batch of at most `EMIT_EACH` (20) rows, a whole longer batch (folded, then one step:
  the deltas are a diff of snapshots, so the end is the same, with fewer deltas and one render per scope), one tick of the
  instant, one dropped run or one change of the withheld set. For each scope
  that was asked for (the last `MAX_SCOPES`, and every scope with a subscriber) the step's deltas are
  `projector.diff(snapshot before, snapshot after)`, and each delta gets the next `<epoch>.<n>`: `epoch` is 8 random hex
  characters per service, `n` counts every delta of every scope. The last 2,000 deltas (`WINDOW`) are kept.
- A cursor resumes in a scope when it is `<this epoch>.<n>`, `n` is not above the last number given, every delta after
  `n` is still in the window, and the scope has been kept since `n`. Anything else gets a snapshot. A cursor belongs to
  the scope it was given for.
- `at` is the database clock: `clock_timestamp()` sampled at start and every 60 s (`CLOCK_SAMPLE_S`), plus the monotonic
  time since the sample (P8). No wall clock is read. The instant never goes back; it moves at every call and every turn
  of the loop (`TICK_S`), which is what ends a `done` window with no event.
- Once a run's notes stop being shown (`withhold`, a `local_only` revision, a revision that cannot be read, the run
  dropped), the note text it already sent is taken out of the window and out of every subscription's waiting deltas: a
  resume from an older cursor gets those presence deltas with note None.
- Nothing degrades silently. A lost connection is logged once, counted (`studio_connection_lost`), shown as the banner
  `studio_stale` in every snapshot until the service is back, and retried every 5 s; the per-run cursors make the catch-up
  gapless. A plan revision that cannot be read (its `ir` does not decode or does not validate) is logged, counted
  (`studio_plans_unreadable`) and not shown (the projector counts its step events, and withholds the run's notes). An
  unexpected error in the loop is logged and closes the service.
- One run never stops the others. Any error but the database's (`psycopg.Error`, `OSError`) raised while reading or
  folding one run's rows (a row that does not validate, a decoder's refusal, the fold itself) stops that run's fold at the
  row before it: logged once with the run, the seq and the error's class, counted (`studio_rows_unreadable`), shown as the
  banner `studio_events_unreadable` in every scope that holds the run (for a run stopped at its first row: scope all, its
  run's and its project's), and read again at each re-read. A handler that raises on an event is the projector's
  (`studio_bad_events`).
- No log line holds a conninfo, an event's data or an error's message: the error's class, and for the loop's stop the
  place it was raised (file, function, line).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
import time
import traceback
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

import psycopg
from psycopg import sql

from ds_agents.db.pool import connect
from ds_agents.events.listen import CHANNEL, read_events
from ds_agents.plan.ir import PlanRevision
from ds_agents.studio import projector
from ds_agents.studio.models import StudioDelta, StudioPoll, StudioScope, StudioSnapshot

__all__ = ["STALE", "UNREADABLE", "StudioClosed", "StudioError", "StudioLagged", "StudioNotStarted", "StudioService",
           "Subscription"]

log = logging.getLogger("ds_agents.studio")

APPLICATION_NAME = "dsa-studio"
WINDOW = 2000                 # deltas kept for resume (section 9.2)
REREAD_S = 5.0                # every run in scope is read again; also the wait before a reconnect
CLOCK_SAMPLE_S = 60.0         # P8
KEEP_ENDED_S = 600.0          # a run stays 10 minutes after it ends (AGENT_STUDIO.md:304-305)
TICK_S = 1.0                  # ponytail: a timed window (done 4 s, handoff 1.6 s) ends up to 1 s late; wake at the next
#                               expiry instead if that ever shows
MAX_SCOPES = 16               # scopes without a subscriber kept for resume, least recently asked dropped first
BATCH = 500
EMIT_EACH = 20                # a batch of at most this many rows is one step per event; a longer one is one step
STALE = "studio_stale"        # the banner while the database connection is lost
UNREADABLE = "studio_events_unreadable"     # the banner while a run in the scope has an event row that does not validate

_CURSOR = re.compile(r"([0-9a-f]{8})\.(0|[1-9][0-9]{0,17})")
_RUN_ID = re.compile(r"run_[0-9A-HJKMNP-TV-Z]{26}")
_PLAN_KINDS = ("run.planned", "plan.revision_applied")          # the kinds whose fold reads the plan index
_RUNS = ("SELECT id, project_id FROM core.runs WHERE status NOT IN ('completed', 'failed', 'cancelled') "
         "OR COALESCE(finished_at, updated_at) > now() - make_interval(secs => %s) ORDER BY created_at, id")
# ir as text, decoded here row by row: a revision the decoder refuses is that revision's, never the fetch's
_PLANS = "SELECT revision, ir::text FROM core.plan_revisions WHERE run_id = %s AND NOT (revision = ANY(%s)) ORDER BY revision"


class StudioError(RuntimeError):
    """The studio service cannot answer."""


class StudioNotStarted(StudioError):
    """The service was asked before `start` (or `open`) finished."""


class StudioClosed(StudioError):
    """The service, or this subscription, is closed."""


class StudioLagged(StudioError):
    """The subscription's reader fell a whole window behind: reconnect (a snapshot, or a resume)."""


class Subscription:
    """The deltas of one scope for one reader; made by `StudioService.subscribe`."""

    def __init__(self, service: StudioService, scope: StudioScope, snapshot: StudioSnapshot | None,
                 missed: Iterable[StudioDelta]) -> None:
        self.scope, self.snapshot = scope, snapshot
        self._service, self._items, self._wake = service, deque(missed), asyncio.Event()
        self._error: StudioError | None = None

    async def get(self) -> StudioDelta:
        """The next delta; waits for one. `StudioLagged` or `StudioClosed` once the subscription has ended."""
        while True:
            if self._error is not None:
                raise self._error
            if self._items:
                return self._items.popleft()
            self._wake.clear()
            await self._wake.wait()

    def pending(self) -> list[StudioDelta]:
        """The deltas waiting now, without waiting for more."""
        if self._error is not None:
            raise self._error
        items = list(self._items)
        self._items.clear()
        return items

    def close(self) -> None:
        self._end(StudioClosed("the subscription is closed"))

    def _end(self, error: StudioError) -> None:
        if self._error is None:
            self._error = error
            self._items.clear()
            self._service._subs.discard(self)
            self._wake.set()

    def _push(self, delta: StudioDelta, limit: int) -> None:
        if len(self._items) >= limit:
            self._end(StudioLagged("the reader is a whole window behind"))
            return
        self._items.append(delta)
        self._wake.set()


def _run_ids(run_ids: Iterable[str]) -> frozenset[str]:
    """The run ids of `withhold` or `release`: one id as a string is a TypeError, anything that is not a run id a ValueError."""
    if isinstance(run_ids, str | bytes):
        raise TypeError("withhold and release take a collection of run ids, not one id as a string")
    runs = frozenset(run_ids)
    if not all(isinstance(run, str) and _RUN_ID.fullmatch(run) for run in runs):
        raise ValueError("withhold and release take run ids (run_ followed by 26 Crockford characters)")
    return runs


def _without_notes(delta: StudioDelta, runs: frozenset[str]) -> StudioDelta:
    """The delta with the notes of `runs` taken out of its presence."""
    presence = delta.presence
    if presence is None or not any(a.note is not None and a.run_id in runs for a in presence.activities):
        return delta
    activities = tuple(a.model_copy(update={"note": None}) if a.run_id in runs else a for a in presence.activities)
    return delta.model_copy(update={"presence": presence.model_copy(update={"activities": activities})})


@dataclass
class _View:
    snapshot: StudioSnapshot        # the scope's snapshot after the last step (cursor "")
    since: int                      # the last number given when the scope began to be kept


class StudioService:
    """See the module docstring. `monotonic` and `window` are for tests."""

    def __init__(self, conninfo: str, *, monotonic: Callable[[], float] = time.monotonic, window: int = WINDOW) -> None:
        self.epoch = secrets.token_hex(4)
        self._conninfo, self._mono, self._window = conninfo, monotonic, window
        self._conn: psycopg.AsyncConnection | None = None
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self._state = projector.EMPTY
        self._plans: dict[str, dict[int, PlanRevision]] = {}
        self._bad_plans: set[tuple[str, int]] = set()
        self._in_scope: set[str] = set()
        self._project_of: dict[str, str] = {}                    # run -> project, for the runs in scope
        self._withheld: frozenset[str] = frozenset()
        self._noted: frozenset[str] = frozenset()                # the runs whose notes the last step showed
        self._bad_rows: set[str] = set()                         # the runs stopped at an event row that does not validate
        self._clock: tuple[datetime, float] | None = None       # (the database's time, the monotonic time) of the sample
        self._scanned = self._retry_at = 0.0
        self._n = self._floor = 0                                # the last number given; the newest number out of the window
        self._deltas: deque[tuple[int, StudioScope, StudioDelta]] = deque()
        self._views: dict[StudioScope, _View] = {}               # least recently asked first
        self._subs: set[Subscription] = set()
        self._lost = self._unreadable = self._rows_unreadable = 0

    # --- what the api reads --------------------------------------------------------------------------------------------------

    @property
    def healthy(self) -> bool:
        return self._conn is not None and not self._closed

    @property
    def state(self) -> projector.StudioState:
        return self._state

    @property
    def plans(self) -> projector.PlanIndex:
        return self._plans

    def counters(self) -> dict[str, int]:
        return {**self._state.counters(), "studio_plans_unreadable": self._unreadable, "studio_connection_lost": self._lost,
                "studio_rows_unreadable": self._rows_unreadable}

    def instant(self) -> datetime:
        """The database's time: the last sample plus the monotonic time since (P8)."""
        self._require()
        at, mono = self._clock
        return at + timedelta(seconds=self._mono() - mono)

    def snapshot(self, scope: StudioScope) -> StudioSnapshot:
        self._advance()
        return self._view(scope).snapshot.model_copy(update={"cursor": self._cursor()})

    def poll(self, scope: StudioScope, after: str) -> StudioPoll:
        self._advance()
        missed = self._resume(scope, after)
        if missed is None:
            fresh = self.snapshot(scope)
            return StudioPoll(cursor=fresh.cursor, snapshot=fresh, deltas=())
        return StudioPoll(cursor=self._cursor(), snapshot=None, deltas=missed)

    def subscribe(self, scope: StudioScope, after: str | None = None) -> Subscription:
        self._advance()
        missed = None if after is None else self._resume(scope, after)
        sub = Subscription(self, scope, self.snapshot(scope) if missed is None else None, missed or ())
        self._view(scope)
        self._subs.add(sub)
        return sub

    def withhold(self, run_ids: Iterable[str]) -> None:
        """Withhold the notes of these runs until `release` names them (the others stay as they are); the notes kept go."""
        runs = _run_ids(run_ids)
        self._state = projector.blank_notes(self._state, runs)
        self._set_withheld(self._withheld | runs)

    def release(self, run_ids: Iterable[str]) -> None:
        """These runs' notes follow their plan's policy again, from the next note on: those written while withheld go."""
        runs = _run_ids(run_ids) & self._withheld
        self._state = projector.blank_notes(self._state, runs)
        self._set_withheld(self._withheld - runs)

    def _set_withheld(self, runs: frozenset[str]) -> None:
        if runs != self._withheld:
            self._withheld = runs
            if self._clock is not None:
                self._emit()

    # --- the life cycle ------------------------------------------------------------------------------------------------------

    async def open(self) -> None:
        """Connect, listen, sample the clock and fold every run in scope. `start` is this plus the loop."""
        if self._closed:
            raise StudioClosed("the studio service is closed")
        await self._connect()
        self._advance()

    async def start(self) -> None:
        await self.open()
        self._task = asyncio.create_task(self._loop(), name=APPLICATION_NAME)

    async def close(self) -> None:
        self._closed = True
        task, self._task = self._task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for sub in list(self._subs):
            sub._end(StudioClosed("the studio service is closed"))
        conn, self._conn = self._conn, None
        if conn is not None:
            with contextlib.suppress(psycopg.Error, OSError):
                await conn.close()

    async def _loop(self) -> None:
        try:
            while True:
                await self.turn()
        except Exception as e:                                   # a bug, not the database: stop answering rather than go stale
            at = traceback.extract_tb(e.__traceback__)[-1]       # where, never the message: it can quote an event's data
            log.critical("studio: the service stopped on an unexpected error (%s at %s, %s, line %s)", type(e).__name__,
                         at.filename.replace("\\", "/").rpartition("/")[2], at.name, at.lineno)
            await self.close()

    async def turn(self, wait_s: float = TICK_S) -> None:
        """One turn of the loop: wait up to `wait_s` for a notification, read what is due, move the instant."""
        self._require()
        try:
            if self._conn is None:
                if self._mono() < self._retry_at:
                    await asyncio.sleep(wait_s)
                else:
                    await self._connect()
                    self._emit()                                 # the banner goes
            else:
                await self._read_due(self._conn, await self._hints(self._conn, wait_s))
        except (psycopg.Error, OSError) as e:
            await self._lose(e)
        self._advance()

    # --- the database --------------------------------------------------------------------------------------------------------

    async def _connect(self) -> None:
        conn = await connect(self._conninfo, autocommit=True, application_name=APPLICATION_NAME)
        try:
            await conn.execute(sql.SQL("LISTEN {}").format(sql.Identifier(CHANNEL)))     # before the first read
            await self._sample_clock(conn)
            await self._scan(conn)
        except BaseException:
            await conn.close()
            raise
        self._conn = conn

    async def _lose(self, error: Exception) -> None:
        conn, self._conn = self._conn, None
        self._retry_at = self._mono() + REREAD_S
        if conn is None:                                         # a reconnect that failed: already declared
            return
        with contextlib.suppress(psycopg.Error, OSError):
            await conn.close()
        self._lost += 1
        log.warning("studio: the database connection is lost (%s); the view is stale until it is back",
                    type(error).__name__)
        if self._clock is not None:
            self._emit()                                         # the banner

    async def _sample_clock(self, conn: psycopg.AsyncConnection) -> None:
        cur = await conn.execute("SELECT clock_timestamp()")
        (at,) = await cur.fetchone()
        self._clock = (at, self._mono())

    async def _hints(self, conn: psycopg.AsyncConnection, wait_s: float) -> set[str]:
        """The runs named by the notifications waiting, or by the first to arrive within `wait_s`."""
        runs: set[str] = set()
        async for notify in conn.notifies(timeout=wait_s, stop_after=1):
            run, _, seq = notify.payload.rpartition(":")
            if _RUN_ID.fullmatch(run) and seq.isdigit():         # anything else is not a hint; the re-read covers it
                runs.add(run)
        return runs

    async def _read_due(self, conn: psycopg.AsyncConnection, hinted: set[str]) -> None:
        now = self._mono()
        if now - self._clock[1] >= CLOCK_SAMPLE_S:
            await self._sample_clock(conn)
        if now - self._scanned >= REREAD_S or not hinted <= self._in_scope:
            await self._scan(conn)
        else:
            for run in sorted(hinted):
                await self._read(conn, run)

    async def _scan(self, conn: psycopg.AsyncConnection) -> None:
        """Read the scope from core.runs, then every run in it; drop the runs that left."""
        cur = await conn.execute(_RUNS, (KEEP_ENDED_S,))
        self._project_of = dict(await cur.fetchall())
        runs = list(self._project_of)
        for run in runs:
            await self._read(conn, run)
            await asyncio.sleep(0)                               # the api's other work between two runs' folds
        self._in_scope = set(runs)
        self._bad_rows &= self._in_scope
        for run in [run for run in self._state.runs if run not in self._in_scope]:
            self._state, _ = projector.drop_run(self._state, run)
            self._withheld -= {run}
            self._emit()
        for run in [run for run in self._plans if run not in self._in_scope]:
            del self._plans[run]
        self._bad_plans = {bad for bad in self._bad_plans if bad[0] in self._in_scope}
        self._scanned = self._mono()

    async def _read(self, conn: psycopg.AsyncConnection, run: str) -> None:
        """Fold the run's events after its own cursor (M7-D21), up to a row that cannot be read or folded."""
        limit = BATCH
        while True:
            events, error, start = [], None, self._state
            try:
                events = await read_events(conn, run, after_seq=self._state.last_seq(run), limit=limit)
                if any(event.kind in _PLAN_KINDS for event in events):
                    await self._load_plans(conn, run)
            except (psycopg.Error, OSError):
                raise                                            # the database's: turn declares it
            except Exception as e:                               # this run's rows: never the other runs' (a bad row, a decoder)
                events, error = [], e                            # nothing of this read is folded (not without its plans)
            for event in events:
                try:
                    state = projector.advance(self._state, event, self._plans)
                except Exception as e:                           # the fold stops at this event; the ones before it stay
                    error = e
                    break
                if state is not self._state:
                    self._state = state
                    if len(events) <= EMIT_EACH:
                        self._emit()
            if len(events) > EMIT_EACH and self._state is not start:
                self._emit()                                     # a long batch: one step at its end, a diff of the snapshots
            if error is not None:
                if limit > 1:                                    # row by row: fold the ones before it
                    limit = 1
                    continue
                self._row_unreadable(run, error)
                return
            if len(events) < limit:
                if run in self._bad_rows:
                    self._bad_rows.discard(run)
                    self._emit()                                 # the banner goes
                return

    def _row_unreadable(self, run: str, error: Exception) -> None:
        if run not in self._bad_rows:
            self._bad_rows.add(run)
            self._rows_unreadable += 1
            log.error("studio: the event after seq %s of %s cannot be read (%s); the run's view stops there",
                      self._state.last_seq(run), run, type(error).__name__)
            self._emit()                                         # the banner

    async def _load_plans(self, conn: psycopg.AsyncConnection, run: str) -> None:
        have = self._plans.setdefault(run, {})
        seen = [*have, *(revision for bad, revision in self._bad_plans if bad == run)]
        cur = await conn.execute(_PLANS, (run, seen))
        for revision, ir in await cur.fetchall():
            try:
                have[revision] = PlanRevision.model_validate(json.loads(ir))      # psycopg's own jsonb loader: json.loads
            except Exception as e:                               # does not validate, or the decoder refuses it
                self._bad_plans.add((run, revision))
                self._unreadable += 1
                log.warning("studio: plan revision %s of %s cannot be read (%s); its steps are not shown", revision, run,
                            type(e).__name__)

    # --- steps, cursors, the window ------------------------------------------------------------------------------------------

    def _require(self) -> None:
        if self._closed:
            raise StudioClosed("the studio service is closed")
        if self._clock is None:
            raise StudioNotStarted("the studio service has not folded its first runs yet")

    def _cursor(self) -> str:
        return f"{self.epoch}.{self._n}"

    def _advance(self) -> None:
        """Move the instant to the database's time, never back; a step when it moved."""
        at = self.instant()
        if self._state.at is None or at > self._state.at:
            self._state = replace(self._state, at=at)
            self._emit()

    def _render(self, scope: StudioScope) -> StudioSnapshot:
        snapshot = projector.snapshot(self._state, self._state.at, scope, withhold_notes=self._withheld)
        shown = {chip.run_id for chip in snapshot.runs}
        named = [UNREADABLE] if any(run in shown or (run not in self._state.runs and scope.run_id in (None, run)
                                                     and scope.project in (None, self._project_of.get(run)))
                                    for run in self._bad_rows) else []
        named += [] if self._conn is not None else [STALE]
        return snapshot.model_copy(update={"banners": (*snapshot.banners, *named)}) if named else snapshot

    def _emit(self) -> None:
        """One step: for each scope kept, number the deltas from its last snapshot to its new one and hand them out."""
        if self._state.at is None:
            return
        for scope, view in self._views.items():
            before, view.snapshot = view.snapshot, self._render(scope)
            for delta in projector.diff(before, view.snapshot):
                self._n += 1
                delta = delta.model_copy(update={"cursor": self._cursor()})
                self._deltas.append((self._n, scope, delta))
                if len(self._deltas) > self._window:
                    self._floor = self._deltas.popleft()[0]
                for sub in [sub for sub in self._subs if sub.scope == scope]:
                    sub._push(delta, self._window)
        noted = self._state.noted(self._withheld)
        gone, self._noted = self._noted - noted, noted
        if gone:                                                 # what was sent before stays resumable, without the text
            self._deltas = deque((n, scope, _without_notes(delta, gone)) for n, scope, delta in self._deltas)
            for sub in self._subs:
                sub._items = deque(_without_notes(delta, gone) for delta in sub._items)

    def _view(self, scope: StudioScope) -> _View:
        """The scope's view, made at its first request; the least recently asked without a subscriber go past MAX_SCOPES."""
        view = self._views.pop(scope, None) or _View(self._render(scope), self._n)
        self._views[scope] = view
        subscribed = {sub.scope for sub in self._subs}
        for old in [s for s in self._views if s != scope and s not in subscribed][:max(0, len(self._views) - MAX_SCOPES)]:
            del self._views[old]
        return view

    def _resume(self, scope: StudioScope, after: str) -> tuple[StudioDelta, ...] | None:
        """The deltas of `scope` after the cursor, or None when it cannot be resumed (the module docstring's rule)."""
        match, view = _CURSOR.fullmatch(after), self._views.get(scope)
        if match is None or match[1] != self.epoch or view is None:
            return None
        n = int(match[2])
        self._views[scope] = self._views.pop(scope)              # asked for: the most recent
        if not max(self._floor, view.since) <= n <= self._n:
            return None
        return tuple(delta for number, kept, delta in self._deltas if number > n and kept == scope)
