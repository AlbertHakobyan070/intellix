"""The pre-registration fact `rows_seen_before_lock` (docs/contracts/M7.md section 32.9; M4b Revision 30 item 4; UX-9).

Contract:
- `rows_seen_before_lock(conn, *, run_id, inputs)` is the sorted names of the `inputs` whose sha256 has a `data.rows_viewed`
  event (written only by `core.record_rows_viewed`, migration 0072) of any run in any project, with `ts` before the run's first
  `core.plan_revisions.locked_at`; with no locked revision, or `run_id` None (the compile preview), an event at any time counts.
  Two inputs of one blob are both named. No inputs: `()` and no query.
- Every caller that builds a `CompileRequest` for a run passes the result as `CompileRequest.rows_seen_before_lock`; the
  compiler copies it into the confirmatory `Preregistration` and reads no table itself (it stays pure).
- One read, no write, no lock; the database clock decides "before". A log line never holds a hash or a name (it logs nothing).
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.plan.ir import RunInput

__all__ = ["rows_seen_before_lock"]

_SEEN = ("SELECT DISTINCT data ->> 'sha256' FROM core.events WHERE kind = 'data.rows_viewed' "
         "AND data ->> 'sha256' = ANY(%s) AND ts < coalesce("
         "(SELECT min(locked_at) FROM core.plan_revisions WHERE run_id = %s), 'infinity'::timestamptz)")


async def rows_seen_before_lock(conn: AsyncConnection, *, run_id: str | None, inputs: Sequence[RunInput]) -> tuple[str, ...]:
    """The sorted names of `inputs` whose rows were viewed before the run's first lock (module docstring)."""
    if not inputs:
        return ()
    hashes = sorted({i.sha256 for i in inputs})
    seen = {sha for (sha,) in await (await conn.execute(_SEEN, (hashes, run_id))).fetchall()}
    return tuple(sorted(i.name for i in inputs if i.sha256 in seen))
