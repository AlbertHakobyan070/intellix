"""Recorder (contract §5.3): the one place every prototype writes its evidence rows.

`conn` lets a prototype put a charge, write or effect in its own transaction. The harness adds no uniqueness
anywhere, so a double charge or a duplicate effect shows up as two rows instead of being hidden.
Timestamps: PgRecorder uses the database clock; MemoryRecorder an injectable clock.
"""
from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol

from .digest import sha256_hex
from .rows import CallRow, DriveRow, EffectRow, LedgerRow, RevisionRow, Rows, StepEventRow, WriteRow

Event = Literal["started", "finished", "gate_waiting", "gate_resolved"]


class Recorder(Protocol):
    def record_call(self, run_id: str, call_key: str, step_id: str, seq: int, worker_id: str) -> None: ...
    def charge(self, run_id: str, call_key: str, usd: Decimal, worker_id: str, *, conn: Any = None) -> None: ...
    def write_artifact(self, run_id: str, revision: int, step_id: str, attempt: int, name: str,
                       data: bytes, worker_id: str, *, conn: Any = None) -> str: ...
    def commit_revision(self, run_id: str, revision: int, steps: list[str]) -> None: ...
    def step_event(self, run_id: str, step_id: str, attempt: int, event: Event, worker_id: str) -> None: ...
    def drive(self, run_id: str, worker_id: str) -> AbstractContextManager[None]: ...
    def effect(self, run_id: str, effect_key: str, worker_id: str, *, conn: Any = None) -> None: ...


def _is_drive_of(drive_worker: str, worker_id: str) -> bool:
    """A drive belongs to `worker_id` when it is logged as that id or as `worker_id@...` (the reconciler's identity
    `worker@host:pid:epoch`); `c6-w1` matches `c6-w1@h:1:2`, not `c6-w10@h:1:2`."""
    return drive_worker == worker_id or drive_worker.startswith(worker_id + "@")


def _put_file(art_dir: Path | None, run_id: str, name: str, data: bytes) -> None:
    if art_dir is None:
        return
    target = Path(art_dir) / run_id / name
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)


class MemoryRecorder:
    """Hermetic recorder; thread-safe. Also offers snapshot() and close_drives() like PgRecorder."""

    def __init__(self, art_dir: Path | None = None, clock: Callable[[], datetime] | None = None):
        self.art_dir = art_dir
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.RLock()
        self._n = 0
        self._rows = Rows()

    def _id(self) -> int:
        self._n += 1
        return self._n

    def record_call(self, run_id, call_key, step_id, seq, worker_id):
        with self._lock:
            self._rows.calls.append(CallRow(self._id(), run_id, call_key, step_id, seq, worker_id, self._clock()))

    def charge(self, run_id, call_key, usd, worker_id, *, conn=None):
        with self._lock:
            self._rows.ledger.append(LedgerRow(self._id(), run_id, call_key, Decimal(usd), worker_id, self._clock()))

    def write_artifact(self, run_id, revision, step_id, attempt, name, data, worker_id, *, conn=None):
        sha = sha256_hex(data)
        _put_file(self.art_dir, run_id, name, data)
        with self._lock:
            self._rows.writes.append(
                WriteRow(self._id(), run_id, revision, step_id, attempt, name, sha, worker_id, self._clock()))
        return sha

    def commit_revision(self, run_id, revision, steps):
        with self._lock:
            self._rows.revisions.append(RevisionRow(run_id, revision, tuple(steps), self._clock()))

    def step_event(self, run_id, step_id, attempt, event, worker_id):
        with self._lock:
            self._rows.events.append(StepEventRow(self._id(), run_id, step_id, attempt, event, worker_id, self._clock()))

    @contextmanager
    def drive(self, run_id: str, worker_id: str) -> Iterator[None]:
        with self._lock:
            row = DriveRow(self._id(), run_id, worker_id, self._clock())
            self._rows.drives.append(row)
        try:
            yield
        finally:
            with self._lock:
                ds = self._rows.drives
                i = next(i for i, d in enumerate(ds) if d.id == row.id)
                if ds[i].ended_at is None:  # close_drives may have ended it already; never extend an ended span
                    ds[i] = replace(ds[i], ended_at=self._clock())

    def effect(self, run_id, effect_key, worker_id, *, conn=None):
        with self._lock:
            self._rows.effects.append(EffectRow(self._id(), run_id, effect_key, worker_id, self._clock()))

    def close_drives(self, worker_id: str, *, run_id: str | None = None) -> None:
        """End the open drives of `worker_id` (also logged as `worker_id@...`), optionally of one run only.

        The runner calls it when it sees a worker process die. The reconciler's claimant calls it, with `run_id`, to end
        the drive of the epoch it supersedes: a fenced predecessor can no longer commit anything for that run."""
        with self._lock:
            now = self._clock()
            ds = self._rows.drives
            for i, d in enumerate(ds):
                if _is_drive_of(d.worker_id, worker_id) and d.ended_at is None and run_id in (None, d.run_id):
                    ds[i] = replace(d, ended_at=now)

    def snapshot(self, run_id: str) -> Rows:
        with self._lock:
            r = self._rows
            return Rows(*([x for x in rows if x.run_id == run_id]
                          for rows in (r.calls, r.ledger, r.writes, r.revisions, r.events, r.drives, r.effects)))


class PgRecorder:
    """psycopg-backed recorder (lazy import). conn=None means: its own autocommit connection per call."""

    def __init__(self, url: str, art_dir: Path | None = None):
        self.url = url
        self.art_dir = art_dir

    @classmethod
    def from_env(cls) -> PgRecorder:
        art = os.environ.get("BAKEOFF_ART_DIR")
        return cls(os.environ["BAKEOFF_DB_URL"], Path(art) if art else None)

    def _connect(self):
        import psycopg  # lazy: hermetic tests and src never need it

        return psycopg.connect(self.url, autocommit=True)

    def _exec(self, sql: str, params: tuple, conn: Any = None) -> None:
        if conn is not None:
            conn.execute(sql, params)
            return
        with self._connect() as c:
            c.execute(sql, params)

    def record_call(self, run_id, call_key, step_id, seq, worker_id):
        self._exec("INSERT INTO bakeoff.calls (run_id, call_key, step_id, seq, worker_id) VALUES (%s,%s,%s,%s,%s)",
                   (run_id, call_key, step_id, seq, worker_id))

    def charge(self, run_id, call_key, usd, worker_id, *, conn=None):
        self._exec("INSERT INTO bakeoff.ledger (run_id, call_key, usd, worker_id) VALUES (%s,%s,%s,%s)",
                   (run_id, call_key, Decimal(usd), worker_id), conn)

    def write_artifact(self, run_id, revision, step_id, attempt, name, data, worker_id, *, conn=None):
        sha = sha256_hex(data)
        _put_file(self.art_dir, run_id, name, data)
        self._exec("INSERT INTO bakeoff.writes (run_id, revision, step_id, attempt, name, sha256, worker_id)"
                   " VALUES (%s,%s,%s,%s,%s,%s,%s)", (run_id, revision, step_id, attempt, name, sha, worker_id), conn)
        return sha

    def commit_revision(self, run_id, revision, steps):
        self._exec("INSERT INTO bakeoff.revisions (run_id, revision, steps) VALUES (%s,%s,%s)",
                   (run_id, revision, list(steps)))

    def step_event(self, run_id, step_id, attempt, event, worker_id):
        self._exec("INSERT INTO bakeoff.step_events (run_id, step_id, attempt, event, worker_id) VALUES (%s,%s,%s,%s,%s)",
                   (run_id, step_id, attempt, event, worker_id))

    @contextmanager
    def drive(self, run_id: str, worker_id: str) -> Iterator[None]:
        with self._connect() as c:
            drive_id = c.execute("INSERT INTO bakeoff.drives (run_id, worker_id) VALUES (%s,%s) RETURNING id",
                                 (run_id, worker_id)).fetchone()[0]
            try:
                yield
            finally:
                # never extend a span close_drives already ended
                c.execute("UPDATE bakeoff.drives SET ended_at = clock_timestamp() WHERE id = %s AND ended_at IS NULL",
                          (drive_id,))

    def effect(self, run_id, effect_key, worker_id, *, conn=None):
        self._exec("INSERT INTO bakeoff.effects (run_id, effect_key, worker_id) VALUES (%s,%s,%s)",
                   (run_id, effect_key, worker_id), conn)

    def close_drives(self, worker_id: str, *, run_id: str | None = None) -> None:
        """End the open drives of `worker_id` (also logged as `worker_id@...`), optionally of one run only.

        The runner calls it when it sees a worker process die. The reconciler's claimant calls it, with `run_id`, to end
        the drive of the epoch it supersedes: a fenced predecessor can no longer commit anything for that run."""
        sql = ("UPDATE bakeoff.drives SET ended_at = clock_timestamp() "
               "WHERE (worker_id = %s OR starts_with(worker_id, %s || '@')) AND ended_at IS NULL")
        params: tuple = (worker_id, worker_id)
        if run_id is not None:
            sql, params = sql + " AND run_id = %s", (*params, run_id)
        self._exec(sql, params)

    def snapshot(self, run_id: str) -> Rows:
        def q(table: str, cols: str, cls, order: str = "id"):
            with self._connect() as c:
                return [cls(*r) for r in c.execute(
                    f"SELECT {cols} FROM bakeoff.{table} WHERE run_id = %s ORDER BY {order}", (run_id,)).fetchall()]

        rev = q("revisions", "run_id, revision, steps, committed_at", lambda *a: RevisionRow(a[0], a[1], tuple(a[2]), a[3]),
                "revision")
        return Rows(
            calls=q("calls", "id, run_id, call_key, step_id, seq, worker_id, at", CallRow),
            ledger=q("ledger", "id, run_id, call_key, usd, worker_id, at", LedgerRow),
            writes=q("writes", "id, run_id, revision, step_id, attempt, name, sha256, worker_id, at", WriteRow),
            revisions=rev,
            events=q("step_events", "id, run_id, step_id, attempt, event, worker_id, at", StepEventRow),
            drives=q("drives", "id, run_id, worker_id, started_at, ended_at", DriveRow),
            effects=q("effects", "id, run_id, effect_key, worker_id, at", EffectRow),
        )
