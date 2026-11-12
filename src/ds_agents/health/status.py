"""Reading health and the `/status` text (docs/contracts/M2a.md §10.2, §10.3; M2a-D17).

Contract:
- ``read_health(conn)`` returns one ``ComponentHealth`` per service of ``EXPECTED`` (``absent`` when it has no row), then every
  other service that has a row, by name, plus the database's ``now()``. A service's health is its freshest instance's row:
  ``up`` while ``now() - beat_at`` is at most ``STALE_AFTER_S``, ``down`` after; other instances are ignored (a restarted
  service has a new pid). A ``detail`` that does not validate as ``HeartbeatDetail`` is logged and read as ``None``.
- ``render_status`` is pure: the text of §10.3, ages as ``fmt_duration`` (a negative age, from a clock jump, shows as 0 s).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from pydantic import ValidationError

from ds_agents.payloads import STALE_AFTER_S, HeartbeatDetail, fmt_duration

if TYPE_CHECKING:
    from psycopg import AsyncConnection

__all__ = ["EXPECTED", "ComponentHealth", "read_health", "render_status"]

log = logging.getLogger("ds_agents.health")

EXPECTED = ("gateway", "orchestrator")
_NOW = "SELECT now()"
_FRESHEST = ("SELECT DISTINCT ON (service) service, instance, extract(epoch FROM now() - beat_at)::float8, detail "
             "FROM core.heartbeats ORDER BY service, beat_at DESC, instance")
_STATE_GLYPH = {"up": "🟢", "down": "🔴", "absent": "⚪"}


@dataclass(frozen=True)
class ComponentHealth:
    service: str
    state: Literal["up", "down", "absent"]
    age_s: float | None             # now() - beat_at of the freshest instance (database clock); None when absent
    instance: str | None
    detail: HeartbeatDetail | None  # None when absent or unparseable (logged)


def _detail(service: str, raw: object) -> HeartbeatDetail | None:
    try:
        return HeartbeatDetail.model_validate(raw)
    except ValidationError as e:
        log.warning("heartbeat detail of %s does not validate (%d errors); read as none", service, e.error_count())
        return None


async def read_health(conn: AsyncConnection) -> tuple[list[ComponentHealth], datetime]:
    """Every expected service, then every other service with a row (by name), and the database's ``now()``."""
    async with conn.transaction():          # one transaction: both statements see the same now()
        db_now = (await (await conn.execute(_NOW)).fetchone())[0]
        rows = await (await conn.execute(_FRESHEST)).fetchall()
    found = {service: ComponentHealth(service, "up" if age <= STALE_AFTER_S else "down", age, instance, _detail(service, detail))
             for service, instance, age, detail in rows}
    out = [found.pop(s, ComponentHealth(s, "absent", None, None, None)) for s in EXPECTED]
    return out + [found[s] for s in sorted(found)], db_now


def _age(age_s: float) -> str:
    return fmt_duration(max(age_s, 0.0))


def _component(c: ComponentHealth) -> str:
    if c.state == "absent":
        state = "no heartbeat yet"
    elif c.state == "up":
        state = f"up, beat {_age(c.age_s)} ago"
    else:
        state = f"down, last beat {_age(c.age_s)} ago"
    return f"{_STATE_GLYPH[c.state]} {c.service} — {state}"


def _probes(health: list[ComponentHealth]) -> list[str]:
    orch = next((c for c in health if c.service == "orchestrator"), None)
    if orch is None or orch.detail is None or not orch.detail.probes:
        return ["Probes: none reported (the orchestrator reports them)."]
    lines = [f"Probes (from the orchestrator, {_age(orch.age_s)} ago):"]
    for name in sorted(orch.detail.probes):
        p = orch.detail.probes[name]
        if p.ok:
            lines.append(f"🟢 {name} — {p.ms} ms" if p.ms is not None else f"🟢 {name} — {p.detail or 'ok'}")
        else:
            lines.append(f"🔴 {name} — {p.detail or 'failed'}")
    return lines


def render_status(health: list[ComponentHealth], db_now: datetime | None, *, outbox_dead: int = 0,
                  db_error: str | None = None) -> str:
    """The `/status` text (§10.3). With ``db_error`` only the postgres line."""
    if db_error is not None:
        return f"🔴 postgres — unreachable ({db_error})"
    if db_now is None:
        raise ValueError("render_status needs the database clock unless db_error is given")
    lines = [f"DS Agents status (database clock {db_now.astimezone(UTC):%H:%M:%S}Z)"]
    lines += [_component(c) for c in health]
    lines.append("🟢 postgres — reachable")
    lines += _probes(health)
    if outbox_dead > 0:
        lines.append(f"Outbox: {outbox_dead} messages could not be delivered in the last 24 h (see the gateway log).")
    return "\n".join(lines)
