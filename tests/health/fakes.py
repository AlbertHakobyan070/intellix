"""A fake async connection and pool for the health tests: scripted rows for `read_health`'s statements, every call recorded."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime

NOW = datetime(2026, 11, 5, 9, 8, 7, tzinfo=UTC)


class FakeCursor:
    def __init__(self, rows: list[tuple]) -> None:
        self._rows = rows

    async def fetchone(self) -> tuple:
        return self._rows[0]

    async def fetchall(self) -> list[tuple]:
        return list(self._rows)


class FakeConn:
    """``SELECT now()`` answers ``now``; any other statement answers ``rows``; ``fail`` raises from every execute."""

    def __init__(self, rows: list[tuple] | None = None, *, now: datetime = NOW, fail: Exception | None = None) -> None:
        self.rows, self.now, self.fail = rows or [], now, fail
        self.calls: list[tuple[str, object]] = []

    @asynccontextmanager
    async def transaction(self):
        yield self

    async def execute(self, sql: str, params: object = None) -> FakeCursor:
        self.calls.append((sql, params))
        if self.fail is not None:
            raise self.fail
        return FakeCursor([(self.now,)] if sql == "SELECT now()" else self.rows)


class FakePool:
    def __init__(self, conn: FakeConn) -> None:
        self.conn = conn

    @asynccontextmanager
    async def connection(self):
        yield self.conn
